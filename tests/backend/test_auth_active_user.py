"""탈퇴 예약·삭제된 계정의 남은 액세스 토큰을 막는다(#191). 실제 인증 의존성으로 요청을 보낸다."""

import importlib
import os

os.environ.setdefault("JWT_SECRET_KEY", "test_secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test_refresh")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

for _module in (
    "app.backend.models.deletion_feedback",
    "app.core.models.emotion",
    "app.backend.models.task",
    "app.backend.models.refresh_token",
    "app.analyze.models",
    "app.desire.models.need_card",
):
    importlib.import_module(_module)

from app.backend.core.tokens import create_access_token  # noqa: E402
from app.backend.models.user import User  # noqa: E402
from app.backend.routers import emotion as emotion_router  # noqa: E402
from app.backend.routers import user as user_router  # noqa: E402
from app.backend.services import account_deletion  # noqa: E402
from app.core.auth import is_active_user  # noqa: E402
from app.core.clock import utcnow  # noqa: E402
from app.db import session as db_session  # noqa: E402


@pytest.fixture
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    return eng


@pytest.fixture
def client(engine, monkeypatch):
    monkeypatch.setattr(account_deletion, "notify_deletion_requested", lambda *args: None)
    app = FastAPI()
    app.include_router(user_router.user_router)
    app.include_router(emotion_router.router)

    def _db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[db_session.get_session] = _db
    return TestClient(app)


def _user(engine, *, deletion_requested: bool = False) -> str:
    with Session(engine) as db:
        user = User(
            name="u",
            email=f"{uuid4()}@example.com",
            deletion_requested_at=utcnow() if deletion_requested else None,
        )
        db.add(user)
        db.commit()
        return create_access_token(user.user_id)


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    ("user", "expected"),
    [
        (None, False),
        (User(name="a", email="a@example.com"), True),
        (User(name="b", email="b@example.com", deletion_requested_at=utcnow()), False),
    ],
)
def test_is_active_user(user, expected):
    assert is_active_user(user) is expected


def test_token_stops_working_after_deletion_request(client, engine):
    token = _user(engine)
    assert client.get("/me/bearer", headers=_auth(token)).status_code == 200
    assert client.get("/emotion/sessions", headers=_auth(token)).status_code == 200

    assert client.request("DELETE", "/me", headers=_auth(token), json={"reason_codes": [1]}).status_code == 200

    # 일반 인증 경로(get_current_user)와 감정대화 REST의 선택형 인증 경로(emotion._emotion_user_id) 모두
    assert client.get("/me/bearer", headers=_auth(token)).status_code == 401
    assert client.get("/emotion/sessions", headers=_auth(token)).status_code == 401


def test_deletion_request_can_be_repeated(client, engine):
    # 첫 응답을 못 받은 앱이 다시 보내도 탈퇴 접수(200)를 받아야 한다(앱 AccountDeleteResult).
    token = _user(engine)
    first = client.request("DELETE", "/me", headers=_auth(token), json={"reason_codes": [1]})
    again = client.request("DELETE", "/me", headers=_auth(token), json={"reason_codes": [2]})

    assert first.status_code == again.status_code == 200
    assert again.json()["scheduled_deletion_at"] == first.json()["scheduled_deletion_at"]


def test_token_of_missing_user_is_rejected(client):
    token = create_access_token(uuid4())

    assert client.get("/me/bearer", headers=_auth(token)).status_code == 401
    # 삭제가 끝난 계정의 탈퇴 재요청은 예전처럼 404(앱은 "이미 삭제됨"으로 받는다)
    assert client.request("DELETE", "/me", headers=_auth(token), json={"reason_codes": [1]}).status_code == 404


def test_deletion_requested_user_is_rejected_before_any_request(client, engine):
    token = _user(engine, deletion_requested=True)

    assert client.get("/me/bearer", headers=_auth(token)).status_code == 401
    assert client.get("/emotion/sessions", headers=_auth(token)).status_code == 401
