from uuid import UUID, uuid4
from datetime import datetime
from typing import List, Optional

from sqlmodel import SQLModel, Field, Relationship
from sqlalchemy import Column, ForeignKey, JSON
from app.core.clock import utcnow


class NeedCardResult(SQLModel, table=True):
    __tablename__ = "need_card_result"

    result_id: UUID = Field(default_factory=uuid4, primary_key=True)
    session_id: UUID = Field(
        sa_column=Column(
            ForeignKey("emotionsession.session_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    created_at: datetime = Field(default_factory=utcnow)

    scores: List["NeedCardScore"] = Relationship(back_populates="result")


class NeedCardScore(SQLModel, table=True):
    __tablename__ = "need_card_score"

    score_id: UUID = Field(default_factory=uuid4, primary_key=True)
    result_id: UUID = Field(
        sa_column=Column(
            ForeignKey("need_card_result.result_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    code: str = Field(nullable=False)
    score: int = Field(nullable=False)
    rank: int = Field(nullable=False)
    rationale: str = Field(default="", nullable=False)
    reflection_message: str = Field(default="", nullable=False)

    result: Optional[NeedCardResult] = Relationship(back_populates="scores")


class UserNeedSelection(SQLModel, table=True):
    __tablename__ = "user_need_selection"

    selection_id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: UUID = Field(
        sa_column=Column(
            ForeignKey("user.user_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    selected_codes: List[str] = Field(sa_column=Column(JSON, nullable=False))
    session_id: Optional[UUID] = Field(
        default=None,
        sa_column=Column(
            ForeignKey("emotionsession.session_id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
    created_at: datetime = Field(default_factory=utcnow)
