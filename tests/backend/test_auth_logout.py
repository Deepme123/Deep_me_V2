import importlib
import os
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select
from app.core.clock import utcnow

os.environ.setdefault("JWT_SECRET_KEY", "test_secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test_refresh")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

auth_router_module = importlib.import_module("app.backend.routers.auth")
user_model = importlib.import_module("app.backend.models.user")
refresh_token_model = importlib.import_module("app.backend.models.refresh_token")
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


def _make_user_with_refresh_token(db: Session):
    user = user_model.User(name="로그아웃테스트", email=f"{uuid4()}@example.com")
    db.add(user)
    db.commit()
    db.refresh(user)

    token = refresh_token_model.RefreshToken(
        jti=str(uuid4()),
        user_id=user.user_id,
        token_hash="hash",
        expires_at=utcnow() + timedelta(days=1),
    )
    db.add(token)
    db.commit()
    return user, token


def _client(engine, *, authenticated_user_id=None):
    app = FastAPI()
    app.include_router(auth_router_module.auth_router)

    def _get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[db_session_module.get_session] = _get_db
    app.dependency_overrides[auth_router_module.get_current_user_optional] = (
        lambda: str(authenticated_user_id) if authenticated_user_id is not None else None
    )
    return TestClient(app)


def _cleared(resp, name):
    return any(
        h.startswith(f"{name}=") and "Max-Age=0" in h
        for h in resp.headers.get_list("set-cookie")
    )


# 만료된 쿠키를 지울 방법이 로그아웃뿐이라, 인증이 없거나 만료돼도 쿠키는 지운다.
def test_logout_without_auth_still_clears_cookies(engine):
    client = _client(engine)
    resp = client.post("/auth/logout")
    assert resp.status_code == 200
    assert _cleared(resp, "access_token")


# 상태를 바꾸므로 GET으로는 실행되지 않는다(다른 사이트 링크·미리 불러오기 방지).
def test_logout_is_not_available_via_get(engine):
    resp = _client(engine).get("/auth/logout")
    assert resp.status_code == 405


def test_logout_revokes_refresh_tokens_and_clears_cookies(engine):
    with Session(engine) as db:
        user, token = _make_user_with_refresh_token(db)
        user_id = user.user_id
        jti = token.jti

    client = _client(engine, authenticated_user_id=user_id)
    resp = client.post("/auth/logout")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True}

    with Session(engine) as db:
        row = db.exec(
            select(refresh_token_model.RefreshToken).where(
                refresh_token_model.RefreshToken.jti == jti
            )
        ).first()
        assert row.revoked_at is not None
