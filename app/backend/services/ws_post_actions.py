from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi.encoders import jsonable_encoder

from app.db.session import session_scope
from app.core.models.emotion import EmotionSession
from app.backend.schemas.emotion import EmotionCloseRequest, EmotionCloseResponse
from app.backend.services.task_recommend import recommend_tasks_from_session_core
from app.backend.services.ws_utils import safe_str


async def recommend_tasks_async(session_id: UUID, max_items: int) -> list[dict]:
    def _work() -> list[dict]:
        with session_scope() as db:
            session = db.get(EmotionSession, session_id)
            if not session or not session.user_id:
                return []
            user_id = session.user_id

        tasks = recommend_tasks_from_session_core(
            user_id=user_id,
            session_id=session_id,
            n=max(1, max_items),
        )
        return jsonable_encoder(tasks, exclude_none=True) if tasks else []

    return await asyncio.to_thread(_work)


def _load_need_card_conversation_text(session_id: UUID) -> str:
    from sqlmodel import select

    from app.core.models.emotion import EmotionStep

    with session_scope() as db:
        rows = db.exec(
            select(EmotionStep)
            .where(EmotionStep.session_id == session_id)
            .order_by(EmotionStep.step_order)
        ).all()

    lines: list[str] = []
    for row in rows:
        if row.step_type not in {"user", "assistant"}:
            continue
        if row.user_input:
            lines.append(f"USER: {row.user_input}")
        if row.gpt_response:
            lines.append(f"NOA: {row.gpt_response}")

    return "\n".join(lines)


# 종료 후처리가 끝까지 기다리지 못해도(타임아웃·연결 끊김) 욕구 카드는 저장되게 강한 참조로 붙잡아 둔다.
_need_card_tasks: set[asyncio.Task] = set()


async def generate_need_card_async(session_id: UUID, *, card_settled: asyncio.Event | None = None) -> None:
    """욕구 점수(대화만 봄) → [card_settled] 대기 → 한마디(분석카드를 읽음)·저장.

    점수와 한마디·저장은 각각 짧은 스레드 호출이다. 분석카드는 이벤트 루프에서 기다리므로
    스레드도 DB 연결도 잡고 있지 않다(#146).
    """
    from app.desire.services.need_analyzer import finish_need_card, score_needs_for_session

    conversation_text = await asyncio.to_thread(_load_need_card_conversation_text, session_id)
    if not conversation_text.strip():
        return

    scored = await asyncio.to_thread(score_needs_for_session, conversation_text, session_id, session_scope)

    wait_started = time.monotonic()
    if card_settled is not None:
        await card_settled.wait()
    card_wait_ms = _elapsed_ms(wait_started)

    def _finish() -> None:
        with session_scope() as db:
            finish_need_card(db, session_id, scored, card_wait_ms=card_wait_ms)

    await asyncio.to_thread(_finish)


async def generate_analysis_card_async(session_id: UUID) -> dict:
    def _work() -> dict:
        from app.analyze.services.card_store import (
            analyze_and_store_card,
            load_session_conversation_turns,
        )

        with session_scope() as db:
            turns = load_session_conversation_turns(db, session_id)
            card = analyze_and_store_card(
                db=db,
                session_id=session_id,
                turns=turns,
            )
        return jsonable_encoder(card, exclude_none=True)

    return await asyncio.to_thread(_work)


async def load_latest_analysis_card_async(session_id: UUID) -> dict | None:
    """세션의 가장 최근 분석 카드(내용 있는 것). 없으면 None."""
    def _work() -> dict | None:
        from sqlmodel import select

        from app.analyze import models as m
        from app.analyze import schemas as sc
        from app.analyze.services.card_store import card_has_meaningful_content

        with session_scope() as db:
            rows = db.exec(
                select(m.AnalysisCard)
                .where(m.AnalysisCard.session_id == session_id)
                .order_by(m.AnalysisCard.created_at.desc())
            ).all()
            for row in rows:
                if card_has_meaningful_content(row):
                    card = sc.CardOut.model_validate(row, from_attributes=True)
                    return jsonable_encoder(card, exclude_none=True)
        return None

    return await asyncio.to_thread(_work)


