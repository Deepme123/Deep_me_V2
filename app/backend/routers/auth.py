from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional, Annotated
from uuid import UUID
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlmodel import Session, select

from app.db.session import get_session
from app.backend.models.user import User
from app.backend.models.refresh_token import RefreshToken
from app.backend.services.auth_service import refresh_tokens
from app.backend.core.tokens import (
    ACCESS_MIN,
    clear_access_cookie,
    set_access_cookie,
    create_access_token,
    create_refresh_token,
    new_refresh_jti,
    sha256_hex,
    set_refresh_cookie,
    clear_refresh_cookie,
)
from app.core.auth import get_current_user_optional
from app.core.clock import utcnow

logger = logging.getLogger(__name__)

auth_router = APIRouter()

# ──────────────────────────────────────────────────────────────────────────────
# 환경변수 & 상수
# ──────────────────────────────────────────────────────────────────────────────
REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/callback")

# AT를 쿠키로도 내려줄지(웹 혼용 환경에서만 권장; 기본 False)
AUTH_SET_COOKIE_ON_POST = os.getenv("AUTH_SET_COOKIE_ON_POST", "false").lower() == "true"
# 쿠키 secure 플래그는 리프레시 토큰 쿠키와 동일한 SECURE_COOKIE(app.backend.core.tokens)를
# 공유한다 — 예전엔 COOKIE_SECURE(기본 false)/SECURE_COOKIE(기본 true)가 따로 있어
# 배포 시 하나만 설정하면 나머지 쿠키가 의도와 다르게 나갈 위험이 있었다.
# 액세스 토큰(JWT) 만료와 같은 값 하나에서 계산한다(tokens.ACCESS_MIN). 예전엔 이 파일이 같은 env를
# 기본값 720분으로 따로 읽어, env가 없으면 쿠키·expires_in(12시간)과 토큰 만료(2시간)가 어긋났다.
COOKIE_MAX_AGE = 60 * ACCESS_MIN

# 구글 엔드포인트
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

def _google_not_configured() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Google OAuth is not configured",
    )


def _get_google_client_id() -> str:
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    if not client_id:
        raise _google_not_configured()
    return client_id


def _get_google_oauth_config() -> tuple[str, str]:
    """웹 OAuth 리디렉트 흐름(코드 교환)용. 시크릿이 필요한 곳만 이걸 쓴다."""
    client_id = _get_google_client_id()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    if not client_secret:
        raise _google_not_configured()
    return client_id, client_secret

# ──────────────────────────────────────────────────────────────────────────────
# Pydantic 모델
# ──────────────────────────────────────────────────────────────────────────────
class GoogleIdTokenReq(BaseModel):
    id_token: str

class GoogleAccessTokenReq(BaseModel):
    access_token: str
    # 웹이 HttpOnly 쿠키 세션을 원할 때 true. 서버 스위치(AUTH_SET_COOKIE_ON_POST)가 켜져 있으면
    # 토큰을 쿠키로만 주고 응답 본문에는 싣지 않는다(페이지 JS가 토큰을 갖지 않게). 꺼져 있으면 무시.
    cookie_session: bool = False

