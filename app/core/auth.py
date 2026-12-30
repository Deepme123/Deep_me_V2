from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlmodel import Session

from app.backend.models.user import User
from app.core.jwt import decode_access_token
from app.core.origins import is_allowed_origin
from app.db.session import get_session

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")
oauth2_optional_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/token", auto_error=False
)


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _extract_jwt(request: Request, token: str | None) -> str | None:
    if token:
        return token
    cookie_token = request.cookies.get("access_token")
    # 쿠키는 브라우저가 자동으로 붙이므로, 다른 사이트가 만든 상태 변경 요청(CSRF)을 출처로 거른다.
    # 헤더 토큰은 페이지 JS가 직접 붙여야 하므로 이 검사가 필요 없다.
    if cookie_token and request.method not in _SAFE_METHODS and not is_allowed_origin(request.headers.get("origin")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="허용되지 않은 출처입니다")
    return cookie_token


def is_active_user(user: User | None) -> bool:
    """토큰 주인이 아직 서비스를 쓸 수 있는가. 삭제됐거나 탈퇴를 예약한 계정은 아니다.

    액세스 토큰은 수명이 길어(운영 400일) 탈퇴 예약 뒤에도 다른 기기·브라우저에 남은 토큰이 유효하다.
    """
    return user is not None and user.deletion_requested_at is None


def is_token_revoked(user: User | None, issued_at: int | None) -> bool:
    """이 토큰(발급 시각 `iat`)이 사용자의 토큰을 끊기 전에 발급된 것인가(#223)."""
    if user is None or user.tokens_valid_after is None:
        return False
    if issued_at is None:
        return True
    return datetime.fromtimestamp(issued_at, timezone.utc).replace(tzinfo=None) < user.tokens_valid_after


def _find_user(db: Session, user_id: str) -> User | None:
    try:
        return db.get(User, UUID(user_id))
    except ValueError:
        return None


def require_active_user(db: Session, user_id: str | UUID) -> None:
    try:
        uid = UUID(str(user_id))
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="유효하지 않은 인증 정보입니다")
    if not is_active_user(db.get(User, uid)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="탈퇴했거나 없는 계정입니다",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_token_user(
    request: Request,
    token: str | None = Depends(oauth2_optional_scheme),
    db: Session = Depends(get_session),
):
    """토큰만 확인하는 인증(끊긴 토큰은 거르지만 계정 상태는 보지 않음). 탈퇴 요청(`DELETE /me`)처럼 탈퇴 예약·삭제된 계정도
    받아야 하는 경로만 쓴다. 나머지는 [get_current_user].

    헤더가 없어도 쿠키를 볼 수 있게 선택형 스킴으로 받는다. 엄격형(auto_error)은 헤더가 없으면
    쿠키를 읽기 전에 401을 던져, 쿠키 인증이 REST에서 동작하지 않았다.
    """
    jwt_token = _extract_jwt(request, token)
    if not jwt_token:
        raise HTTPException(status_code=401, detail="인증 정보가 없습니다")

    payload = decode_access_token(jwt_token)
    if payload is None or "sub" not in payload or is_token_revoked(_find_user(db, payload["sub"]), payload.get("iat")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="유효하지 않은 인증 정보입니다",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload["sub"]


def get_current_user(
    db: Session = Depends(get_session),
    user_id: str = Depends(get_token_user),
):
    """Strict auth dependency; 토큰이 없거나 틀리거나, 계정이 삭제·탈퇴 예약됐으면 401."""
    require_active_user(db, user_id)
    return user_id


def get_current_user_optional(
    request: Request,
    token: str | None = Depends(oauth2_optional_scheme),
    db: Session = Depends(get_session),
):
    """Lenient auth dependency; returns sub when valid, else None."""
    jwt_token = _extract_jwt(request, token)
    if not jwt_token:
        return None

    payload = decode_access_token(jwt_token)
    if payload is None or "sub" not in payload or is_token_revoked(_find_user(db, payload["sub"]), payload.get("iat")):
        return None
    return payload["sub"]
