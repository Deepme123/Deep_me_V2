# app/routers/emotion_ws.py
from __future__ import annotations

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from uuid import UUID
import asyncio
import dataclasses
import json
import logging
import os
import random
import time
import weakref
from contextlib import suppress

from sqlalchemy.exc import IntegrityError
from app.db.session import session_scope  # 컨텍스트 매니저 사용
from app.backend.schemas.emotion import (
    ConfirmCloseRequest,
    EmotionOpenRequest,
    EmotionOpenResponse,
    EmotionMessageRequest,
    EmotionMessageResponse,
    EmotionCloseRequest,
    EmotionCloseResponse,
    TaskRecommendRequest,
    TaskRecommendResponse,
)
from app.backend.services.judge_service import (
    JUDGE_MAX_MESSAGES,
    JUDGE_TIMEOUT_SEC,
    FlowDecision,
    attach_memo,
    build_flow_memo,
    count_user_messages,
    in_guided_flow,
    normalize_flow_state,
    remaining_items,
    run_judge,
)
from app.backend.services.convo_flow import STAGE_SAFETY
from app.backend.core.runtime_env import is_test_runtime
from app.backend.services.convo_flow import endings_in
from app.backend.services.turn_timing import NOT_REACHED, TurnTiming, format_turn_timing, ms_since
from app.backend.services.reply_polish import rewrite_instruction, rewrite_rules, tidy_reply
from app.backend.services.llm_service import (
    get_backend_llm_info,
    rewrite_noa_reply,
    stream_noa_response,
)
from app.backend.services.ws_protocol import (
    MSG_CANCEL_CLOSE,
    MSG_CLOSE,
    MSG_CONFIRM_CLOSE,
    MSG_MESSAGE,
    MSG_OPEN,
    MSG_PING,
    MSG_PONG,
    MSG_TASK_RECOMMEND,
    IdleTimeout as ProtocolIdleTimeout,
    InvalidPayload as ProtocolInvalidPayload,
    decode_user_id_from_token as protocol_decode_user_id_from_token,
    cookie_origin_rejected as protocol_cookie_origin_rejected,
    extract_resume_session_id as protocol_extract_resume_session_id,
    resolve_ws_token as protocol_resolve_ws_token,
    ws_recv_safe as protocol_ws_recv_safe,
)
from app.backend.services.ws_post_actions import (
    enter_close_cooldown as post_action_enter_close_cooldown,
    finalize_close as post_action_finalize_close,
    generate_analysis_card_async as post_action_generate_analysis_card_async,
    load_latest_analysis_card_async as post_action_load_latest_analysis_card_async,
    recommend_tasks_async as post_action_recommend_tasks_async,
)
from app.backend.services.ws_session_service import (
    append_step_marker as session_append_step_marker,
    close_session_record as session_close_session_record,
    commit_full_turn as session_commit_full_turn,
    commit_opening_message as session_commit_opening_message,
    load_flow_state as session_load_flow_state,
    save_flow_state as session_save_flow_state,
    create_emotion_session as session_create_emotion_session,
    find_resumable_session as session_find_resumable_session,
    is_session_ended as session_is_session_ended,
    prepare_message_context as session_prepare_message_context,
    with_db as session_with_db,
)
from app.backend.services.greeting_service import (
    pick_greeting_message as greeting_pick_greeting_message,
)
from app.backend.core.greeting_loader import (
    get_greeting_messages as greeting_get_greeting_messages,
)
from app.backend.services.ws_streaming import (
    OutboundWSChannel,
    ws_send_safe as streaming_ws_send_safe,
)
from app.backend.services.stream_bridge import iter_chunks_async
from app.backend.services.ws_utils import (
    LeakGuard as SharedLeakGuard,
    mask_preview,
    safe_str,
)
from app.backend.services.web_test_user import resolve_emotion_user_id
from app.backend.core.prompt_loader import get_judge_prompt, get_system_prompt, get_task_prompt
from app.backend.services.convo_policy import is_activity_turn  # noqa: F401 — test patch point
from app.backend.services.close_policy import (
    CANCEL_CLOSE_STEP_TYPE,
    RESERVED_CONFIRM_CLOSE_TOKEN,  # 테스트가 emotion_ws 모듈을 통해 참조
    StreamingConfirmCloseFilter,
    build_cancel_close_ok_message,
)

logger = logging.getLogger(__name__)
router = APIRouter()
ws_router = router
__all__ = ["ws_router", "router"]

# ──────────────────────────────────────────────────────────────────────────────
# 설정/상수


def judge_fields(result) -> dict:
    """판단 결과 중 값이 있는 칸만(로그·테스트용 이벤트 공용)."""
    if result is None:
        return {}
    return {k: v for k, v in dataclasses.asdict(result).items() if v not in ("", False, (), [])}


def flow_debug_payload(result, decision: FlowDecision, *, user_count: int, elapsed_ms: int) -> dict:
    """테스트 런타임 전용 flow_debug 이벤트 본문: 이번 턴의 단계·흐름 상태·판단 결과·진행 메모."""
    state = decision.state or {}
    wrap = state.get("wrap") or []
    return {
        "type": "flow_debug",
        "user_count": user_count,
        "stage": decision.stage,
        "flow": state.get("flow"),
        "note": decision.note,
        "covered": list(state.get("covered") or []),
        "asked": list(state.get("asked") or []),
        "wrap": list(wrap),
        "wrap_idx": int(state.get("wrap_idx") or 0) if wrap else None,
        "judge_ok": result is not None,
        "judge_ms": elapsed_ms,
        "judge": judge_fields(result),
        "memo": decision.memo,
    }

