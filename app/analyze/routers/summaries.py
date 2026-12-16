from __future__ import annotations

from typing import Optional, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.db.session import get_session as get_db
from app.analyze import schemas as sc
from app.analyze.services import summaries as summary_service
from app.analyze.services.card_content import has_meaningful_content
from app.core.auth import get_current_user


router = APIRouter(prefix="/api", tags=["summaries"])


def _serialize_cards(rows: list) -> list[sc.CardOut]:
    return [
        sc.CardOut.model_validate(row, from_attributes=True)
        for row in rows
        if has_meaningful_content(row.model_dump())
    ]


@router.get("/summaries", response_model=list[sc.CardOut])
def list_summaries(
    db: Annotated[Session, Depends(get_db)],
    current_user_id: Annotated[str, Depends(get_current_user)],
    limit: Annotated[Optional[int], Query(gt=0)] = None,
    offset: Annotated[Optional[int], Query(ge=0)] = None,
):
    rows = summary_service.list_summaries(
        db,
        user_id=UUID(current_user_id),
        limit=limit,
        offset=offset,
    )
    return _serialize_cards(rows)


@router.get("/sessions/{session_id}/summaries", response_model=list[sc.CardOut])
def list_session_summaries(
    session_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    current_user_id: Annotated[str, Depends(get_current_user)],
    limit: Annotated[Optional[int], Query(gt=0)] = None,
    offset: Annotated[Optional[int], Query(ge=0)] = None,
):
    rows = summary_service.list_summaries(
        db,
        user_id=UUID(current_user_id),
        session_id=session_id,
        limit=limit,
        offset=offset,
    )
    return _serialize_cards(rows)