async def finalize_close(
    *,
    session_id: UUID | None,
    payload: EmotionCloseRequest,
    trigger_analysis_card: bool,
    close_session_record: Callable[[UUID, EmotionCloseRequest], Awaitable[None]],
    flush_outbound_messages: Callable[[], Awaitable[None]],
    send_immediate: Callable[[dict], Awaitable[None]],
    generate_analysis_card: Callable[[UUID], Awaitable[dict]],
    analysis_card_timeout: float,
    logger: logging.Logger,
) -> bool:
    try:
        if session_id is None:
            raise ValueError("session_id is required")
        await close_session_record(session_id, payload)
    except Exception as exc:
        logger.warning("WS close update failed | %s", safe_str(exc))
        await send_immediate({"type": "error", "message": "close_failed"})
        return False

    await flush_outbound_messages()
    await send_immediate(EmotionCloseResponse(type="close_ok").model_dump())

    if trigger_analysis_card and session_id is not None:
        # 욕구 점수는 대화만 보고 매기므로 분석카드와 동시에 시작한다. 한마디는 분석카드를 읽으므로
        # 분석카드가 끝났다는 신호를 기다린다 — 성공·실패·취소 모두 finally에서 보낸다(#146).
        card_settled = asyncio.Event()
        need_task = asyncio.create_task(generate_need_card_async(session_id, card_settled=card_settled))
        _need_card_tasks.add(need_task)
        need_task.add_done_callback(_need_card_tasks.discard)

        # 실패는 여기서 한 번만 남긴다 — 연결이 끊겨 아무도 기다리지 않는 작업도 흔적이 남는다.
        def _log_need_failure(task: asyncio.Task) -> None:
            if task.cancelled() or task.exception() is None:
                return
            exc = task.exception()
            logger.error(
                "need card generation failed after close | session_id=%s | %s",
                session_id,
                safe_str(exc),
                exc_info=exc,
            )

        need_task.add_done_callback(_log_need_failure)

        # 종료 후 카드 생성 시간 계측(#146). 대화 내용은 남기지 않는다.
        card_started = time.monotonic()
        card_error: Exception | None = None
        try:
            card = await asyncio.wait_for(
                generate_analysis_card(session_id),
                timeout=analysis_card_timeout,
            )
        except Exception as exc:
            card_error = exc
        finally:
            # 카드는 저장된 뒤 돌아온다. 전송을 기다리지 않고 바로 한마디 생성을 풀어 준다.
            card_settled.set()

        if card_error is not None:
            logger.info("analysis card timing | session_id=%s ms=%d ok=false", session_id, _elapsed_ms(card_started))
            logger.error(
                "analysis card generation failed after close | session_id=%s | %s",
                session_id,
                safe_str(card_error),
                exc_info=card_error,
            )
            await send_immediate(
                {
                    "type": "analysis_card_failed",
                    "session_id": session_id,
                    "message": "analysis_card_generation_failed",
                }
            )
        else:
            logger.info("analysis card timing | session_id=%s ms=%d ok=true", session_id, _elapsed_ms(card_started))
            await send_immediate(
                {
                    "type": "analysis_card_ready",
                    "session_id": session_id,
                    "card": card,
                }
            )

        # 분석카드 뒤 추가로 기다린 시간 — 앱이 욕구 화면에서 기다리는 구간이다. shield: 시간이 넘어도
        # 작업은 취소하지 않는다(점수와 저장 사이에서 취소되면 계산한 결과가 유실된다).
        need_started = time.monotonic()
        try:
            await asyncio.wait_for(asyncio.shield(need_task), timeout=analysis_card_timeout)
            logger.info("need card total timing | session_id=%s ms=%d ok=true", session_id, _elapsed_ms(need_started))
        except TimeoutError:
            logger.info("need card total timing | session_id=%s ms=%d ok=false", session_id, _elapsed_ms(need_started))
            logger.warning("need card still running after close timeout | session_id=%s", session_id)
        except Exception:
            # 원인은 _log_need_failure가 남긴다.
            logger.info("need card total timing | session_id=%s ms=%d ok=false", session_id, _elapsed_ms(need_started))
    return True


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


async def enter_close_cooldown(
    *,
    session_id: UUID | None,
    cancel_close_step_type: str,
    append_step_marker: Callable[[UUID, str], Awaitable[None]],
    send_ack: bool,
    guard_send: Callable[[dict[str, Any]], Awaitable[None]],
    build_cancel_close_ok_message: Callable[[], dict[str, Any]],
    logger: logging.Logger,
) -> bool:
    try:
        if session_id is None:
            raise ValueError("session_id is required")
        await append_step_marker(session_id, cancel_close_step_type)
    except Exception as exc:
        logger.warning("WS cancel_close marker failed | %s", safe_str(exc))
        if send_ack:
            await guard_send({"type": "error", "message": "cancel_close_failed"})
        return False

    if send_ack:
        await guard_send(build_cancel_close_ok_message())
    return True
