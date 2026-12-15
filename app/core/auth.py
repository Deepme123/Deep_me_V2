from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer

from app.core.jwt import decode_access_token
from app.core.origins import is_allowed_origin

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


def get_current_user(request: Request, token: str | None = Depends(oauth2_optional_scheme)):
    """Strict auth dependency; raises when no/invalid token.

    헤더가 없어도 쿠키를 볼 수 있게 선택형 스킴으로 받는다. 엄격형(auto_error)은 헤더가 없으면
    쿠키를 읽기 전에 401을 던져, 쿠키 인증이 REST에서 동작하지 않았다.
    """
    jwt_token = _extract_jwt(request, token)
    if not jwt_token:
        raise HTTPException(status_code=401, detail="인증 정보가 없습니다")

    payload = decode_access_token(jwt_token)
    if payload is None or "sub" not in payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="유효하지 않은 인증 정보입니다",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload["sub"]


def get_current_user_optional(
    request: Request, token: str | None = Depends(oauth2_optional_scheme)
):
    """Lenient auth dependency; returns sub when valid, else None."""
    jwt_token = _extract_jwt(request, token)
    if not jwt_token:
        return None

    payload = decode_access_token(jwt_token)
    if payload is None or "sub" not in payload:
        return None
    return payload["sub"]
