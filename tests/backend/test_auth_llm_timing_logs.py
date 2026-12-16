"""로그인 토큰 발급 대상 기록과 종료 후 카드·욕구 생성 시간 계측 로그(#146).

기록만 하고 동작은 바꾸지 않는다. 로그에 이메일·대화 내용이 실리지 않는지도 고정한다.
"""

import asyncio
import logging
import os
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-auth-llm-timing")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-auth-llm-timing-refresh")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.routers import auth as auth_router
from app.backend.schemas.emotion import EmotionCloseRequest
from app.backend.services import ws_post_actions
from app.desire.services import need_analyzer

SECRET_EMAIL = "secret-person@example.com"
SECRET_TEXT = "아무에게도말못한고민"


# ── 토큰 발급 대상 기록 ───────────────────────────────────────────────────


def test_audience_fields_keep_client_ids_and_drop_email():
    fields = auth_router.access_token_audience_fields(
        {"aud": "web-client", "azp": "android-client", "email": SECRET_EMAIL, "email_verified": "true"}
    )

    assert fields == {"aud": "web-client", "azp": "android-client", "email_verified": "true"}


@pytest.mark.parametrize(("raw", "expected"), [(True, "true"), ("true", "true"), ("false", "false"), (None, "-")])
def test_email_verified_flag(raw, expected):
    assert auth_router.access_token_audience_fields({"email_verified": raw})["email_verified"] == expected


class _FakeHttp:
    def __init__(self, *, status=200, body=None, raises=None):
        self.status, self.body, self.raises = status, body or {}, raises

    async def get(self, *_args, **_kwargs):
        if self.raises:
            raise self.raises
        return SimpleNamespace(status_code=self.status, json=lambda: self.body)


def test_audience_is_logged_without_email(caplog):
    http = _FakeHttp(body={"aud": "web-client", "azp": "android-client", "email": SECRET_EMAIL})

    with caplog.at_level(logging.INFO, logger=auth_router.logger.name):
        asyncio.run(auth_router._log_access_token_audience(http, "g-token"))

    assert "aud=web-client azp=android-client" in caplog.text
    assert SECRET_EMAIL not in caplog.text
    assert "g-token" not in caplog.text


@pytest.mark.parametrize("http", [_FakeHttp(status=400), _FakeHttp(raises=RuntimeError("boom"))])
def test_audience_logging_never_raises(http):
    asyncio.run(auth_router._log_access_token_audience(http, "g-token"))


class _SlowHttp:
    async def get(self, *_args, **_kwargs):
        await asyncio.sleep(30)


# 로그인 응답이 이 조회를 함께 기다리므로, 구글이 늦어도 상한에서 끊고 넘어가야 한다.
def test_slow_audience_lookup_is_cut_off(monkeypatch, caplog):
    monkeypatch.setattr(auth_router, "AUDIENCE_LOOKUP_TIMEOUT_SEC", 0.05)

    async def run():
        loop = asyncio.get_running_loop()
        started = loop.time()
        await auth_router._log_access_token_audience(_SlowHttp(), "g-token")
        return loop.time() - started

    with caplog.at_level(logging.WARNING, logger=auth_router.logger.name):
        elapsed = asyncio.run(run())

    assert elapsed < 1
    assert "tokeninfo error | TimeoutError" in caplog.text


class _FakeAsyncClient:
    """라우트가 여는 httpx 클라이언트. tokeninfo만 응답하고 userinfo는 별도로 바꾼다."""

    tokeninfo_status = 200

    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url, **_kwargs):
        assert url == auth_router.GOOGLE_TOKENINFO_URL
        body = {"aud": "web-client", "azp": "android-client", "email": SECRET_EMAIL}
        return SimpleNamespace(status_code=self.tokeninfo_status, json=lambda: body)


