from sqlmodel import SQLModel, Field
from uuid import UUID, uuid4
from datetime import datetime
from typing import Optional
from app.core.clock import utcnow


class User(SQLModel, table=True):
    user_id: UUID = Field(default_factory=uuid4, primary_key=True)  # 이름 변경됨
    name: str
    email: str = Field(index=True, unique=True)
    created_at: datetime = Field(default_factory=utcnow)
    deletion_requested_at: Optional[datetime] = None
    # 이 시각 전에 발급된 토큰은 무효(#223). 비어 있으면 막지 않는다.
    tokens_valid_after: Optional[datetime] = None
    __tablename__ = "user"


