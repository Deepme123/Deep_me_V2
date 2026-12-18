import importlib
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

os.environ.setdefault("JWT_SECRET_KEY", "test_secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test_refresh")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

prompts_router_module = importlib.import_module("app.backend.routers.prompts")
prompt_loader = importlib.import_module("app.backend.core.prompt_loader")
PromptRevision = importlib.import_module("app.backend.models.prompt_revision").PromptRevision
db_session_module = importlib.import_module("app.db.session")


@pytest.fixture
def engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture(autouse=True)
def _isolate_runtime(monkeypatch, engine):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_NAME", raising=False)
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-d9j0musm0tmc73a7ntv0")

    # 대화 경로(prompt_loader)도 같은 DB를 보게 해 저장 → 즉시 반영을 검증한다.
    @contextmanager
    def _scope():
        with Session(engine) as s:
            yield s

    monkeypatch.setattr(prompt_loader, "session_scope", _scope)
    prompt_loader.get_system_prompt.cache_clear()
    prompt_loader.get_task_prompt.cache_clear()
    prompt_loader.get_judge_prompt.cache_clear()
    yield
    prompt_loader.get_system_prompt.cache_clear()
    prompt_loader.get_task_prompt.cache_clear()
    prompt_loader.get_judge_prompt.cache_clear()


@pytest.fixture
def client(engine):
    app = FastAPI()
    app.include_router(prompts_router_module.router)

    def _get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[db_session_module.get_session] = _get_db
    return TestClient(app)


def test_get_returns_file_prompt_by_default(client):
    res = client.get("/prompts/system")

    assert res.status_code == 200
    body = res.json()
    assert body["type"] == "system"
    assert body["source"] == "file"
    assert body["content"] == prompt_loader.get_file_prompt("system")


def test_put_saves_and_applies_immediately(client):
    # 저장 전에 캐시를 한 번 채워둬도 저장 후엔 새 값이 나와야 한다.
    prompt_loader.get_system_prompt()

    res = client.put("/prompts/system", json={"content": "  연구용 프롬프트  "})

    assert res.status_code == 200
    assert res.json()["content"] == "연구용 프롬프트"
    assert res.json()["source"] == "db"
    assert client.get("/prompts/system").json()["content"] == "연구용 프롬프트"
    assert prompt_loader.get_system_prompt() == "연구용 프롬프트"
    # 다른 타입에는 영향이 없다.
    assert prompt_loader.get_task_prompt() == prompt_loader.get_file_prompt("task")


def test_put_judge_prompt_applies_immediately(client):
    res = client.put("/prompts/judge", json={"content": "판단기 연구용"})

    assert res.status_code == 200
    assert res.json()["source"] == "db"
    assert prompt_loader.get_judge_prompt() == "판단기 연구용"
    # 다른 타입에는 영향이 없다.
    assert prompt_loader.get_system_prompt() == prompt_loader.get_file_prompt("system")

    reset = client.delete("/prompts/judge")
    assert reset.json()["source"] == "file"
    assert prompt_loader.get_judge_prompt() == prompt_loader.get_file_prompt("judge")


def test_delete_resets_to_file_and_history_keeps_all(client, engine):
    client.put("/prompts/task", json={"content": "v1"})
    client.put("/prompts/task", json={"content": "v2"})

    res = client.delete("/prompts/task")

    assert res.status_code == 200
    assert res.json()["source"] == "file"
    assert prompt_loader.get_task_prompt() == prompt_loader.get_file_prompt("task")

    with Session(engine) as db:
        rows = db.exec(
            select(PromptRevision)
            .where(PromptRevision.prompt_type == "task")
            .order_by(PromptRevision.revision_id.desc())
        ).all()
    assert [r.content for r in rows] == [None, "v2", "v1"]


@pytest.mark.parametrize(
    "content, detail",
    [("   ", "content_empty"), ("가" * (20 * 1024), "content_too_large")],
    # 긴 입력이 테스트 이름(-v 출력)에 그대로 들어가면 GitHub 로그 화면이 그 줄에서 잘린다(#163).
    ids=["empty", "too_large"],
)
def test_put_rejects_invalid_content(client, content, detail):
    res = client.put("/prompts/system", json={"content": content})

    assert res.status_code == 400
    assert res.json()["detail"] == detail


def test_unknown_prompt_type_rejected(client):
    assert client.get("/prompts/other").status_code == 422


# 운영 서비스(srv-d267fau3jp1c73cmcr1g / Deep_me_V2)를 포함해 테스트 서비스가 아니면 404.
@pytest.mark.parametrize(
    "service_id, service_name",
    [
        ("srv-d267fau3jp1c73cmcr1g", "Deep_me_V2"),
        ("srv-d9j0musm0tmc73a7ntv0x", "Deep_me_test_server_old"),
        ("", ""),
    ],
)
def test_all_routes_404_outside_test_runtime(client, monkeypatch, service_id, service_name):
    monkeypatch.setenv("RENDER_SERVICE_ID", service_id)
    monkeypatch.setenv("RENDER_SERVICE_NAME", service_name)

    assert client.get("/prompts/system").status_code == 404
    assert client.put("/prompts/system", json={"content": "x"}).status_code == 404
    assert client.delete("/prompts/system").status_code == 404
