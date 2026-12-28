"""분석 카드 생성·저장. 세션이 끝나면 감정대화 WebSocket 후처리(ws_post_actions)가 부른다.

예전에는 카드 생성 REST 경로(cards/auto 등)와 함께 라우터에 있었는데, 그 경로를 지우면서 옮겼다(#176).
실패는 HTTPException(400 빈 대화, 502 빈 카드, 409 중복)으로 올린다.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.analyze import models as m
from app.analyze import schemas as sc
from app.analyze.services import risk as risk_service
from app.analyze.services.card_content import has_meaningful_content
from app.analyze.services.llm_card import analyze_dialogue_to_card
from app.core.models.emotion import EmotionStep, session_has_risk


def card_has_meaningful_content(card: m.AnalysisCard) -> bool:
    return has_meaningful_content(card.model_dump())


def store_card(
    db: Session, session_id: UUID, payload: sc.CardCreate, turns: list[sc.ConversationTurn]
) -> sc.CardOut:
    # 세션 조회를 카드 add보다 먼저 한다. add 뒤에 조회하면 autoflush가 카드 INSERT를 try 밖에서 실행해,
    # 같은 세션의 두 번째 카드가 409가 아니라 SQL·파라미터(카드 본문)가 담긴 IntegrityError로 올라갔다(#176).
    session = db.get(m.EmotionSession, session_id)
    risk_flag, risk_level = risk_service.assess(
        (t.text for t in turns if t.role == "user"),
        judge_flagged=session_has_risk(session),
    )

    card = m.AnalysisCard(
        session_id=session_id,
        summary=payload.summary,
        core_emotions=[e.model_dump() for e in payload.core_emotions] if payload.core_emotions else None,
        situation=payload.situation,
        situation_steps=[s.model_dump() for s in payload.situation_steps] if payload.situation_steps else None,
        physical_reactions=[r.model_dump() for r in payload.physical_reactions] if payload.physical_reactions else None,
        behavior_patterns=[b.model_dump() for b in payload.behavior_patterns] if payload.behavior_patterns else None,
        coping_actions=payload.coping_actions,
        tags=payload.tags,
        insight=payload.insight,
        thoughts=[t.model_dump() for t in payload.thoughts] if payload.thoughts else None,
        exportable=True,
        risk_flag=risk_flag,
        risk_level=risk_level,
    )
    db.add(card)
    if session:
        if payload.core_emotions:
            session.emotion_label = payload.core_emotions[0].primary
        topic_source = payload.summary or payload.situation
        session.topic = topic_source[:100] if topic_source else None
        session.trigger_summary = payload.situation
        session.insight_summary = payload.insight
        db.add(session)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="card already exists for this session")
    db.refresh(card)
    return sc.CardOut.model_validate(card, from_attributes=True)


def analyze_and_store_card(
    db: Session,
    session_id: UUID,
    turns: list[sc.ConversationTurn],
    title_hint: str | None = None,
) -> sc.CardOut:
    if not turns:
        raise HTTPException(status_code=400, detail="conversation history is empty")

    payload = analyze_dialogue_to_card(turns=turns, title_hint=title_hint)
    if not has_meaningful_content(payload.model_dump()):
        raise HTTPException(status_code=502, detail="card generation failed")
    return store_card(db=db, session_id=session_id, payload=payload, turns=turns)


def transcript_rows_to_conversation_turns(
    transcript_rows: list[EmotionStep],
) -> list[sc.ConversationTurn]:
    turns: list[sc.ConversationTurn] = []
    for row in transcript_rows:
        if row.step_type not in {"user", "assistant"}:
            continue
        if row.user_input:
            turns.append(
                sc.ConversationTurn(
                    role="user",
                    speaker="USER",
                    text=row.user_input,
                    timestamp=row.created_at,
                )
            )
        if row.gpt_response:
            turns.append(
                sc.ConversationTurn(
                    role="assistant",
                    speaker="NOA",
                    text=row.gpt_response,
                    timestamp=row.created_at,
                )
            )
    return turns


def load_session_conversation_turns(
    db: Session,
    session_id: UUID,
) -> list[sc.ConversationTurn]:
    transcript_rows = db.exec(
        select(EmotionStep)
        .where(EmotionStep.session_id == session_id)
        .order_by(EmotionStep.step_order)
    ).all()
    return transcript_rows_to_conversation_turns(transcript_rows)
