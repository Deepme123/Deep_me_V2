from __future__ import annotations

import logging
from typing import Optional, Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from app.backend.services.llm_service import generate_noa_response, stream_noa_response
from app.backend.services.stream_bridge import iter_chunks_async
from app.backend.core.rate_limit import limiter

router = APIRouter(prefix="/health", tags=["health"])
logger = logging.getLogger(__name__)

DEFAULT_PONG_PROMPT = "\ub108\ub294 \uac04\ub2e8\ud788 \ud55c \ub2e8\uc5b4\ub85c\ub9cc \ub300\ub2f5\ud574: pong"
HEALTHCHECK_QUERY_DESCRIPTION = (
    "\ud14c\uc2a4\ud2b8\uc6a9 \ud504\ub86c\ud504\ud2b8(\uc5c6\uc73c\uba74 \uae30\ubcf8 pong \uac80\uc0ac)"
)


@router.get("/llm")
@limiter.limit("5/minute")
def health_llm(
    request: Request,
    q: Annotated[Optional[str], Query(max_length=500, description=HEALTHCHECK_QUERY_DESCRIPTION)] = None,
):
    text = generate_noa_response(
        styled=False,
        system_prompt="(healthcheck)",
        task_prompt=None,
        conversation=[("user", q or DEFAULT_PONG_PROMPT)],
    )
    text = (text or "").strip()

    if not text:
        raise HTTPException(status_code=503, detail="llm_empty_response")

    if q is None and "pong" not in text.lower():
        return {"ok": False, "detail": "unexpected_content", "text": text}

    return {"ok": True, "text": text}


@router.get("/llm/stream")
@limiter.limit("5/minute")
async def health_llm_stream(
    request: Request,
    q: Annotated[Optional[str], Query(max_length=500, description=HEALTHCHECK_QUERY_DESCRIPTION)] = None,
):
    tokens: list[str] = []
    try:
        async for piece in iter_chunks_async(
            stream_noa_response(
                styled=False,
                system_prompt="(healthcheck-stream)",
                task_prompt=None,
                conversation=[("user", q or DEFAULT_PONG_PROMPT)],
            )
        ):
            if piece:
                tokens.append(piece)
    except RuntimeError as e:
        msg = str(e)
        if msg == "blocked_by_content_filter":
            raise HTTPException(status_code=503, detail="blocked_by_content_filter")
        if msg == "empty_completion_from_llm":
            raise HTTPException(status_code=503, detail="llm_empty_response")
        raise
    except Exception:
        # 인증 없이 열린 엔드포인트라 예외 내용은 응답에 싣지 않고 서버 로그에만 남긴다.
        logger.exception("health llm stream failed")
        raise HTTPException(status_code=503, detail="llm_stream_error")

    text = ("".join(tokens)).strip()
    if not text:
        raise HTTPException(status_code=503, detail="llm_stream_empty")

    if q is None and "pong" not in text.lower():
        return {
            "ok": False,
            "detail": "unexpected_content",
            "tokens": len(tokens),
            "text": text,
        }

    return {"ok": True, "tokens": len(tokens), "text": text}
