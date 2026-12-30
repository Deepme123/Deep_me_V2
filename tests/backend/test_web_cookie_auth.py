"""웹 HttpOnly 쿠키 인증(#144): 로그인 쿠키 발급 조건, 쿠키 인증의 출처 검사(REST·WebSocket)."""

import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-web-cookie-auth")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-web-cookie-auth-refresh")

from types import SimpleNamespace
from typing import Annotated
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import Headers, QueryParams

from app.backend.core import tokens
from app.backend.routers import auth as auth_router
from app.backend.services import ws_protocol
from app.core.auth import get_token_user
from app.db.session import get_session

ALLOWED = "https://web-test.deepme.site"


@pytest.fixture(autouse=True)
def origins(monkeypatch):
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", f"{ALLOWED},http://localhost:5173")


# ── 로그인 ────────────────────────────────────────────────────────────────


@pytest.fixture
def login(monkeypatch):
    user = SimpleNamespace(user_id=uuid4(), name="user", email="user@example.com")

    async def fake_userinfo(*_args, **_kwargs):
        return "user@example.com", "user"

    monkeypatch.setattr(auth_router, "_fetch_userinfo_with_access_token", fake_userinfo)
    monkeypatch.setattr(auth_router, "_get_or_create_user", lambda db, *, email, name: user)
    monkeypatch.setattr(
        auth_router,
        "issue_tokens_for_user",
        lambda db, u, response, *, user_agent, ip: {"access_token": "server-jwt"},
    )
    app = FastAPI()
    app.include_router(auth_router.auth_router)
    app.dependency_overrides[auth_router.get_session] = lambda: MagicMock()
    client = TestClient(app)

    def _post(*, switch: bool, cookie_session: bool):
        monkeypatch.setattr(auth_router, "AUTH_SET_COOKIE_ON_POST", switch)
        return client.post(
            "/auth/google/access", json={"access_token": "g-token", "cookie_session": cookie_session}
        )

    return _post


def _access_cookie(resp) -> str | None:
    return next((h for h in resp.headers.get_list("set-cookie") if h.startswith("access_token=")), None)


def test_cookie_session_puts_token_only_in_httponly_cookie(login):
    resp = login(switch=True, cookie_session=True)

    assert resp.status_code == 200, resp.text
    assert resp.json()["access_token"] == ""
    cookie = _access_cookie(resp)
    assert cookie is not None and cookie.startswith("access_token=server-jwt;")
    lowered = cookie.lower()
    for attr in ("httponly", "secure", "samesite=lax", "path=/", f"max-age={60 * tokens.ACCESS_MIN}"):
        assert attr in lowered, (attr, cookie)


def test_without_cookie_session_request_token_stays_in_body(login):
    # 모바일·기존 웹·테스트 페이지는 요청하지 않으므로 지금처럼 본문으로 받는다.
    resp = login(switch=True, cookie_session=False)

    assert resp.json()["access_token"] == "server-jwt"


def test_cookie_session_is_ignored_when_server_switch_is_off(login):
    # 운영처럼 스위치가 꺼진 서버에서는 요청이 와도 토큰을 본문으로 준다(앱은 이 경우 토큰 방식으로 동작).
    resp = login(switch=False, cookie_session=True)

    assert resp.json()["access_token"] == "server-jwt"
    assert _access_cookie(resp) is None


def test_cookie_and_expires_in_share_token_lifetime(login):
    resp = login(switch=True, cookie_session=True)

    assert resp.json()["expires_in"] == 60 * tokens.ACCESS_MIN


# ── REST 출처 검사 ─────────────────────────────────────────────────────────


@pytest.fixture
def api():
    app = FastAPI()

    @app.get("/thing")
    def read(user_id: Annotated[str, Depends(get_token_user)]):
        return {"user_id": user_id}

    @app.post("/thing")
    def write(user_id: Annotated[str, Depends(get_token_user)]):
        return {"user_id": user_id}

    app.dependency_overrides[get_session] = lambda: SimpleNamespace(get=lambda *_a: None)
    return TestClient(app)


def _jwt() -> str:
    return tokens.create_access_token(uuid4())


@pytest.mark.parametrize(
    ("method", "origin", "expected"),
    [
        ("post", None, 403),  # 출처 없는 쿠키 POST
        ("post", "https://evil.example", 403),  # 다른 사이트
        ("post", ALLOWED, 200),
        ("get", None, 200),  # 읽기 요청은 출처를 보지 않는다
        ("get", "https://evil.example", 200),
    ],
)
def test_cookie_auth_checks_origin_on_state_changing_requests(api, method, origin, expected):
    api.cookies.set("access_token", _jwt())
    headers = {"Origin": origin} if origin else {}

    resp = getattr(api, method)("/thing", headers=headers)

    assert resp.status_code == expected, resp.text


def test_header_token_is_not_origin_checked(api):
    # 헤더 토큰은 페이지 JS가 직접 붙여야 하므로 다른 사이트가 위조할 수 없다(앱·테스트 페이지).
    resp = api.post("/thing", headers={"Authorization": f"Bearer {_jwt()}", "Origin": "https://evil.example"})

    assert resp.status_code == 200, resp.text


# ── WebSocket 출처 검사 ────────────────────────────────────────────────────


def _ws(*, headers=None, query="", cookies=None):
    return SimpleNamespace(
        headers=Headers(headers or {}), query_params=QueryParams(query), cookies=cookies or {}
    )


@pytest.mark.parametrize(
    ("ws", "token", "from_cookie"),
    [
        (_ws(headers={"authorization": "Bearer h"}, cookies={"access_token": "c"}), "h", False),
        (_ws(query="token=q", cookies={"access_token": "c"}), "q", False),
        (_ws(cookies={"access_token": "c"}), "c", True),
        (_ws(), None, False),
    ],
)
def test_ws_token_order_and_source(ws, token, from_cookie):
    assert ws_protocol.resolve_ws_token(ws) == (token, from_cookie)


@pytest.mark.parametrize(
    ("origin", "from_cookie", "rejected"),
    [
        (None, True, True),
        ("https://evil.example", True, True),
        (ALLOWED, True, False),
        ("https://evil.example", False, False),  # 헤더·쿼리 토큰은 출처를 보지 않는다
    ],
)
def test_ws_cookie_auth_requires_allowed_origin(origin, from_cookie, rejected):
    ws = _ws(headers={"origin": origin} if origin else {})

    assert ws_protocol.cookie_origin_rejected(ws, from_cookie=from_cookie) is rejected


# 쿠키 세션도 계정 상태를 본다: 탈퇴를 예약한 계정의 쿠키로는 인증 API를 쓸 수 없다(#191).
def test_cookie_auth_rejects_deletion_requested_user(monkeypatch):
    from app.core import auth as core_auth
    from app.db import session as db_session

    deleted = SimpleNamespace(deletion_requested_at=object(), tokens_valid_after=None)
    app = FastAPI()

    @app.get("/strict")
    def strict(user_id: Annotated[str, Depends(core_auth.get_current_user)]):
        return {"user_id": user_id}

    app.dependency_overrides[db_session.get_session] = lambda: SimpleNamespace(get=lambda *_a: deleted)
    client = TestClient(app)
    client.cookies.set("access_token", _jwt())

    assert client.get("/strict").status_code == 401