class WSConfig:
    SESSION_MAX_TURNS: int = int(os.getenv("SESSION_MAX_TURNS", "20"))
    WS_IDLE_TIMEOUT: float = float(os.getenv("WS_IDLE_TIMEOUT", "600"))
    WS_SEND_BUFFER: int = int(os.getenv("WS_SEND_BUFFER", "50"))
    WS_HEARTBEAT_SEC: float = float(os.getenv("WS_HEARTBEAT_SEC", "30"))
    LLM_STREAM_TIMEOUT: float = float(os.getenv("LLM_STREAM_TIMEOUT", "120"))
    RECOMMEND_TIMEOUT: float = float(os.getenv("RECOMMEND_TIMEOUT", "15"))
    # 분석카드 생성 LLM(get_card_provider) 자체 timeout이 LLM_TIMEOUT_SEC
    # 기본값(60초)이므로, 이 값이 그보다 작으면 LLM 응답을 기다리는 도중에
    # asyncio.wait_for가 먼저 만료되어 정상 응답도 TimeoutError로 실패 처리된다.
    # DB 조회/직렬화 오버헤드까지 감안해 60초보다 여유 있게 설정한다.
    ANALYSIS_CARD_TIMEOUT: float = float(os.getenv("ANALYSIS_CARD_TIMEOUT", "75"))
    WS_HISTORY_TURNS: int = max(5, min(10, int(os.getenv("WS_HISTORY_TURNS", "8"))))
    WS_MAX_USER_TEXT_LEN: int = int(os.getenv("WS_MAX_USER_TEXT_LEN", str(8 * 1024)))  # bytes/ASCII-ish
    # [[CONFIRM_CLOSE]] 토큰은 판단기가 마무리 동의(end_ok)를 확인한 메모가 있을 때만 의도된 종료다.
    # 그 외에 user_order가 이 값 미만에서 토큰이 감지되면 LLM 오발생으로 보고 종료를 억제한다.
    MIN_CLOSE_ORDER: int = int(os.getenv("MIN_CLOSE_ORDER", "16"))
    # 판단기(진행 메모) 사용 여부. 끄면 노아가 메모 없이 응답한다.
    JUDGE_ENABLED: bool = os.getenv("JUDGE_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
    # 매 턴 판단 결과(JSON)·진행 메모·고쳐 쓰기 전후 답을 info 로그에 남긴다(검증용). 사용자 말이 섞이므로
    # 기본은 끄고 필요할 때만 켠다. 꺼도 단계·플래그·소요 시간(WS flow)은 남는다. 사용자 메시지 원문은
    # 이 값과 상관없이 로그에 남기지 않는다(받은 글자 수만).
    FLOW_MEMO_LOG: bool = os.getenv("FLOW_MEMO_LOG", "false").strip().lower() in ("1", "true", "yes", "on")
    # 노아 답 고쳐 쓰기 호출 타임아웃(초). 넘기면 고치지 않은 답을 보낸다.
    REPLY_REWRITE_TIMEOUT: float = float(os.getenv("REPLY_REWRITE_TIMEOUT", "20"))
    # 세션 오픈 직후 서버가 먼저 인사 메시지를 보내기 전 대기하는 시간(초).
    # 곧바로 뜨는 느낌보다 자연스러운 텀을 주기 위함.
    GREETING_DELAY_MIN_SEC: float = float(os.getenv("GREETING_DELAY_MIN_SEC", "1.0"))
    GREETING_DELAY_MAX_SEC: float = float(os.getenv("GREETING_DELAY_MAX_SEC", "2.0"))

CFG = WSConfig()

class TurnLimitReached(Exception):
    """Raised when a session has reached the configured turn limit."""

class SendBackpressure(Exception):
    """Raised when websocket send queue is saturated."""

# ──────────────────────────────────────────────────────────────────────────────
# 연결 핸들러
#
# 연결 하나(WebSocket 하나)의 생명주기 전체(인증→accept→오프닝 인사→메시지
# 루프→종료)를 담당한다. 이전에는 이 상태(session_id, leak_guard 등)를 라우터
# 함수 안의 nonlocal 클로저로 들고 있었는데, 메서드 단위로 쪼개 가독성을
# 높이기 위해 인스턴스 상태로 옮겼다. 모듈 최상위에 import된 이름들
# (session_with_db, get_system_prompt, CFG 등)은 테스트가 monkeypatch로
# 직접 오버라이드하는 지점이라 그대로 자유 함수 호출 형태로 남겨뒀다.


# 세션별 턴 잠금. 재연결로 같은 세션에 핸들러가 둘 붙을 수 있다 — 이전 핸들러는 소켓이 죽어도 진행 중인 턴(LLM
# 응답·커밋·종료)을 끝까지 돈다. 두 턴이 겹치면 같은 step_order를 계산해 커밋이 충돌하거나, 이전 턴이 세션을 닫은 뒤
# 새 연결이 끝난 세션에 말을 쌓는다. 한 세션의 턴은 한 번에 하나만 돌게 한다. 프로세스 안 잠금이라 서버가 프로세스
# 하나로 돈다는 전제에 기댄다(render.yaml startCommand에 --workers 없음. Render 대시보드의 Start Command·
# WEB_CONCURRENCY가 이와 다르면 재연결이 다른 프로세스로 가 잠금이 듣지 않는다). 잠금을 쥔 핸들러가 없으면 항목은 사라진다.
_session_turn_locks: "weakref.WeakValueDictionary[UUID, asyncio.Lock]" = weakref.WeakValueDictionary()


def _session_turn_lock(session_id: UUID) -> asyncio.Lock:
    lock = _session_turn_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_turn_locks[session_id] = lock
    return lock


class _EmotionWSHandler:
    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.session_id: UUID | None = None
        self.leak_guard = SharedLeakGuard()
        self.sys_fp: set[int] = set()
        self.shutdown = asyncio.Event()
        self.recommend_fuse_tripped = False
        # None이면 액티비티를 이미 제안했는지 DB에서 확인한다(이어 붙인 세션). 새 세션은 제안한 적이 없다.
        self.activity_fired: bool | None = False
        self.auth_user_id = None
        self.outbound: OutboundWSChannel | None = None
        self.send_task: asyncio.Task | None = None

    # ── 저수준 송신/종료 ────────────────────────────────────────────────

    async def close_ws(self, code: int = 1000, reason: str = "") -> None:
        if self.shutdown.is_set():
            return
        self.shutdown.set()
        with suppress(Exception):
            await self.websocket.close(code=code, reason=reason)

    async def guard_send(self, data: dict) -> None:
        await self.outbound.guard_send(data)

    async def flush_outbound_messages(self) -> None:
        await self.outbound.flush()

    async def _close_session_record_async(
        self, session_id_arg: UUID, payload: EmotionCloseRequest
    ) -> None:
        await session_with_db(session_close_session_record, session_id_arg, payload)

    async def _append_step_marker_async(self, session_id_arg: UUID, step_type: str) -> None:
        await session_with_db(session_append_step_marker, session_id_arg, step_type)

    async def finalize_close(
        self,
        payload: EmotionCloseRequest,
        *,
        trigger_analysis_card: bool = False,
    ) -> bool:
        return await post_action_finalize_close(
            session_id=self.session_id,
            payload=payload,
            trigger_analysis_card=trigger_analysis_card,
            close_session_record=self._close_session_record_async,
            flush_outbound_messages=self.flush_outbound_messages,
            send_immediate=lambda data: streaming_ws_send_safe(self.websocket, data, logger=logger),
            generate_analysis_card=post_action_generate_analysis_card_async,
            analysis_card_timeout=CFG.ANALYSIS_CARD_TIMEOUT,
            logger=logger,
        )

    async def _create_session_and_send_open_ok(self, uid) -> None:
        try:
            session = await session_with_db(session_create_emotion_session, uid)
        except IntegrityError as ie:
            logger.warning("WS session create FK failed; retrying anonymous | %s", safe_str(ie))
            session = await session_with_db(session_create_emotion_session, None)

        self.session_id = session.session_id

        system_prompt = get_system_prompt()
        self.sys_fp = self.leak_guard.fingerprint(system_prompt)

        await self.guard_send(EmotionOpenResponse(
            type="open_ok",
            session_id=self.session_id,
            turns=0,
        ).model_dump())

    async def _resume_session_and_send_open_ok(self, uid, session_id: UUID) -> bool:
        """재연결이면 기존 세션에 다시 붙고 open_ok만 보낸다(첫 인사 없음). 이을 수 없으면 False.

        대화 이력·흐름 상태·종료 확인 상태는 모두 DB에서 읽으므로 세션 ID만 이으면 맥락이 이어진다.
        """
        found = await session_with_db(session_find_resumable_session, session_id, uid)
        if found is None:
            logger.info("WS resume rejected, opening new session | requested=%s", session_id)
            return False
        self.session_id, turns = found
        self.activity_fired = None

        system_prompt = get_system_prompt()
        self.sys_fp = self.leak_guard.fingerprint(system_prompt)

        await self.guard_send(EmotionOpenResponse(
            type="open_ok",
            session_id=self.session_id,
            turns=turns,
        ).model_dump())
        # 이전 연결이 끝인사 턴을 돌고 있을 수 있다(세션 종료 → 분석 카드 생성까지 턴 잠금을 쥠). 그 턴이 끝난 뒤에
        # 판단해야 생성 중인 카드를 '실패'로 보내지 않고, 아직 닫히기 전이어도 종료를 놓치지 않는다.
        async with _session_turn_lock(self.session_id):
            if await self._session_ended():
                # 그 종료·분석 카드는 죽은 소켓으로 갔으므로 다시 보내고 연결을 닫는다(정상 종료와 같은 수명).
                await self._replay_close()
                await self.close_ws()
        return True

    async def enter_close_cooldown(self, *, send_ack: bool) -> bool:
        return await post_action_enter_close_cooldown(
            session_id=self.session_id,
            cancel_close_step_type=CANCEL_CLOSE_STEP_TYPE,
            append_step_marker=self._append_step_marker_async,
            send_ack=send_ack,
            guard_send=self.guard_send,
            build_cancel_close_ok_message=build_cancel_close_ok_message,
            logger=logger,
        )

    # ── 판단기 ─────────────────────────────────────────────────────────

    async def _load_flow_state(self) -> dict:
        """세션의 데모 1.2 흐름 상태. 실패하면 기본 상태(자유 대화)로 진행한다."""
        try:
            raw = await session_with_db(session_load_flow_state, self.session_id)
        except Exception as e:
            logger.warning("WS flow state load failed | %s", safe_str(e))
            raw = None
        return normalize_flow_state(raw)

    async def _save_flow_state(self, state: dict) -> None:
        try:
            await session_with_db(session_save_flow_state, self.session_id, state)
        except Exception as e:
            logger.warning("WS flow state save failed | %s", safe_str(e))

    def _log_flow_turn(self, *, elapsed_ms: int, result, decision: FlowDecision, user_count: int) -> None:
        """턴마다 판단 결과와 진행 메모를 남긴다(실패율·소요 시간 확인용)."""
        base = (
            f"WS flow | session_id={self.session_id} user_count={user_count} "
            f"judge={'ok' if result is not None else 'FAILED'} ms={elapsed_ms} "
            f"stage={decision.stage} flow={decision.state.get('flow')} "
            f"close={decision.force_close} note={decision.note or '-'} "
            f"dropped={','.join(decision.dropped) or '-'}"
        )
        if not CFG.FLOW_MEMO_LOG:
            logger.info(base)
            return
        raw = judge_fields(result)
        logger.info(
            "%s | judge_json=%s | memo=%s",
            base,
            mask_preview(json.dumps(raw, ensure_ascii=False), 600),
            mask_preview(decision.memo, 600),
        )

    async def _build_progress_memo(
        self,
        judge_convo: list[tuple[str, str]],
        flow_state: dict,
        *,
        include_context: bool = False,
    ) -> FlowDecision:
        """판단기 → 흐름 상태 갱신 → 진행 메모. 판단기가 실패해도 서버 규칙은 돌고,
        흐름 계산 자체가 실패하면 메모 없음(상태 유지)으로 폴백한다."""
        if not CFG.JUDGE_ENABLED:
            return FlowDecision("", flow_state)
        started = time.perf_counter()
        result = None
        try:
            judge_prompt = get_judge_prompt()
            if not judge_prompt:
                return FlowDecision("", flow_state)  # 프롬프트가 없으면 판단기는 꺼진 것으로 본다.
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    run_judge,
                    judge_prompt,
                    judge_convo,
                    frozenset(flow_state.get("covered") or ()),
                    frozenset(flow_state.get("asked") or ()),
                    tuple(remaining_items(flow_state)),
                ),
                timeout=JUDGE_TIMEOUT_SEC + 2,
            )
        except Exception as e:
            logger.warning(
                "WS judge skipped | session_id=%s error=%s: %s",
                self.session_id,
                type(e).__name__,
                safe_str(e),
            )
            result = None
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if result is not None and result.risk:
            logger.warning("WS judge risk flagged | session_id=%s", self.session_id)

        user_count = count_user_messages(judge_convo)
        user_text = judge_convo[-1][1] if judge_convo and judge_convo[-1][0] == "user" else ""
        last_noah = judge_convo[-2][1] if len(judge_convo) >= 2 and judge_convo[-2][0] == "assistant" else ""
        try:
            decision = build_flow_memo(
                flow_state,
                result,
                user_count,
                user_text=user_text,
                last_noah_text=last_noah,
                include_context=include_context,
            )
        except Exception:
            # 흐름 규칙의 버그가 채팅을 막지 않게 한다(이 턴은 메모 없이 진행, 상태는 그대로).
            logger.exception("WS flow decide failed | session_id=%s", self.session_id)
            return FlowDecision("", flow_state)
        self._log_flow_turn(
            elapsed_ms=elapsed_ms, result=result, decision=decision, user_count=user_count
        )
        # 테스트 서버(로컬 포함)에서만 이번 턴의 단계를 클라이언트에 알린다(테스트 페이지 표시용).
        # 앱은 모르는 타입을 무시한다.
        if is_test_runtime():
            await self.guard_send(
                flow_debug_payload(result, decision, user_count=user_count, elapsed_ms=elapsed_ms)
            )
        return decision

    # ── 사용자 메시지(MSG_MESSAGE) 처리 ────────────────────────────────

    async def handle_message(self, msg: dict) -> bool:
        """MSG_MESSAGE 처리. True 반환 시 루프 종료."""
        if not self.session_id:
            await self.guard_send({"type": "error", "message": "no session"})
            return False

        try:
            payload = EmotionMessageRequest(**msg)
        except Exception as e:
            await self.guard_send({"type": "error", "message": f"bad message payload: {e}"})
            return False

        user_text = payload.text or ""
        if len(user_text.encode("utf-8")) > CFG.WS_MAX_USER_TEXT_LEN:
            await self.guard_send({"type": "error", "message": "message_too_large"})
            return False
        logger.info("WS recv user | session_id=%s chars=%d", self.session_id, len(user_text))
        timing = TurnTiming()

        async with _session_turn_lock(self.session_id):
            # 기다리는 동안 이전 연결의 끝인사 턴이 세션을 닫았을 수 있다.
            if await self._session_ended():
                await self._replay_close()
                return True
            try:
                return await self._run_turn(user_text, timing)
            finally:
                # 실패·끊김(취소)으로 끝난 턴도 남긴다.
                logger.info(format_turn_timing(self.session_id, timing))

    async def _session_ended(self) -> bool:
        try:
            return await session_with_db(session_is_session_ended, self.session_id)
        except Exception as e:
            logger.warning("WS session ended check failed | %s", safe_str(e))
            return False

    async def _replay_close(self) -> None:
        """이전 연결이 이미 닫은 세션: 그 연결이 죽은 소켓으로 보낸 종료·분석 카드를 이 연결로 다시 보낸다."""
        logger.info("WS turn on closed session, replaying close | session_id=%s", self.session_id)
        await self.flush_outbound_messages()
        await streaming_ws_send_safe(
            self.websocket, EmotionCloseResponse(type="close_ok").model_dump(), logger=logger
        )
        try:
            card = await post_action_load_latest_analysis_card_async(self.session_id)
        except Exception as e:
            logger.warning("WS replay close card load failed | %s", safe_str(e))
            card = None
        if card is None:
            message = {
                "type": "analysis_card_failed",
                "session_id": self.session_id,
                "message": "analysis_card_generation_failed",
            }
        else:
            message = {"type": "analysis_card_ready", "session_id": self.session_id, "card": card}
        await streaming_ws_send_safe(self.websocket, message, logger=logger)

    async def _run_turn(self, user_text: str, timing: TurnTiming | None = None) -> bool:
        """사용자 말 한 턴(노아 답 생성·저장, 필요하면 종료). 세션 턴 잠금 안에서만 부른다.
        [timing]에 단계별 시간을 채운다(#150, 로그는 호출부가 남긴다)."""
        timing = timing or TurnTiming()

        try:
            stage_started = time.perf_counter()
            prep = await session_with_db(
                lambda db: session_prepare_message_context(
                    db,
                    self.session_id,
                    user_text,
                    ws_history_turns=CFG.WS_HISTORY_TURNS,
                    already_fired=self.activity_fired,
                    judge_history_messages=JUDGE_MAX_MESSAGES if CFG.JUDGE_ENABLED else 0,
                )
            )
            want_activity = bool(prep.get("want_activity"))
            user_order = int(prep.get("user_order") or 0)
            assistant_order = int(prep.get("assistant_order") or 0)
            convo = prep.get("conversation") or []
            judge_convo = prep.get("judge_conversation") or convo
            timing.prep_ms = ms_since(stage_started)
            timing.user_count = count_user_messages(judge_convo)
        except TurnLimitReached:
            await self.guard_send({"type": "limit", "message": "max turns reached"})
            return False
        except Exception as e:
            logger.exception("WS DB fetch failed")
            timing.outcome = "db_failed"
            await self.guard_send({"type": "error", "message": f"db_failed: {safe_str(e)}"})
            return False

        flow_state = await self._load_flow_state()
        # 판단기 흐름이 켜져 있으면 키워드 액티비티(미션) 제안을 끼우지 않는다(데모 1.2에 없는 개입).
        # 흐름을 끈 구형 경로에서도 정리 중 상태가 남아 있으면 막는다.
        if want_activity and (CFG.JUDGE_ENABLED or in_guided_flow(flow_state)):
            want_activity = False

        try:
            system_prompt = get_system_prompt()
            task_prompt = get_task_prompt() if want_activity else None
        except Exception as e:
            logger.exception("WS prompt load failed")
            timing.outcome = "prompt_failed"
            await self.guard_send({"type": "error", "message": f"prompt_failed: {safe_str(e)}"})
            return False

        # 판단기 결과로 정해지는 값들. 판단기는 스트림 시작 후(message_start 뒤)에 돌기 때문에
        # 스트림 함수는 이 변수를 호출 시점에 읽는다.
        close_ordered = False
        force_close = False
        decision = FlowDecision("", flow_state)

        assistant_chunks: list[str] = []
        close_filter = StreamingConfirmCloseFilter()
        end_by_token = False

        async def _consume_stream() -> str:
            """노아 답을 끝까지 모은다([[CONFIRM_CLOSE]]는 걸러 낸다). 보내기는 다듬은 뒤에 한다."""
            nonlocal end_by_token
            raw = ""
            async for piece in iter_chunks_async(
                stream_noa_response(
                    system_prompt=system_prompt,
                    task_prompt=task_prompt,
                    conversation=convo,
                    temperature=0.7,
                    max_tokens=1500,
                )
            ):
                raw += close_filter.feed(piece)
                if close_filter.end_detected:
                    break
            raw += close_filter.flush()
            end_by_token = close_filter.end_detected
            return raw

        async def _polish(raw: str) -> str:
            """데모 1.2 ⑤: 고쳐 쓸 문장이 있으면 한 번 고쳐 쓰고, 규칙으로 정리한다.
            고쳐 쓰기가 실패하거나 늦으면 초안을 그대로 정리해 보낸다. 고쳐 쓰기는 판단기 흐름이 켜졌을 때만
            한다(꺼지면 사용자 말 이력이 노아용으로 잘려 '쓰지 않은 감정 말'을 잘못 판정한다)."""
            max_emoji = 1 if "이모지 하나" in decision.memo else 0

            def _clean(text: str) -> str:
                # 검사는 실제로 나갈 글(정리한 글)에 한다.
                return tidy_reply(
                    self.leak_guard.sanitize_out(text, self.sys_fp), max_emoji=max_emoji, user_text=user_text
                )

            draft = _clean(raw)
            rules = (
                rewrite_rules(
                    draft,
                    [text for role, text in judge_convo if role == "user"],
                    safety=decision.stage == STAGE_SAFETY,
                    avoid_endings=decision.avoid_endings,
                )
                if CFG.JUDGE_ENABLED
                else []
            )
            if rules:
                timing.rewritten = tuple(r.kind for r in rules)
                rewrite_started = time.perf_counter()
                try:
                    fixed = await asyncio.wait_for(
                        asyncio.to_thread(
                            rewrite_noa_reply,
                            instruction=rewrite_instruction(rules, avoid_endings=decision.avoid_endings),
                            draft=draft,
                            timeout_sec=CFG.REPLY_REWRITE_TIMEOUT,
                        ),
                        timeout=CFG.REPLY_REWRITE_TIMEOUT + 2,
                    )
                    fixed = (fixed or "").replace(RESERVED_CONFIRM_CLOSE_TOKEN, "").strip()
                    before = draft
                    if fixed:
                        draft = _clean(fixed)
                    # 고쳐 쓴 뒤에도 금지 어미가 남았으면(LLM이 또 어김) 로그로만 남기고 그대로 보낸다.
                    still = [k for k in endings_in(draft) if k in decision.avoid_endings]
                    line = (
                        f"WS reply rewrite | session_id={self.session_id} "
                        f"rules={','.join(r.kind for r in rules)} applied={bool(fixed)} "
                        f"ending_left={','.join(still) or '-'}"
                    )
                    if CFG.FLOW_MEMO_LOG:
                        line += f" | draft={mask_preview(before, 600)} | fixed={mask_preview(draft, 600)}"
                    logger.info(line)
                except Exception as e:
                    logger.warning(
                        "WS reply rewrite skipped | session_id=%s error=%s: %s",
                        self.session_id,
                        type(e).__name__,
                        safe_str(e),
                    )
                finally:
                    timing.rewrite_ms = ms_since(rewrite_started)
            return draft

        stream_failed_reason: str | None = None
        noa_started: float | None = None
        # 판단기는 노아 응답 앞에서 길게는 수십 초 걸릴 수 있어, 클라이언트가 입력 중 표시를 띄울 수
        # 있도록 message_start를 판단기 호출 전에 보낸다.
        await self.guard_send(EmotionMessageResponse(type="message_start").model_dump())
        try:
            # 노아 응답 전에 판단기가 대화 전체를 보고 진행 메모를 만든다(실패해도 서버 규칙으로 진행).
            stage_started = time.perf_counter()
            decision = await self._build_progress_memo(
                judge_convo,
                flow_state,
                # 판단기 이력이 노아 이력보다 길면 노아는 앞부분을 못 본다.
                include_context=len(judge_convo) > len(convo),
            )
            timing.judge_ms = ms_since(stage_started)
            close_ordered = decision.close_ordered
            force_close = decision.force_close
            convo = attach_memo(convo, decision.memo)
            noa_started = time.perf_counter()
            raw = await asyncio.wait_for(_consume_stream(), timeout=CFG.LLM_STREAM_TIMEOUT)
            timing.noa_ms = ms_since(noa_started)
            # 앱은 delta를 모아 message_end에서 보여 주므로, 다듬은 답을 delta 하나로 보낸다.
            final = await _polish(raw)
            if final:
                assistant_chunks.append(final)
                logger.debug("WS delta | %s", mask_preview(final))
                await self.guard_send(EmotionMessageResponse(type="message_delta", delta=final).model_dump())
        except asyncio.TimeoutError:
            stream_failed_reason = "stream_timeout"
            logger.error(
                "WS assistant reply timed out | session_id=%s timeout=%ss",
                self.session_id,
                CFG.LLM_STREAM_TIMEOUT,
            )
        except SendBackpressure:
            # 클라이언트 쪽 송신 지연이라 장애 알림 대상이 아니다.
            stream_failed_reason = "send_backpressure"
        except Exception as e:
            stream_failed_reason = f"stream_failed:{safe_str(e)}"
            logger.exception("WS assistant reply failed | session_id=%s", self.session_id)
        finally:
            # 노아 생성 중 시간 초과·실패로 끝난 턴도 거기까지 걸린 시간을 남긴다.
            if noa_started is not None and timing.noa_ms == NOT_REACHED:
                timing.noa_ms = ms_since(noa_started)
            await self.guard_send(EmotionMessageResponse(type="message_end").model_dump())
            timing.reply_ms = timing.since_received()

        if stream_failed_reason:
            timing.outcome = stream_failed_reason.split(":", 1)[0]
            await self.guard_send({"type": "error", "message": stream_failed_reason, "turn_dropped": True})
            return False

        # [[CONFIRM_CLOSE]]는 STEP 12(마무리)에서만 유효.
        # 너무 이른 단계에서 감지되면 LLM 오발생으로 판단해 세션 종료를 억제한다.
        if end_by_token and user_order < CFG.MIN_CLOSE_ORDER and not close_ordered:
            logger.warning(
                "WS [[CONFIRM_CLOSE]] suppressed at early turn | user_order=%s min=%s",
                user_order,
                CFG.MIN_CLOSE_ORDER,
            )
            end_by_token = False
        # 끝인사 턴은 노아가 토큰을 빠뜨려도 답을 보낸 뒤 서버가 종료한다.
        if force_close:
            end_by_token = True

        assistant_text = "".join(assistant_chunks).strip()
        if not assistant_text:
            logger.error("WS assistant reply empty | session_id=%s", self.session_id)
            timing.outcome = "empty_assistant_response"
            await self.guard_send({"type": "error", "message": "empty_assistant_response", "turn_dropped": True})
            return False

        stage_started = time.perf_counter()
        try:
            await session_with_db(
                session_commit_full_turn,
                self.session_id,
                user_text,
                assistant_text,
                user_order,
                assistant_order,
                add_activity_marker=want_activity,
            )
        except TurnLimitReached:
            await self.guard_send({"type": "limit", "message": "max turns reached"})
            return False
        except Exception:
            logger.exception("WS assistant-step commit failed")
            timing.outcome = "commit_failed"
            await self.guard_send({"type": "error", "message": "server_error:assistant_step_commit"})
            return False

        timing.commit_ms = ms_since(stage_started)
        await self._save_flow_state(decision.state)

        if want_activity:
            self.activity_fired = True

        await self.guard_send(
            EmotionMessageResponse(type="message", message=assistant_text).model_dump()
        )
        timing.total_ms = timing.since_received()
        timing.outcome = "closed" if end_by_token else "ok"

        if end_by_token:
            close_payload = EmotionCloseRequest()
            return await self.finalize_close(close_payload, trigger_analysis_card=True)

        if want_activity:
            if self.recommend_fuse_tripped:
                await self.guard_send({"type": "error", "message": "recommend_unavailable"})
            else:
                try:
                    items = await asyncio.wait_for(
                        post_action_recommend_tasks_async(self.session_id, 5),
                        timeout=CFG.RECOMMEND_TIMEOUT,
                    )
                except Exception as e:
                    self.recommend_fuse_tripped = True
                    logger.warning("task recommend failed | %s", safe_str(e))
                    await self.guard_send({"type": "error", "message": "recommend_unavailable"})
                else:
                    if items:
                        await self.guard_send(
                            TaskRecommendResponse(type="task_recommend_ok", items=items).model_dump()
                        )

        return False

    # ── 세션 오픈 직후, 사용자 입력 없이 서버가 먼저 인사 메시지를 보냄 ──

    async def send_opening_greeting(self) -> None:
        # DB 기반 선택(카운터 조회/증가)이 실패해도 인사말 자체는 항상 나가야 하므로,
        # 실패 시 DB에 의존하지 않는 무작위 선택으로 폴백한다.
        try:
            _, greeting_text = await session_with_db(greeting_pick_greeting_message)
        except Exception:
            logger.exception(
                "WS opening greeting selection failed, falling back to random pick | session_id=%s",
                self.session_id,
            )
            try:
                greeting_text = random.choice(greeting_get_greeting_messages())
            except Exception:
                logger.exception(
                    "WS opening greeting fallback pick failed | session_id=%s", self.session_id
                )
                return

        delay = random.uniform(CFG.GREETING_DELAY_MIN_SEC, CFG.GREETING_DELAY_MAX_SEC)
        await asyncio.sleep(delay)

        try:
            await self.guard_send(EmotionMessageResponse(type="message_start").model_dump())
            await self.guard_send(
                EmotionMessageResponse(type="message", message=greeting_text).model_dump()
            )
            await self.guard_send(EmotionMessageResponse(type="message_end").model_dump())
        except Exception:
            logger.exception("WS opening greeting send failed | session_id=%s", self.session_id)
            return

        # 클라이언트에는 이미 전달된 상태이므로, 이후 DB 커밋(기록/카운터) 실패는
        # 인사말 누락으로 이어지지 않는다 — 별도로 로그만 남긴다.
        try:
            await session_with_db(session_commit_opening_message, self.session_id, greeting_text)
        except Exception:
            logger.exception(
                "WS opening greeting commit failed (message already sent) | session_id=%s",
                self.session_id,
            )

    # ── 연결 직후 인증된 사용자 기준으로 세션 자동 오픈 ──────────────────

    async def bootstrap_open_if_possible(self) -> bool:
        try:
            uid = self.auth_user_id
            if not uid:
                return False

            # user 존재 검증 (없으면 중단) — 지연 import로 순환참조 방지
            from app.backend.models.user import User

            user_exists = await session_with_db(lambda db: db.get(User, uid) is not None)
            if not user_exists:
                logger.warning("bootstrap: user not found | user_id=%s", uid)
                await self.websocket.close(code=4401, reason="user_not_found")
                return False

            # 앱은 백그라운드 복귀·연결 끊김 뒤 다시 연결할 때 기존 세션 ID를 쿼리로 보낸다. 새로 만들면
            # 화면에 남은 대화 뒤에 첫 인사가 다시 나오고, 노아는 이전 대화를 모른다.
            resume_id = protocol_extract_resume_session_id(self.websocket)
            if resume_id and await self._resume_session_and_send_open_ok(uid, resume_id):
                logger.info("WS resumed | session_id=%s user_id=%s", self.session_id, uid)
                return True

            await self._create_session_and_send_open_ok(uid)

            llm_info = get_backend_llm_info()
            logger.info(
                "WS connected | session_id=%s user_id=%s provider=%s model=%s",
                self.session_id,
                uid,
                llm_info.provider,
                llm_info.model,
            )
            logger.info("WS bootstrap open_ok sent | session_id=%s", self.session_id)
            await self.send_opening_greeting()
        except Exception:
            logger.exception("WS bootstrap open failed")
            await self.close_ws(code=1011, reason="bootstrap_failed")
            return False
        return True

    # ── 메시지 타입별 디스패치 ────────────────────────────────────────

    async def dispatch(self, msg: dict) -> bool:
        """수신 메시지 1건을 타입별로 처리한다. True 반환 시 루프 종료."""
        try:
            logger.debug("WS PARSED | %s", msg.get("type"))
        except Exception:
            pass

        typ = msg.get("type")

        if typ == MSG_PING:
            await self.guard_send({"type": MSG_PONG})
            return False

        # ── 세션 열기
        if typ == MSG_OPEN:
            if not self.auth_user_id:
                await self.guard_send({"type": "error", "message": "auth_required"})
                await self.close_ws(code=4401, reason="auth_required")
                return True

            if self.session_id:
                await self.guard_send(EmotionOpenResponse(
                    type="open_ok",
                    session_id=self.session_id,
                    turns=0,
                ).model_dump())
                return False
            try:
                EmotionOpenRequest(**msg)
            except Exception as e:
                await self.guard_send({"type": "error", "message": f"bad open payload: {e}"})
                return False

            await self._create_session_and_send_open_ok(self.auth_user_id)
            return False

        # ── 사용자 메시지 처리
        if typ == MSG_MESSAGE:
            return await self.handle_message(msg)

        # ── 세션 종료
        if typ == MSG_CLOSE:
            if not self.session_id:
                await self.guard_send({"type": "error", "message": "no session"})
                return False

            try:
                payload = EmotionCloseRequest(**msg)
            except Exception as e:
                await self.guard_send({"type": "error", "message": f"bad close payload: {e}"})
                return False

            return await self.finalize_close(payload)

        if typ == MSG_CONFIRM_CLOSE:
            if not self.session_id:
                await self.guard_send({"type": "error", "message": "no session"})
                return False

            try:
                ConfirmCloseRequest(**msg)
                payload = EmotionCloseRequest(
                    emotion_label=msg.get("emotion_label"),
                    topic=msg.get("topic"),
                    trigger_summary=msg.get("trigger_summary"),
                    insight_summary=msg.get("insight_summary"),
                )
            except Exception as e:
                await self.guard_send({"type": "error", "message": f"bad confirm close payload: {e}"})
                return False

            return await self.finalize_close(payload, trigger_analysis_card=True)

        if typ == MSG_CANCEL_CLOSE:
            if not self.session_id:
                await self.guard_send({"type": "error", "message": "no session"})
                return False

            await self.enter_close_cooldown(send_ack=True)
            return False

        # ── 태스크 추천
        if typ == MSG_TASK_RECOMMEND:
            if not self.session_id:
                await self.guard_send({"type": "error", "message": "no session"})
                return False

            try:
                payload = TaskRecommendRequest(**msg)
            except Exception as e:
                await self.guard_send({"type": "error", "message": f"bad task payload: {e}"})
                return False

            if self.recommend_fuse_tripped:
                await self.guard_send({"type": "error", "message": "recommend_unavailable"})
                return False

            try:
                recs = await asyncio.wait_for(
                    post_action_recommend_tasks_async(self.session_id, payload.max_items or 5),
                    timeout=CFG.RECOMMEND_TIMEOUT,
                )
            except Exception as e:
                self.recommend_fuse_tripped = True
                logger.exception("task recommend failed | session_id=%s", self.session_id)
                await self.guard_send({"type": "error", "message": f"recommend failed: {safe_str(e)}"})
                return False

            await self.guard_send(TaskRecommendResponse(
                type="task_recommend_ok",
                items=recs,
            ).model_dump())
            return False

        await self.guard_send({"type": "error", "message": f"unknown type: {typ}"})
        return False

    # ── 연결 전체 생명주기 ────────────────────────────────────────────

    async def run(self) -> None:
        websocket = self.websocket

        # Pre-accept JWT validation (header → query → cookie)
        raw_token, from_cookie = protocol_resolve_ws_token(websocket)
        if protocol_cookie_origin_rejected(websocket, from_cookie=from_cookie):
            await websocket.close(code=4403, reason="origin_not_allowed")
            return
        self.auth_user_id = protocol_decode_user_id_from_token(raw_token)
        if raw_token and not self.auth_user_id:
            await websocket.close(code=4401, reason="invalid_token")
            return
        try:
            with session_scope() as db:
                self.auth_user_id = resolve_emotion_user_id(db, self.auth_user_id)
        except HTTPException:
            await websocket.close(code=4401, reason="auth_required")
            return
        except Exception:
            await websocket.close(code=1011, reason="auth_resolve_failed")
            return

        subproto = websocket.headers.get("sec-websocket-protocol")
        await websocket.accept(subprotocol=subproto if subproto else None)

        self.outbound = OutboundWSChannel(
            websocket=websocket,
            heartbeat_sec=CFG.WS_HEARTBEAT_SEC,
            send_buffer=CFG.WS_SEND_BUFFER,
            shutdown=self.shutdown,
            logger=logger,
            close_ws=self.close_ws,
            send_backpressure_error=SendBackpressure,
            ping_message={"type": MSG_PING},
        )

        self.send_task = asyncio.create_task(self.outbound.sender())

        # Auth token is required; bootstrap immediately.
        ok = await self.bootstrap_open_if_possible()
        if not ok:
            with suppress(Exception):
                self.send_task.cancel()
                await asyncio.gather(self.send_task, return_exceptions=True)
            return

        try:
            while not self.shutdown.is_set():
                # 수신을 먼저 기다림
                try:
                    msg = await protocol_ws_recv_safe(
                        websocket,
                        timeout=CFG.WS_IDLE_TIMEOUT,
                        raise_on_timeout=True,
                        strict_json=True,
                    )
                except ProtocolIdleTimeout:
                    await self.guard_send({"type": "error", "message": "idle_timeout"})
                    break
                except WebSocketDisconnect:
                    break
                except ProtocolInvalidPayload as e:
                    await self.guard_send({"type": "error", "message": str(e)})
                    await self.close_ws(code=1007, reason=str(e))
                    break
                except Exception as e:
                    logger.warning("WS recv failed | %s", safe_str(e))
                    await self.guard_send({"type": "error", "message": "recv_failed"})
                    break
                if msg is None or self.shutdown.is_set():
                    continue

                if await self.dispatch(msg):
                    break

        except WebSocketDisconnect:
            self.shutdown.set()
        except SendBackpressure:
            logger.warning("WS closed due to send backpressure")
        except Exception:
            logger.exception("WS fatal error")
            with suppress(Exception):
                await streaming_ws_send_safe(websocket, {"type": "error", "message": "fatal"}, logger=logger)
        finally:
            self.shutdown.set()
            with suppress(Exception):
                self.send_task.cancel()
                await asyncio.gather(self.send_task, return_exceptions=True)
            with suppress(Exception):
                await websocket.close()


# ──────────────────────────────────────────────────────────────────────────────
# 라우터

@router.websocket("/ws/emotion")
async def ws_emotion(websocket: WebSocket) -> None:
    await _EmotionWSHandler(websocket).run()