class AuthTokenModel(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: dict

class RefreshResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: str

# ──────────────────────────────────────────────────────────────────────────────
# 내부 헬퍼
# ──────────────────────────────────────────────────────────────────────────────
def _set_access_cookie_if_enabled(response: Response, jwt_token: str) -> None:
    """서버 스위치(AUTH_SET_COOKIE_ON_POST)가 켜져 있으면 액세스 토큰을 쿠키로도 내린다."""
    if response is not None and AUTH_SET_COOKIE_ON_POST:
        set_access_cookie(response, jwt_token, max_age=COOKIE_MAX_AGE)


def uses_cookie_session(requested: bool) -> bool:
    """이번 로그인이 쿠키 세션(본문에 토큰 없음)인가. 서버 스위치와 요청이 모두 켜져야 한다."""
    return AUTH_SET_COOKIE_ON_POST and requested

def _build_auth_response(user: User, access_token: str) -> AuthTokenModel:
    return AuthTokenModel(
        access_token=access_token,
        expires_in=COOKIE_MAX_AGE,
        user={"user_id": str(user.user_id), "name": user.name, "email": user.email},
    )

def _get_or_create_user(db: Session, *, email: str, name: str | None) -> User:
    user = db.exec(select(User).where(User.email == email)).first()
    if not user:
        user = User(name=name or "User", email=email)
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _complete_login(
    db: Session,
    *,
    email: str,
    name: str | None,
    response: Response,
    user_agent: str | None,
    ip: str | None,
    cookie_session: bool = False,
) -> AuthTokenModel:
    """사용자 조회·생성과 토큰 발급(DB). 동기 세션이라 async 경로는 스레드풀에서 부른다(#126)."""
    user = _get_or_create_user(db, email=email, name=name)
    meta = issue_tokens_for_user(db, user, response, user_agent=user_agent, ip=ip)
    _set_access_cookie_if_enabled(response, meta["access_token"])
    body_token = "" if uses_cookie_session(cookie_session) else meta["access_token"]
    return _build_auth_response(user, body_token)


def _google_failure_level(status_code: int) -> int:
    # 5xx(Google 장애)와 429(호출 한도 초과)는 로그인 전체가 막히는 경우라 알림(ERROR)으로,
    # 나머지 4xx는 사용자 토큰 만료·위조 같은 정상 거절이라 WARNING으로 남긴다.
    return logging.ERROR if status_code >= 500 or status_code == 429 else logging.WARNING


async def _verify_id_token_and_extract(
    http: httpx.AsyncClient,
    id_token: str,
    *,
    google_client_id: str,
) -> tuple[str, str | None]:
    r = await http.get(GOOGLE_TOKENINFO_URL, params={"id_token": id_token}, timeout=10.0)
    if r.status_code != 200:
        logger.log(_google_failure_level(r.status_code), "Google tokeninfo request failed | status=%s", r.status_code)
        raise HTTPException(status_code=400, detail="유효하지 않은 id_token")
    data = r.json()
    if data.get("aud") != google_client_id:
        raise HTTPException(status_code=400, detail="aud 불일치")
    if data.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
        raise HTTPException(status_code=400, detail="iss 불일치")
    email = data.get("email")
    name = data.get("name") or data.get("given_name")
    if not email:
        raise HTTPException(status_code=400, detail="email 없음")
    logger.info("Google id_token login | email_verified=%s", _flag(data.get("email_verified")))
    return email, name

def _flag(value) -> str:
    """Google 응답의 불리언(true/"true"/없음)을 로그용 문자열로."""
    if value is None:
        return "-"
    return "true" if str(value).lower() == "true" else "false"


def access_token_audience_fields(data: dict) -> dict[str, str]:
    """access token tokeninfo 응답에서 기록할 값. 클라이언트 ID(aud·azp)는 비밀이 아니고, 이메일은 남기지 않는다."""
    return {
        "aud": str(data.get("aud") or "-"),
        "azp": str(data.get("azp") or "-"),
        "email_verified": _flag(data.get("email_verified")),
    }


# 로그인 응답이 이 조회를 함께 기다리므로 짧게 끊는다(httpx timeout은 단계별이라 전체 상한을 따로 건다).
AUDIENCE_LOOKUP_TIMEOUT_SEC = 2.0


async def _log_access_token_audience(http: httpx.AsyncClient, access_token: str) -> None:
    """로그인 토큰의 발급 클라이언트(aud·azp)를 남긴다. 실패하거나 늦어도 로그인은 계속한다."""
    try:
        r = await asyncio.wait_for(
            http.get(GOOGLE_TOKENINFO_URL, params={"access_token": access_token}),
            timeout=AUDIENCE_LOOKUP_TIMEOUT_SEC,
        )
        if r.status_code != 200:
            logger.warning("Google access token tokeninfo failed | status=%s", r.status_code)
            return
        fields = access_token_audience_fields(r.json())
        logger.info(
            "Google access token audience | aud=%s azp=%s email_verified=%s",
            fields["aud"],
            fields["azp"],
            fields["email_verified"],
        )
    except Exception as exc:  # noqa: BLE001 — 기록 실패가 로그인을 막으면 안 된다
        logger.warning("Google access token tokeninfo error | %s", type(exc).__name__)


async def _fetch_userinfo_with_access_token(http: httpx.AsyncClient, access_token: str) -> tuple[str, str | None]:
    r = await http.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=10.0)
    if r.status_code != 200:
        logger.log(_google_failure_level(r.status_code), "Google userinfo request failed | status=%s", r.status_code)
        raise HTTPException(status_code=400, detail="access_token으로 userinfo 조회 실패")
    u = r.json()
    email = u.get("email")
    name = u.get("name") or u.get("given_name")
    if not email:
        raise HTTPException(status_code=400, detail="email 정보가 없습니다 (scope: openid email profile 필요)")
    return email, name

def issue_tokens_for_user(
    db: Session,
    user: User,
    response: Response,
    user_agent: Optional[str] = None,
    ip: Optional[str] = None,
) -> dict:
    """
    로그인 성공 시 호출: AT 발급 + RT 생성/저장 + RT 쿠키 세팅
    """
    # 1) Access Token (TTL은 .env의 ACCESS_TOKEN_EXPIRE_MINUTES 적용)
    access_token = create_access_token(user.user_id)

    # 2) Refresh Token (회전 전제)
    jti = new_refresh_jti()
    refresh_token, exp = create_refresh_token(user.user_id, jti)

    # 3) DB 저장(원문은 저장하지 않고 해시만 저장)
    db.add(
        RefreshToken(
            jti=jti,
            user_id=user.user_id,
            token_hash=sha256_hex(refresh_token),
            expires_at=exp,
            ip=ip,
            user_agent=user_agent,
        )
    )
    db.commit()

    # 4) RT 쿠키 세팅 (HttpOnly/Secure/SameSite는 app/core/tokens에서 처리)
    set_refresh_cookie(response, refresh_token)

    return {
        "token_type": "bearer",
        "access_token": access_token,
        "expires_in": COOKIE_MAX_AGE,
        "user_id": str(user.user_id),
    }

