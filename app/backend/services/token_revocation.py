"""사용자의 로그인 토큰 폐기."""

from __future__ import annotations

from uuid import UUID

from sqlmodel import Session, select

from app.backend.models.refresh_token import RefreshToken
from app.backend.models.user import User
from app.core.clock import utcnow


def revoke_refresh_tokens(db: Session, user_id: UUID) -> int:
    """남은 리프레시 토큰을 모두 폐기하고 개수를 돌려준다. 커밋은 호출하는 쪽이 한다."""
    now = utcnow()
    rows = db.exec(
        select(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
    ).all()
    for row in rows:
        row.revoked_at = now
    return len(rows)


def revoke_all_tokens(db: Session, user: User) -> int:
    """지금까지 발급한 토큰을 모두 무효로 하고, 폐기한 리프레시 토큰 개수를 돌려준다. 다시 로그인하면 쓸 수 있다."""
    user.tokens_valid_after = utcnow()
    db.add(user)
    revoked = revoke_refresh_tokens(db, user.user_id)
    db.commit()
    return revoked
