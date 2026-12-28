from sqlmodel import SQLModel, Field
from uuid import UUID, uuid4
from datetime import datetime
from typing import Optional
from app.core.clock import utcnow

class Task(SQLModel, table=True):
    # 과제 추천 기능은 지웠고 새로 저장하지 않는다. 기존 행과 탈퇴 시 삭제 때문에 테이블만 남아 있다.
    task_id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: UUID = Field(foreign_key="user.user_id")
    title: str
    description: Optional[str] = None
    is_completed: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: Optional[datetime] = None