@pytest.mark.parametrize("tokeninfo_status", [200, 500])
def test_access_login_records_audience_and_never_fails_on_it(monkeypatch, caplog, tokeninfo_status):
    user = SimpleNamespace(user_id=uuid4(), name="user", email="user@example.com")

    async def fake_userinfo(*_args, **_kwargs):
        return "user@example.com", "user"

    monkeypatch.setattr(_FakeAsyncClient, "tokeninfo_status", tokeninfo_status)
    monkeypatch.setattr(auth_router.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(auth_router, "_fetch_userinfo_with_access_token", fake_userinfo)
    monkeypatch.setattr(auth_router, "_get_or_create_user", lambda db, *, email, name: user)
    monkeypatch.setattr(
        auth_router, "issue_tokens_for_user", lambda db, u, response, *, user_agent, ip: {"access_token": "jwt"}
    )
    app = FastAPI()
    app.include_router(auth_router.auth_router)
    app.dependency_overrides[auth_router.get_session] = lambda: MagicMock()

    with caplog.at_level(logging.INFO, logger=auth_router.logger.name):
        resp = TestClient(app).post("/auth/google/access", json={"access_token": "g-token"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["access_token"] == "jwt"
    if tokeninfo_status == 200:
        assert "aud=web-client azp=android-client" in caplog.text
    else:
        assert "tokeninfo failed | status=500" in caplog.text
    assert SECRET_EMAIL not in caplog.text


# ── 욕구 카드 단계별 시간 ────────────────────────────────────────────────


def test_need_card_timing_is_logged_without_conversation(monkeypatch, caplog):
    scores = need_analyzer._fallback_need_scores()
    monkeypatch.setattr(need_analyzer, "_resolve_personalization_hint", lambda db, sid: "")
    monkeypatch.setattr(need_analyzer, "_call_llm", lambda text, hint: scores)
    monkeypatch.setattr(
        need_analyzer, "generate_reflection_messages", lambda db, sid, labels: {labels[0]: "한마디"}
    )
    monkeypatch.setattr(need_analyzer, "save_need_card_result", lambda db, sid, needs: None)

    with caplog.at_level(logging.INFO, logger=need_analyzer.logger.name):
        need_analyzer.analyze_needs_sync(f"USER: {SECRET_TEXT}", uuid4(), MagicMock())

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("need card timing"))
    for key in ("score_ms=", "card_wait_ms=", "reflection_ms=", "save_ms=", "fallback=false", "reflections=1"):
        assert key in line, line
    assert SECRET_TEXT not in caplog.text


def test_need_card_timing_marks_fallback(monkeypatch, caplog):
    def failing_llm(text, hint):
        raise RuntimeError("llm down")

    monkeypatch.setattr(need_analyzer, "_resolve_personalization_hint", lambda db, sid: "")
    monkeypatch.setattr(need_analyzer, "_call_llm", failing_llm)
    monkeypatch.setattr(need_analyzer, "generate_reflection_messages", lambda db, sid, labels: {})
    monkeypatch.setattr(need_analyzer, "save_need_card_result", lambda db, sid, needs: None)

    with caplog.at_level(logging.INFO, logger=need_analyzer.logger.name):
        need_analyzer.analyze_needs_sync("USER: x", uuid4(), MagicMock())

    assert "fallback=true" in caplog.text


# ── 종료 후 분석카드·욕구 전체 시간 ──────────────────────────────────────


@pytest.mark.parametrize("card_ok", [True, False])
def test_close_logs_card_and_need_timing(monkeypatch, caplog, card_ok):
    async def generate_card(_sid):
        if not card_ok:
            raise RuntimeError("card failed")
        return {"summary": SECRET_TEXT}

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(ws_post_actions, "generate_need_card_async", noop)

    # finalize_close는 호출부가 넘긴 로거에 쓴다.
    with caplog.at_level(logging.INFO, logger="test"):
        asyncio.run(
            ws_post_actions.finalize_close(
                session_id=uuid4(),
                payload=EmotionCloseRequest(),
                trigger_analysis_card=True,
                close_session_record=noop,
                flush_outbound_messages=noop,
                send_immediate=noop,
                generate_analysis_card=generate_card,
                analysis_card_timeout=5,
                logger=logging.getLogger("test"),
            )
        )

    assert "analysis card timing | " in caplog.text
    assert f"ok={'true' if card_ok else 'false'}" in caplog.text
    assert "need card total timing | " in caplog.text
    assert SECRET_TEXT not in caplog.text