# ──────────────────────────────────────────────────────────────────────────────
# 1) 리디렉트 기반 (웹)
# ──────────────────────────────────────────────────────────────────────────────
@auth_router.get("/auth/login/google", tags=["auth"])
def login_via_google():
    google_client_id, _google_client_secret = _get_google_oauth_config()
    params = {
        "client_id": google_client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
    }
    return RedirectResponse(url=f"{GOOGLE_AUTH_URL}?{urlencode(params)}")

@auth_router.get("/auth/callback", response_model=AuthTokenModel, tags=["auth"])
async def google_auth_callback(
    code: str,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_session)],
):
    # code → access_token 교환
    google_client_id, google_client_secret = _get_google_oauth_config()
    async with httpx.AsyncClient() as http:
        token_res = await http.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": google_client_id,
                "client_secret": google_client_secret,
                "redirect_uri": REDIRECT_URI,
                "grant_type": "authorization_code",
            },
            timeout=10.0,
        )
        if token_res.status_code != 200:
            raise HTTPException(status_code=400, detail="토큰 요청 실패")
        token_json = token_res.json()

        g_access_token = token_json.get("access_token")
        if not g_access_token:
            raise HTTPException(status_code=400, detail="access_token 누락됨")

        # userinfo 조회
        email, name = await _fetch_userinfo_with_access_token(http, g_access_token)

    return await run_in_threadpool(
        _complete_login,
        db,
        email=email,
        name=name,
        response=response,
        user_agent=request.headers.get("user-agent"),
        ip=request.client.host if request.client else None,
    )

# ──────────────────────────────────────────────────────────────────────────────
# 2) POST 기반 (모바일/SPA 권장: id_token)
# ──────────────────────────────────────────────────────────────────────────────
@auth_router.post("/auth/google", response_model=AuthTokenModel, tags=["auth"])
async def auth_with_google(
    body: GoogleIdTokenReq,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_session)],
):
    # ID 토큰 검증은 aud 비교에 클라이언트 ID만 쓴다. 시크릿까지 요구하면 시크릿이 없는 서버에서 막힌다(#142).
    google_client_id = _get_google_client_id()
    async with httpx.AsyncClient() as http:
        email, name = await _verify_id_token_and_extract(
            http,
            body.id_token,
            google_client_id=google_client_id,
        )
    return await run_in_threadpool(
        _complete_login,
        db,
        email=email,
        name=name,
        response=response,
        user_agent=request.headers.get("user-agent"),
        ip=request.client.host if request.client else None,
    )

# (선택) access_token 경로
@auth_router.post("/auth/google/access", response_model=AuthTokenModel, tags=["auth"])
async def auth_with_google_access(
    body: GoogleAccessTokenReq,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_session)],
):
    async with httpx.AsyncClient() as http:
        (email, name), _ = await asyncio.gather(
            _fetch_userinfo_with_access_token(http, body.access_token),
            _log_access_token_audience(http, body.access_token),
        )
    return await run_in_threadpool(
        _complete_login,
        db,
        email=email,
        name=name,
        response=response,
        user_agent=request.headers.get("user-agent"),
        ip=request.client.host if request.client else None,
        cookie_session=body.cookie_session,
    )

# ──────────────────────────────────────────────────────────────────────────────
# 로그아웃 (쿠키 사용 시)
# ──────────────────────────────────────────────────────────────────────────────
@auth_router.post("/auth/logout", tags=["auth"])
def logout(
    response: Response,
    db: Annotated[Session, Depends(get_session)],
    current_user_id: Annotated[str | None, Depends(get_current_user_optional)],
):
    """
    현재 사용자 모든 RT 무효화 + 쿠키 제거.

    POST인 이유: 상태를 바꾸는 요청이라, GET이면 다른 사이트의 링크·브라우저 미리 불러오기만으로 실행된다.
    토큰이 이미 만료됐어도 쿠키는 지운다(만료된 쿠키를 지울 방법이 로그아웃뿐이다).
    """
    if current_user_id:
        for row in db.exec(
            select(RefreshToken).where(
                RefreshToken.user_id == UUID(current_user_id),
                RefreshToken.revoked_at.is_(None),
            )
        ):
            row.revoked_at = utcnow()
        db.commit()

    clear_refresh_cookie(response)
    clear_access_cookie(response)
    return {"ok": True}

# ──────────────────────────────────────────────────────────────────────────────
# Refresh Token rotation (POST /auth/refresh)
# ──────────────────────────────────────────────────────────────────────────────
@auth_router.post("/auth/refresh", response_model=RefreshResponse, tags=["auth"])
def refresh_token_endpoint(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_session)],
):
    """
    Refresh access token via secure RT rotation.
    - Validates and hashes RTs server-side
    - Detects reuse and revokes sibling tokens
    - Rotates RT and issues short-lived access token
    """
    data = refresh_tokens(
        request=request,
        response=response,
        db=db,
        set_access_cookie=AUTH_SET_COOKIE_ON_POST,
        access_cookie_max_age=COOKIE_MAX_AGE,
    )
    return RefreshResponse(**data)
