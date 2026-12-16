# app/routers/emotion.py
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

# 아래 상세 조회 라우트 이름이 get_session이라, DB 세션 의존성은 다른 이름으로 가져온다(같은 이름이면 그 뒤 라우트가 라우트 함수를 의존성으로 씀).
from app.db.session import get_session as get_db_session
from app.core.auth import get_current_user_optional
from app.core.models.emotion import EmotionSession, EmotionStep
from app.backend.schemas.emotion import (
    ActiveSessionResponse,
    EmotionSessionRead,
)
from app.backend.services.web_test_user import resolve_emotion_user_id
from typing import Annotated

router = APIRouter(prefix="/emotion", tags=["Emotion"])


def _emotion_user_id(
    db: Session = Depends(get_db_session),
    current_user: str | None = Depends(get_current_user_optional),
) -> UUID:
    return resolve_emotion_user_id(db, current_user)


@router.get("/sessions/active", response_model=ActiveSessionResponse)
def get_active_session(
    db: Annotated[Session, Depends(get_db_session)],
    emotion_user_id: Annotated[UUID, Depends(_emotion_user_id)],
):
    """진행 중인 세션(ended_at IS NULL) 중 가장 최근 것과 대화 내역을 반환합니다."""
    sess = db.exec(
        select(EmotionSession)
        .where(EmotionSession.user_id == emotion_user_id)
        .where(EmotionSession.ended_at == None)  # noqa: E711
        .order_by(EmotionSession.started_at.desc())
        .limit(1)
    ).first()
    if not sess:
        raise HTTPException(status_code=404, detail="active session not found")

    steps = db.exec(
        select(EmotionStep)
        .where(EmotionStep.session_id == sess.session_id)
        .order_by(EmotionStep.step_order)
    ).all()

    return ActiveSessionResponse(session=sess, steps=steps)


@router.get("/sessions", response_model=list[EmotionSessionRead])
def list_sessions(
    db: Annotated[Session, Depends(get_db_session)],
    emotion_user_id: Annotated[UUID, Depends(_emotion_user_id)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    from app.analyze.models import AnalysisCard
    from app.analyze.services.card_content import has_meaningful_content

    # 사용자 발화가 하나도 없는 빈 세션은 기록 리스트에 노출하지 않는다.
    has_user_step = (
        select(EmotionStep.step_id)
        .where(EmotionStep.session_id == EmotionSession.session_id)
        .where(EmotionStep.user_input != None)  # noqa: E711
        .where(EmotionStep.user_input != "")
        .exists()
    )
    # 아직 진행 중(ended_at 없음)인데 분석카드도 없는 세션은 클릭해도 조회되는
    # 내용이 없으므로 제외한다. 이미 종료된 세션은 카드 생성이 실패했거나
    # 아직 재시도되지 않았을 수 있으므로 카드 유무와 무관하게 노출한다.
    has_card = (
        select(AnalysisCard.card_id)
        .where(AnalysisCard.session_id == EmotionSession.session_id)
        .exists()
    )
    stmt = (
        select(EmotionSession)
        .where(EmotionSession.user_id == emotion_user_id)
        .where(has_user_step)
        .where(has_card | (EmotionSession.ended_at != None))  # noqa: E711
        .order_by(EmotionSession.started_at.desc())
    )
    sessions = db.exec(stmt).all()

    # 카드가 존재하지만 내용이 완전히 비어있는 세션(수동 생성 API의 과거 버그로
    # 생성된 레거시 데이터 등)도 클릭 시 빈 화면이 되므로 함께 제외한다.
    # 이 판정은 SQL로 표현할 수 없어 파이썬에서 하므로, limit/offset도 SQL이
    # 아니라 걸러낸 결과에 적용한다 — SQL에서 먼저 자르면 뒤에 세션이 더 있어도
    # 페이지가 limit보다 적게 나가고, 앱은 그걸 마지막 페이지로 판단한다.
    session_ids = [s.session_id for s in sessions]
    if session_ids:
        cards = db.exec(
            select(AnalysisCard).where(AnalysisCard.session_id.in_(session_ids))
        ).all()
        empty_card_session_ids = {
            card.session_id
            for card in cards
            if not has_meaningful_content(card.model_dump())
        }
        sessions = [s for s in sessions if s.session_id not in empty_card_session_ids]
    return sessions[offset : offset + limit]


@router.get("/sessions/{session_id}", response_model=EmotionSessionRead)
def get_session(
    session_id: UUID,
    db: Annotated[Session, Depends(get_db_session)],
    emotion_user_id: Annotated[UUID, Depends(_emotion_user_id)],
):
    sess = db.get(EmotionSession, session_id)
    if not sess or sess.user_id != emotion_user_id:
        raise HTTPException(status_code=404, detail="session not found")
    return sess
