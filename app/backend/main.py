# app/main.py
import os
import logging
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded

from app.backend.core.logging_config import setup_logging
from app.db.session import get_engine, ANALYZE_REQUIRED_TABLES
from app.db.health import check_db_tables, health_db_response
from app.backend.core.rate_limit import limiter as rate_limiter, RATELIMIT_ENABLED
from app.backend.core.runtime_env import api_docs_enabled
from app.backend.core.deletion_scheduler import start_scheduler, shutdown_scheduler
from app.core.llm.providers import llm_models_summary

# 모델 모듈 임포트(테이블 등록 보장용)
from app.core.models import emotion as _m_emotion  # noqa: F401
from app.backend.models import task as _m_task  # noqa: F401
from app.backend.models import refresh_token as _m_refresh  # noqa: F401
from app.backend.models import prompt_revision as _m_prompt_revision  # noqa: F401

# 라우터
from app.backend.routers import emotion, auth, user, task, deletion_feedback, prompts
from app.backend.routers.emotion_ws import ws_router as emotion_ws_router
from app.backend.routers import health_llm
from app.backend.routers import deploy_webhook
from app.backend.routers import discord_interactions

setup_logging()
logger = logging.getLogger(__name__)

_API_DOCS = api_docs_enabled()
app = FastAPI(
    title="DEEPME Backend",
    version=os.getenv("APP_VERSION", "0.1.0"),
    docs_url="/docs" if _API_DOCS else None,
    redoc_url="/redoc" if _API_DOCS else None,
    openapi_url="/openapi.json" if _API_DOCS else None,
)

# Rate Limiting
app.state.limiter = rate_limiter
if RATELIMIT_ENABLED:
    app.add_exception_handler(RateLimitExceeded, lambda request, exc: JSONResponse({"detail": "rate_limit_exceeded"}, status_code=429))

# CORS
# bentleypark.github.io: 감정대화 웹테스트 페이지(deepme-chat-test, GitHub Pages)
_default_origins = (
    "https://deep-me-v1.onrender.com,http://localhost:3000,http://localhost:5173,"
    "https://bentleypark.github.io"
)
origins = [
    o.strip()
    for o in os.getenv("CORS_ALLOW_ORIGINS", _default_origins).split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 라우터 등록
app.include_router(health_llm.router)
app.include_router(emotion.router)
app.include_router(emotion_ws_router)
app.include_router(auth.auth_router)
app.include_router(user.user_router)
app.include_router(task.router)
app.include_router(deletion_feedback.router)
app.include_router(prompts.router)  # 테스트 런타임 전용 (그 외 404)
app.include_router(deploy_webhook.router)
app.include_router(discord_interactions.router)  # DISCORD_APP_PUBLIC_KEY 없으면 404


@app.middleware("http")
async def add_response_headers(request: Request, call_next) -> Response:
    resp = await call_next(request)
    ct = resp.headers.get("content-type", "")
    if ct.startswith("application/json") and "charset" not in ct.lower():
        resp.headers["content-type"] = "application/json; charset=utf-8"
    # 운영·테스트 모두 HTTPS 앞단(Render·Caddy) 뒤에 있다. 브라우저는 HTTP 응답의 HSTS를 무시한다.
    resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    return resp


@app.on_event("startup")
def validate_required_tables() -> None:
    check_db_tables(get_engine(), ANALYZE_REQUIRED_TABLES, "core+analyze")


@app.on_event("startup")
def _log_llm_models() -> None:
    logger.info(llm_models_summary())


@app.on_event("startup")
def _start_account_deletion_scheduler() -> None:
    start_scheduler()


@app.on_event("shutdown")
def _stop_account_deletion_scheduler() -> None:
    shutdown_scheduler()



@app.get("/health")
def health_app():
    return {"ok": True}


@app.get("/health/db")
def health_db():
    return health_db_response(get_engine(), ANALYZE_REQUIRED_TABLES, "core+analyze")
