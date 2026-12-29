from __future__ import annotations

import asyncio
from typing import Callable, TypeVar
from uuid import UUID

from sqlmodel import Session, select

from app.db.session import session_scope
from app.core.models.emotion import EmotionSession, EmotionStep, session_has_risk
from app.backend.schemas.emotion import EmotionCloseRequest
from app.backend.services.convo_policy import ACTIVITY_STEP_TYPE, is_activity_turn
from app.backend.services.ws_utils import transcript_rows_to_conversation
from app.core.clock import utcnow

T = TypeVar("T")


def run_with_session(fn: Callable[[Session], T], *args, **kwargs) -> T:
    with session_scope() as db:
        return fn(db, *args, **kwargs)


async def with_db(fn: Callable[[Session], T], *args, **kwargs) -> T:
    return await asyncio.to_thread(run_with_session, fn, *args, **kwargs)


def create_emotion_session(db: Session, user_id: UUID | None) -> EmotionSession:
    session = EmotionSession(
        user_id=user_id,
        started_at=utcnow(),
        emotion_label=None,
        topic=None,
        trigger_summary=None,
        insight_summary=None,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def find_resumable_session(db: Session, session_id: UUID, user_id: UUID) -> tuple[UUID, int] | None:
    """재연결로 이어 붙일 세션: (세션 ID, 사용자 턴 수).

    이 사용자의 세션이고 사용자가 한 번 이상 말했을 때만 돌려준다. 아니면 None(새 세션을 연다).
    끝난 세션도 돌려준다 — 끊긴 사이 이전 연결의 끝인사 턴이 세션을 닫았으면, 새 세션 대신 그 종료를 다시 보내야
    화면에 남은 대화 뒤에 첫 인사가 붙지 않는다(종료 여부는 핸들러가 턴 잠금 안에서 다시 본다).
    """
    session = db.get(EmotionSession, session_id)
    if session is None or session.user_id != user_id:
        return None
    turns = len(
        db.exec(
            select(EmotionStep.step_id)
            .where(EmotionStep.session_id == session_id)
            .where(EmotionStep.step_type == "user")
        ).all()
    )
    # 사용자가 한 번도 말하지 않은 세션은 잇지 않는다. 첫 인사가 오기 전에 끊겼다면 화면에는 인사가 없는데 이으면
    # 인사 없는 빈 대화가 되고, 노아 이력에는 사용자가 못 본 인사가 남는다. 새 세션과 인사가 낫다.
    if turns == 0:
        return None
    return session.session_id, turns


def is_session_ended(db: Session, session_id: UUID) -> bool:
    session = db.get(EmotionSession, session_id)
    return session is not None and session.ended_at is not None


def prepare_message_context(
    db: Session,
    session_id: UUID,
    user_text: str,
    *,
    ws_history_turns: int,
    already_fired: bool | None = None,
    judge_history_messages: int = 0,
) -> dict:
    max_entries = ws_history_turns * 2
    # (session_id, step_order) 복합 인덱스를 역순으로 타서 LIMIT 적용 후 뒤집음.
    # ORDER BY created_at은 인덱스가 없어 풀스캔+정렬이 발생하므로 step_order 사용.
    rows: list[EmotionStep] = list(
        db.exec(
            select(EmotionStep)
            .where(EmotionStep.session_id == session_id)
            .order_by(EmotionStep.step_order.desc())
            .limit(max_entries)
        )
    )
    rows.reverse()

    last_order = rows[-1].step_order if rows else 0

    want_activity = is_activity_turn(
        user_text=user_text,
        db=db,
        session_id=session_id,
        steps=rows,
        already_fired=already_fired,
    )

    user_order = last_order + 1
    assistant_order = user_order + 1
    conversation = transcript_rows_to_conversation(rows) + [("user", user_text)]

    # 판단기는 노아보다 긴 이력(대화 전체)을 본다. 노아용 이력보다 길 때만 추가 조회한다.
    judge_conversation = conversation
    if judge_history_messages > max_entries:
        judge_rows: list[EmotionStep] = list(
            db.exec(
                select(EmotionStep)
                .where(EmotionStep.session_id == session_id)
                .order_by(EmotionStep.step_order.desc())
                .limit(judge_history_messages)
            )
        )
        judge_rows.reverse()
        judge_conversation = transcript_rows_to_conversation(judge_rows) + [("user", user_text)]
    return {
        "transcript_rows": rows,
        "want_activity": want_activity,
        "user_order": user_order,
        "assistant_order": assistant_order,
        "conversation": conversation,
        "judge_conversation": judge_conversation,
    }


def commit_full_turn(
    db: Session,
    session_id: UUID,
    user_text: str,
    assistant_text: str,
    user_order: int,
    assistant_order: int,
    *,
    add_activity_marker: bool,
) -> None:
    user_step = EmotionStep(
        session_id=session_id,
        step_order=user_order,
        step_type="user",
        user_input=user_text,
        gpt_response="",
        created_at=utcnow(),
        insight_tag=None,
    )
    assistant_step = EmotionStep(
        session_id=session_id,
        step_order=assistant_order,
        step_type="assistant",
        user_input="",
        gpt_response=assistant_text,
        created_at=utcnow(),
        insight_tag=None,
    )
    db.add(user_step)
    db.add(assistant_step)

    if add_activity_marker:
        marker = EmotionStep(
            session_id=session_id,
            step_order=assistant_order + 1,
            step_type=ACTIVITY_STEP_TYPE,
            user_input="",
            gpt_response="",
            created_at=utcnow(),
            insight_tag=None,
        )
        db.add(marker)

    db.commit()


def commit_opening_message(db: Session, session_id: UUID, assistant_text: str) -> None:
    """세션 오픈 직후, 사용자 입력 없이 서버가 먼저 보내는 인사 메시지를 assistant 전용
    스텝(step_order=1)으로 저장한다. 세션이 막 생성된 직후에만 호출되므로 항상 1번이 된다."""
    step = EmotionStep(
        session_id=session_id,
        step_order=1,
        step_type="assistant",
        user_input="",
        gpt_response=assistant_text,
        created_at=utcnow(),
        insight_tag=None,
    )
    db.add(step)
    db.commit()


def close_session_record(db: Session, session_id: UUID, payload: EmotionCloseRequest) -> None:
    session = db.get(EmotionSession, session_id)
    if session:
        session.ended_at = utcnow()
        if payload.emotion_label:
            session.emotion_label = payload.emotion_label
        if payload.topic:
            session.topic = payload.topic
        if payload.trigger_summary:
            session.trigger_summary = payload.trigger_summary
        if payload.insight_summary:
            session.insight_summary = payload.insight_summary
        db.add(session)
        db.commit()


def append_step_marker(db: Session, session_id: UUID, step_type: str) -> None:
    last_order = db.exec(
        select(EmotionStep.step_order)
        .where(EmotionStep.session_id == session_id)
        .order_by(EmotionStep.step_order.desc())
        .limit(1)
    ).first()
    marker = EmotionStep(
        session_id=session_id,
        step_order=int(last_order or 0) + 1,
        step_type=step_type,
        user_input="",
        gpt_response="",
        created_at=utcnow(),
        insight_tag=None,
    )
    db.add(marker)
    db.commit()


def load_flow_state(db: Session, session_id: UUID) -> dict | None:
    """세션에 저장된 데모 1.2 흐름 상태(raw JSON). 없으면 None."""
    session = db.get(EmotionSession, session_id)
    raw = getattr(session, "flow_state", None) if session else None
    return raw if isinstance(raw, dict) else None


def save_flow_state(db: Session, session_id: UUID, state: dict) -> None:
    session = db.get(EmotionSession, session_id)
    if not session:
        return
    # JSON 컬럼은 같은 dict 객체 내부 변경을 감지하지 못하므로 새 dict로 교체한다.
    # risk는 흐름 규칙이 다루지 않는 값이라 mark_session_risk가 남긴 기록을 여기서 지우지 않는다.
    kept = {"risk": True} if session_has_risk(session) else {}
    session.flow_state = {**state, **kept}
    db.add(session)
    db.commit()


def mark_session_risk(db: Session, session_id: UUID) -> None:
    """판단기가 위험으로 본 세션임을 남긴다(분석 카드의 위험 표시용). 한 번 남기면 지우지 않는다.

    care_over도 되돌려, 위험 턴이 저장되지 않고 버려져도 안전하다고 했던 옛 답이 남지 않게 한다.
    """
    session = db.get(EmotionSession, session_id)
    if not session:
        return
    session.flow_state = {**(session.flow_state or {}), "risk": True, "care_over": 0}
    db.add(session)
    db.commit()
