"""구글 로그인 경로별 필요한 설정(#142).

ID 토큰 로그인은 aud 비교에 클라이언트 ID만 쓴다. 시크릿은 웹 OAuth 리디렉트(코드 교환)에만 필요하다.
"""

import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-google-login-config")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-google-login-config-refresh")

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.routers import auth as auth_router


@pytest.fixture
def client(monkeypatch):
    seen: dict[str, str] = {}

    async def fake_verify(_http, id_token, *, google_client_id):
        seen["client_id"] = google_client_id
        return "user@example.com", "user"

    user = SimpleNamespace(user_id=uuid4(), name="user", email="user@example.com")
    monkeypatch.setattr(auth_router, "_verify_id_token_and_extract", fake_verify)
    monkeypatch.setattr(auth_router, "_get_or_create_user", lambda db, *, email, name: user)
    monkeypatch.setattr(
        auth_router, "issue_tokens_for_user", lambda db, u, response, *, user_agent, ip: {"access_token": "at"}
    )
    app = FastAPI()
    app.include_router(auth_router.auth_router)
    app.dependency_overrides[auth_router.get_session] = lambda: MagicMock()
    return TestClient(app), seen


def test_id_token_login_works_without_client_secret(client, monkeypatch):
    http, seen = client
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid-only")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)

    response = http.post("/auth/google", json={"id_token": "g-id-token"})

    assert response.status_code == 200, response.text
    assert seen["client_id"] == "cid-only"


def test_id_token_login_needs_client_id(client, monkeypatch):
    http, _ = client
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")

    response = http.post("/auth/google", json={"id_token": "g-id-token"})

    assert response.status_code == 503


def test_web_oauth_redirect_still_needs_client_secret(client, monkeypatch):
    http, _ = client
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)

    response = http.get("/auth/login/google", follow_redirects=False)

    assert response.status_code == 503
