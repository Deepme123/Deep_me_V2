"""욕구 점수를 분석카드와 동시에 계산하고, 한마디는 분석카드 뒤에 만든다(#146)."""

import asyncio
import contextlib
import logging
import threading
import time
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.backend.schemas.emotion import EmotionCloseRequest
from app.backend.services import ws_post_actions
from app.desire.services import need_analyzer


def test_scoring_releases_db_before_llm(monkeypatch):
    order: list[str] = []

    @contextlib.contextmanager
    def open_db():
        order.append("db_open")
        yield MagicMock()
        order.append("db_closed")

    monkeypatch.setattr(need_analyzer, "_resolve_personalization_hint", lambda db, sid: "")
    monkeypatch.setattr(
        need_analyzer, "_call_llm", lambda text, hint: order.append("score") or need_analyzer._fallback_need_scores()
    )

    need_analyzer.score_needs_for_session("USER: x", uuid4(), open_db)

    assert order == ["db_open", "db_closed", "score"]


@pytest.fixture
def need_pipeline(monkeypatch):
    """실제 generate_need_card_async 경로를 타되 DB·LLM만 바꾼다."""
    order: list[str] = []
    score_started = threading.Event()

    @contextlib.contextmanager
    def fake_scope():
        yield MagicMock()

    def score(text, hint):
        order.append("score")
        score_started.set()
        return need_analyzer._fallback_need_scores()

    monkeypatch.setattr(ws_post_actions, "_load_need_card_conversation_text", lambda sid: "USER: x")
    monkeypatch.setattr(ws_post_actions, "session_scope", fake_scope)
    monkeypatch.setattr(need_analyzer, "_resolve_personalization_hint", lambda db, sid: "")
    monkeypatch.setattr(need_analyzer, "_call_llm", score)
    monkeypatch.setattr(
        need_analyzer, "generate_reflection_messages", lambda db, sid, labels: order.append("reflection") or {}
    )
    monkeypatch.setattr(need_analyzer, "save_need_card_result", lambda db, sid, needs: order.append("save"))
    return order, score_started


async def _close(generate_card, sent: list[dict], *, timeout: float = 5):
    async def noop(*_args, **_kwargs):
        return None

    async def send(data):
        sent.append(data)

    await ws_post_actions.finalize_close(
        session_id=uuid4(),
        payload=EmotionCloseRequest(),
        trigger_analysis_card=True,
        close_session_record=noop,
        flush_outbound_messages=noop,
        send_immediate=send,
        generate_analysis_card=generate_card,
        analysis_card_timeout=timeout,
        logger=logging.getLogger("test"),
    )


def test_score_starts_before_card_and_reflection_waits_for_card(need_pipeline):
    order, score_started = need_pipeline

    async def generate_card(_sid):
        # 순차 실행이면 점수가 아직 시작되지 않아 여기서 기다리다 끝난다.
        started = await asyncio.to_thread(score_started.wait, 2)
        # 카드가 점수보다 늦게 끝나는 실제 상황 — 한마디가 카드를 기다리지 않으면 앞질러 간다.
        await asyncio.sleep(0.2)
        order.append("card" if started else "card_before_score")
        return {"summary": "s"}

    sent: list[dict] = []
    started = time.monotonic()
    asyncio.run(_close(generate_card, sent))

    assert order == ["score", "card", "reflection", "save"]
    assert [m["type"] for m in sent] == ["close_ok", "analysis_card_ready"]
    assert time.monotonic() - started < 2


def test_card_failure_still_releases_reflection(need_pipeline):
    order, score_started = need_pipeline

    async def generate_card(_sid):
        await asyncio.to_thread(score_started.wait, 2)
        await asyncio.sleep(0.2)
        order.append("card_failed")
        raise RuntimeError("card failed")

    sent: list[dict] = []
    asyncio.run(_close(generate_card, sent))

    # 한마디는 카드가 없으면 빈 결과를 돌려주고, 점수는 그대로 저장된다(기존 동작).
    assert order == ["score", "card_failed", "reflection", "save"]
    assert [m["type"] for m in sent] == ["close_ok", "analysis_card_failed"]


def test_need_card_is_saved_even_after_close_stops_waiting(need_pipeline, monkeypatch):
    order, _ = need_pipeline
    slow_scores = need_analyzer._call_llm

    def slow_score(text, hint):
        time.sleep(0.3)
        return slow_scores(text, hint)

    monkeypatch.setattr(need_analyzer, "_call_llm", slow_score)

    async def generate_card(_sid):
        return {"summary": "s"}

    async def scenario():
        await _close(generate_card, [], timeout=0.05)
        assert "save" not in order  # 종료 후처리는 기다림을 그만뒀다
        await asyncio.wait_for(asyncio.gather(*list(ws_post_actions._need_card_tasks)), 2)

    asyncio.run(scenario())
    assert order == ["score", "reflection", "save"]


def test_need_failure_is_logged_once_even_when_nobody_waits(need_pipeline, monkeypatch, caplog):
    order, score_started = need_pipeline

    def failing_save(db, sid, needs):
        raise RuntimeError("db down")

    monkeypatch.setattr(need_analyzer, "save_need_card_result", failing_save)

    async def generate_card(_sid):
        await asyncio.to_thread(score_started.wait, 2)
        return {"summary": "s"}

    async def send(data):
        # 연결이 끊겨 카드 결과를 보내지 못한다 → 종료 후처리는 욕구 작업을 기다리지 못하고 끝난다.
        if data.get("type") == "analysis_card_ready":
            raise RuntimeError("socket closed")

    async def noop(*_args, **_kwargs):
        return None

    async def scenario():
        with pytest.raises(RuntimeError, match="socket closed"):
            await ws_post_actions.finalize_close(
                session_id=uuid4(),
                payload=EmotionCloseRequest(),
                trigger_analysis_card=True,
                close_session_record=noop,
                flush_outbound_messages=noop,
                send_immediate=send,
                generate_analysis_card=generate_card,
                analysis_card_timeout=5,
                logger=logging.getLogger("test"),
            )
        await asyncio.wait_for(
            asyncio.gather(*list(ws_post_actions._need_card_tasks), return_exceptions=True), 2
        )

    with caplog.at_level(logging.ERROR, logger="test"):
        asyncio.run(scenario())

    failures = [r for r in caplog.records if r.getMessage().startswith("need card generation failed after close")]
    assert len(failures) == 1
