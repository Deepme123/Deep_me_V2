from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, Request, Response, status
from sqlmodel import Session

from app.backend.core.tokens import (
    set_access_cookie as set_access_cookie_on,
    REFRESH_COOKIE_NAME,
    clear_refresh_cookie,
    create_access_token,
    create_refresh_token,
    new_refresh_jti,
    set_refresh_cookie,
    sha256_hex,
    verify_refresh_token,
)
from app.backend.models.refresh_token import RefreshToken
from app.backend.models.user import User
from app.backend.services.token_revocation import revoke_refresh_tokens
from app.core.auth import is_token_revoked
from app.core.clock import utcnow


def _extract_refresh_token(request: Request) -> str | None:
    """Read refresh token from HttpOnly cookie only (no JSON/body fallback)."""
    return request.cookies.get(REFRESH_COOKIE_NAME) or None


def refresh_tokens(
    *,
    request: Request,
    response: Response,
    db: Session,
    set_access_cookie: bool = False,
    access_cookie_max_age: int = 0,
) -> dict:
    """
    Verify incoming refresh token, rotate it, and issue a new short-lived access token.
    - Enforces token reuse detection (revoked/replaced)
    - Stores hashed refresh tokens only
    - Rotates RT and sets HttpOnly cookie
    """
    rt = _extract_refresh_token(request)
    if not rt:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token missing")

    try:
        payload = verify_refresh_token(rt)
    except Exception:
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

    sub = payload.get("sub")
    jti = payload.get("jti")
    if not sub or not jti:
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token payload")

    rt_row = db.get(RefreshToken, jti)
    if rt_row is None:
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token not recognized")

    user = db.get(User, UUID(sub))
    if user is None:
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # 토큰을 끊는 순간과 로그인이 겹쳐 폐기 목록에서 빠진 리프레시 토큰도 막는다(#223).
    # 재사용 탐지보다 먼저 본다. 뒤에 두면 끊긴 옛 토큰이 새로 로그인한 기기의 토큰까지 폐기시킨다.
    if is_token_revoked(user, payload.get("iat")):
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token revoked")

    # Reuse detection: anything already revoked or replaced is invalid and revokes all for this user.
    if rt_row.revoked_at is not None or rt_row.replaced_by is not None:
        revoke_refresh_tokens(db, rt_row.user_id)
        db.commit()
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token reused")

    # Constant-time-ish hash comparison (sha256 hex)
    if rt_row.token_hash != sha256_hex(rt):
        clear_refresh_cookie(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token tampered")

    # Rotate tokens
    new_access = create_access_token(user.user_id)
    new_jti = new_refresh_jti()
    new_rt, new_exp = create_refresh_token(user.user_id, new_jti)

    rt_row.revoked_at = utcnow()
    rt_row.replaced_by = new_jti

    db.add(
        RefreshToken(
            jti=new_jti,
            user_id=user.user_id,
            token_hash=sha256_hex(new_rt),
            expires_at=new_exp,
            ip=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    )
    db.commit()

    set_refresh_cookie(response, new_rt)

    if set_access_cookie:
        set_access_cookie_on(response, new_access, max_age=access_cookie_max_age)

    return {
        "access_token": new_access,
        "token_type": "bearer",
        "expires_in": access_cookie_max_age,
        "user_id": str(user.user_id),
    }
