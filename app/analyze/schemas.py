from __future__ import annotations

from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, Field


# ===== Card =====

class EmotionEntry(BaseModel):
    primary: str
    sub: List[str]
    quote: Optional[str] = None
    reasoning: Optional[List[str]] = None


class SituationStep(BaseModel):
    title: str
    description: str
    interpretations: Optional[List[str]] = None


class PhysicalReactionItem(BaseModel):
    title: str
    description: str
    primary: Optional[str] = None


class BehaviorPattern(BaseModel):
    title: str
    items: List[str]
    primary: Optional[str] = None


class ThoughtEntry(BaseModel):
    primary: str
    quote: Optional[str] = None
    thoughts: List[str] = Field(default_factory=list)


class CardCreate(BaseModel):
    summary: Optional[str] = None
    core_emotions: Optional[List[EmotionEntry]] = None
    situation: Optional[str] = None
    situation_steps: Optional[List[SituationStep]] = None
    physical_reactions: Optional[List[PhysicalReactionItem]] = None
    behavior_patterns: Optional[List[BehaviorPattern]] = None
    coping_actions: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    insight: Optional[str] = None
    thoughts: Optional[List[ThoughtEntry]] = None


class CardOut(BaseModel):
    card_id: UUID
    session_id: UUID
    created_at: datetime

    summary: Optional[str] = None
    core_emotions: Optional[List[EmotionEntry]] = None
    situation: Optional[str] = None
    situation_steps: Optional[List[SituationStep]] = None
    physical_reactions: Optional[List[PhysicalReactionItem]] = None
    behavior_patterns: Optional[List[BehaviorPattern]] = None
    coping_actions: Optional[List[str]] = None
    risk_flag: bool
    risk_level: Optional[str] = None
    tags: Optional[List[str]] = None
    insight: Optional[str] = None
    thoughts: Optional[List[ThoughtEntry]] = None
    exportable: bool = True


# ===== 만족도 평가 =====

class SatisfactionRatingCreate(BaseModel):
    rating: int = Field(..., ge=1, le=5, description="만족도 별점 (1~5)")


class SatisfactionRatingOut(BaseModel):
    session_id: UUID
    rating: int
    created_at: datetime
    updated_at: datetime


# ===== 대화 턴(카드 생성 입력) =====

class ConversationTurn(BaseModel):
    role: str = Field(
        ...,
        description="대화 역할: user / assistant / system 등",
    )
    speaker: str = Field(
        ...,
        description="표시용 화자: 예) USER / NOA",
    )
    text: str = Field(..., description="대화 내용")
    timestamp: Optional[datetime] = Field(
        default=None,
        description="선택: 타임스탬프",
    )
