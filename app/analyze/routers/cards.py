from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, select

from app.analyze import models as m
from app.analyze import schemas as sc
from app.db.session import get_session as get_db
from app.analyze.services.card_store import card_has_meaningful_content
from app.core.auth import get_current_user
from typing import Annotated

router = APIRouter(prefix="/api", tags=["cards"])


def _get_session_or_404(
    db: Session,
    session_id: UUID,
    current_user_id: str | None = None,
) -> m.EmotionSession:
    session = db.get(m.EmotionSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="session not found")
    if current_user_id is not None and str(session.user_id) != current_user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="forbidden")
    return session


@router.get("/sessions/{session_id}/cards", response_model=list[sc.CardOut])
def list_cards(
    session_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    current_user_id: Annotated[str, Depends(get_current_user)],
):
    _get_session_or_404(db, session_id, current_user_id)
    stmt = (
        select(m.AnalysisCard)
        .where(m.AnalysisCard.session_id == session_id)
        .order_by(m.AnalysisCard.created_at.desc())
    )
    rows = db.exec(stmt).all()
    return [
        sc.CardOut.model_validate(row, from_attributes=True)
        for row in rows
        if card_has_meaningful_content(row)
    ]
