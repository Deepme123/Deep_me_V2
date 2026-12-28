# app/schemas/emotion.py
from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class EmotionSessionRead(BaseModel):
    session_id: UUID
    user_id: UUID
    started_at: datetime
    ended_at: Optional[datetime]
    emotion_label: Optional[str]
    topic: Optional[str]
    trigger_summary: Optional[str]
    insight_summary: Optional[str]

    model_config = ConfigDict(from_attributes=True)


class EmotionOpenRequest(BaseModel):
    type: Literal["open"] = "open"
    access_token: Optional[str] = None


class EmotionMessageRequest(BaseModel):
    type: Literal["message"] = "message"
    text: str


class EmotionCloseRequest(BaseModel):
    # Legacy/session-finalize payload. Do not use for yes/no close intent.
    type: Literal["close"] = "close"
    emotion_label: Optional[str] = None
    topic: Optional[str] = None
    trigger_summary: Optional[str] = None
    insight_summary: Optional[str] = None


class ConfirmCloseRequest(BaseModel):
    # Explicit user confirmation for the server's close suggestion.
    type: Literal["confirm_close"] = "confirm_close"


class EmotionOpenResponse(BaseModel):
    type: Literal["open_ok"] = "open_ok"
    session_id: UUID
    turns: int


class EmotionMessageResponse(BaseModel):
    type: str
    delta: Optional[str] = None
    message: Optional[str] = None


class EmotionCloseResponse(BaseModel):
    # Final close acknowledgement after the session close has been persisted.
    type: Literal["close_ok"] = "close_ok"
