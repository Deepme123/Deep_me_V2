"""async 경로의 동기 DB 작업이 이벤트 루프 밖(스레드풀)에서 도는지 고정한다(#126).

루프 스레드에서 동기 세션을 부르면 그 왕복 동안 같은 프로세스의 감정대화 스트리밍이 함께 멈춘다.
"""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-async-routes-db-off-loop-secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-async-routes-db-off-loop-refresh")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.routers import auth as auth_router
from app.desire.routers import need_card as need_card_router
from app.desire.schemas.need_card import NeedCardResponse


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


async def _fake_userinfo(*_args, **_kwargs):
    return "user@example.com", "user"


@pytest.mark.parametrize(
    ("path", "body", "google_patch"),
    [
        ("/auth/google/access", {"access_token": "g-token"}, "_fetch_userinfo_with_access_token"),
        ("/auth/google", {"id_token": "g-id-token"}, "_verify_id_token_and_extract"),
    ],
)
def test_login_db_work_runs_off_event_loop(monkeypatch, path, body, google_patch):
    calls: list[bool] = []
    user = SimpleNamespace(user_id=uuid4(), name="user", email="user@example.com")

    def fake_get_or_create(db, *, email, name):
        calls.append(_on_event_loop())
        return user

    def fake_issue(db, user_, response, *, user_agent, ip):
        calls.append(_on_event_loop())
        return {"access_token": "at"}

    monkeypatch.setattr(auth_router, google_patch, _fake_userinfo)
    monkeypatch.setattr(auth_router, "_get_or_create_user", fake_get_or_create)
    monkeypatch.setattr(auth_router, "issue_tokens_for_user", fake_issue)
    monkeypatch.setattr(auth_router, "_get_google_oauth_config", lambda: ("cid", "secret"))

    app = FastAPI()
    app.include_router(auth_router.auth_router)
    app.dependency_overrides[auth_router.get_session] = lambda: MagicMock()

    response = TestClient(app).post(path, json=body)

    assert response.status_code == 200, response.text
    assert calls == [False, False]


def test_refresh_db_work_runs_off_event_loop(monkeypatch):
    calls: list[bool] = []

    def fake_refresh(**_kwargs):
        calls.append(_on_event_loop())
        return {"access_token": "at", "token_type": "bearer", "expires_in": 0, "user_id": str(uuid4())}

    monkeypatch.setattr(auth_router, "refresh_tokens", fake_refresh)
    app = FastAPI()
    app.include_router(auth_router.auth_router)
    app.dependency_overrides[auth_router.get_session] = lambda: MagicMock()

    response = TestClient(app).post("/auth/refresh")

    assert response.status_code == 200, response.text
    assert calls == [False]


def test_analyze_session_lookup_runs_off_event_loop():
    user_id = uuid4()
    calls: list[bool] = []
    db = MagicMock()

    def fake_get(*_args):
        calls.append(_on_event_loop())
        return SimpleNamespace(user_id=user_id)

    db.get.side_effect = fake_get
    app = FastAPI()
    app.include_router(need_card_router.router)
    app.dependency_overrides[need_card_router.get_session] = lambda: db
    app.dependency_overrides[need_card_router.get_current_user] = lambda: str(user_id)

    async def fake_analyze(*_args):
        return NeedCardResponse(needs=[], top4=[])

    with patch.object(need_card_router, "analyze_needs", new=fake_analyze):
        response = TestClient(app).post(
            "/need-cards/analyze",
            json={"session_id": str(uuid4()), "conversation_text": "hello"},
        )

    assert response.status_code == 200, response.text
    assert calls == [False]


def test_oauth_callback_db_work_runs_off_event_loop(monkeypatch):
    calls: list[bool] = []
    user = SimpleNamespace(user_id=uuid4(), name="user", email="user@example.com")

    class _FakeTokenResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"access_token": "g-access"}

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *_args, **_kwargs):
            return _FakeTokenResponse()

    def fake_get_or_create(db, *, email, name):
        calls.append(_on_event_loop())
        return user

    def fake_issue(db, user_, response, *, user_agent, ip):
        calls.append(_on_event_loop())
        return {"access_token": "at"}

    monkeypatch.setattr(auth_router.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(auth_router, "_fetch_userinfo_with_access_token", _fake_userinfo)
    monkeypatch.setattr(auth_router, "_get_or_create_user", fake_get_or_create)
    monkeypatch.setattr(auth_router, "issue_tokens_for_user", fake_issue)
    monkeypatch.setattr(auth_router, "_get_google_oauth_config", lambda: ("cid", "secret"))
    app = FastAPI()
    app.include_router(auth_router.auth_router)
    app.dependency_overrides[auth_router.get_session] = lambda: MagicMock()

    response = TestClient(app).get("/auth/callback", params={"code": "c"})

    assert response.status_code == 200, response.text
    assert calls == [False, False]
