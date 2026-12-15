"""브라우저 출처(Origin) 허용 목록. CORS와 쿠키 인증의 출처 검사가 같은 목록을 쓴다."""

from __future__ import annotations

import os

# bentleypark.github.io: 감정대화 웹테스트 페이지(deepme-chat-test, GitHub Pages)
_DEFAULT_ORIGINS = (
    "https://deep-me-v1.onrender.com,http://localhost:3000,http://localhost:5173,"
    "https://bentleypark.github.io"
)


def allowed_origins() -> list[str]:
    return [o.strip() for o in os.getenv("CORS_ALLOW_ORIGINS", _DEFAULT_ORIGINS).split(",") if o.strip()]


def is_allowed_origin(origin: str | None) -> bool:
    return bool(origin) and origin in allowed_origins()
