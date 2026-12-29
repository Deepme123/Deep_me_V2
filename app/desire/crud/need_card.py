import logging
from uuid import UUID
from typing import List, Optional

from sqlalchemy.orm import selectinload
from sqlmodel import Session, func, select

from app.core.models.emotion import EmotionSession
from app.desire.models.need_card import NeedCardResult, NeedCardScore, UserNeedSelection
from app.desire.schemas.need_card import NeedScore

logger = logging.getLogger(__name__)


def get_last_need_card_result_by_user(
    session: Session,
    user_id: UUID,
) -> Optional[NeedCardResult]:
    stmt = (
        select(NeedCardResult)
        .join(EmotionSession, NeedCardResult.session_id == EmotionSession.session_id)
        .where(EmotionSession.user_id == user_id)
        .order_by(NeedCardResult.created_at.desc())
        .limit(1)
    )
    return session.exec(stmt).first()


def get_need_card_result_by_session(
    session: Session,
    session_id: UUID,
    user_id: UUID,
) -> Optional[NeedCardResult]:
    """특정 세션의 분석 결과를 가져온다. 그 세션이 user_id 소유가 아니면 None."""
    stmt = (
        select(NeedCardResult)
        .join(EmotionSession, NeedCardResult.session_id == EmotionSession.session_id)
        .where(NeedCardResult.session_id == session_id, EmotionSession.user_id == user_id)
        .order_by(NeedCardResult.created_at.desc())
        .limit(1)
    )
    return session.exec(stmt).first()


def get_need_card_history_by_user(
    session: Session,
    user_id: UUID,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[NeedCardResult], int]:
    base = (
        select(NeedCardResult)
        .join(EmotionSession, NeedCardResult.session_id == EmotionSession.session_id)
        .where(EmotionSession.user_id == user_id)
    )
    total = session.exec(select(func.count()).select_from(base.subquery())).one()
    # 라우터가 행마다 row.scores를 읽으므로 한 번에 로딩해 N+1을 피한다.
    rows = session.exec(
        base.options(selectinload(NeedCardResult.scores))
        .order_by(NeedCardResult.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), total


def save_need_card_result(
    session: Session,
    session_id: UUID,
    scores: list[NeedScore],
) -> NeedCardResult:
    result = NeedCardResult(session_id=session_id)
    session.add(result)
    session.flush()

    for item in scores:
        session.add(
            NeedCardScore(
                result_id=result.result_id,
                code=str(item.code),
                score=item.score,
                rank=item.rank,
                rationale=item.rationale,
                reflection_message=item.reflection_message,
            )
        )

    session.commit()
    session.refresh(result)
    return result


def save_user_need_selection(
    session: Session,
    user_id: UUID,
    selected_codes: List[str],
    session_id: Optional[UUID] = None,
) -> UserNeedSelection:
    """session_id가 user_id의 세션이 아니거나 없으면 세션 연결만 비우고 선택은 저장한다."""
    if session_id is not None:
        owner_id = session.exec(
            select(EmotionSession.user_id).where(EmotionSession.session_id == session_id)
        ).first()
        if owner_id != user_id:
            logger.warning("need selection saved without session (missing or not owned)")
            session_id = None
    selection = UserNeedSelection(
        user_id=user_id, selected_codes=selected_codes, session_id=session_id
    )
    session.add(selection)
    session.commit()
    session.refresh(selection)
    return selection


def get_last_user_need_selection(
    session: Session,
    user_id: UUID,
) -> Optional[UserNeedSelection]:
    stmt = (
        select(UserNeedSelection)
        .where(UserNeedSelection.user_id == user_id)
        .order_by(UserNeedSelection.created_at.desc())
        .limit(1)
    )
    return session.exec(stmt).first()


def get_recent_user_need_selections(
    session: Session,
    user_id: UUID,
    limit: int = 10,
) -> List[UserNeedSelection]:
    stmt = (
        select(UserNeedSelection)
        .where(UserNeedSelection.user_id == user_id)
        .order_by(UserNeedSelection.created_at.desc())
        .limit(limit)
    )
    return list(session.exec(stmt).all())
