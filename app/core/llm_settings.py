from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = APP_DIR.parent

load_dotenv(ROOT_DIR / ".env")
load_dotenv(APP_DIR / ".env")

logger = logging.getLogger(__name__)


# 모든 LLM 호출의 기본 모델. 서버는 LLM_MODEL로 정하고, 이 값은 그게 없을 때(로컬·테스트)만 쓴다.
# 모델을 바꿀 때는 여기 한 곳만 고친다.
DEFAULT_LLM_MODEL = "gpt-6-luna"
# OpenAI 응답 실패 시 Chat Completions로 시도할 예비 모델(LLM_BACKUP_MODELS가 없을 때).
# 메인과 같은 모델을 Chat으로 한 번 더, 그다음 다른 모델. gpt-4o 계열은 2027-01-14 종료(#159).
DEFAULT_LLM_BACKUP_MODELS = (DEFAULT_LLM_MODEL, "gpt-5.4-mini-2026-03-17")


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    model: str
    temperature: float
    max_tokens: int
    timeout_sec: float
    openai_api_key: str
    anthropic_api_key: str


def _read_env(name: str) -> str | None:
    value = os.getenv(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _read_first(names: Sequence[str], default: str) -> str:
    for name in names:
        value = _read_env(name)
        if value is not None:
            return value
    return default


def default_reasoning_effort() -> str | None:
    return (_read_env("LLM_REASONING_EFFORT") or "").lower() or None


def _read_float(names: Sequence[str], default: float) -> float:
    value = _read_first(names, "")
    if value == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _read_int(names: Sequence[str], default: int) -> int:
    value = _read_first(names, "")
    if value == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _normalize_provider(value: str) -> str:
    provider = (value or "openai").strip().lower()
    return provider or "openai"


def get_llm_settings(
    *,
    model_default: str,
    model_legacy_names: Sequence[str] = (),
    temperature_default: float = 0.7,
    max_tokens_default: int = 800,
    max_tokens_override_names: Sequence[str] = (),
    timeout_default: float = 60.0,
) -> LLMSettings:
    model_names = ("LLM_MODEL", *model_legacy_names)
    # 패키지 전용 override(예: CARD_MAX_TOKENS)가 있으면 공통 LLM_MAX_TOKENS보다
    # 먼저 적용된다 — 그래야 분석카드처럼 출력이 큰 호출만 별도로 늘릴 수 있다.
    max_tokens_names = (*max_tokens_override_names, "LLM_MAX_TOKENS")
    return LLMSettings(
        provider=_normalize_provider(_read_first(("LLM_PROVIDER",), "openai")),
        model=_read_first(model_names, model_default),
        temperature=_read_float(("LLM_TEMPERATURE",), temperature_default),
        max_tokens=_read_int(max_tokens_names, max_tokens_default),
        timeout_sec=_read_float(("LLM_TIMEOUT_SEC",), timeout_default),
        openai_api_key=_read_first(("OPENAI_API_KEY",), ""),
        anthropic_api_key=_read_first(("ANTHROPIC_API_KEY",), ""),
    )


_PROVIDER_KEYS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


@dataclass(frozen=True)
class FallbackTarget:
    provider: str
    model: str


def get_fallback_target(*, model_names: Sequence[str] = ()) -> FallbackTarget | None:
    """기본 회사가 막혔을 때 넘길 곳. LLM_FALLBACK_PROVIDER가 없으면 폴백을 쓰지 않는다.

    model_names는 LLM_FALLBACK_MODEL보다 먼저 볼 환경변수다.
    설정이 잘못되면 폴백만 끄고 오류를 남긴다. 예비 설정의 오타로 정상 경로까지 멈추지 않게 한다.
    """
    name = _read_env("LLM_FALLBACK_PROVIDER")
    if name is None:
        return None
    provider = name.lower()
    model = _read_first((*model_names, "LLM_FALLBACK_MODEL"), "")
    if provider not in _PROVIDER_KEYS:
        logger.error("LLM fallback disabled: unsupported LLM_FALLBACK_PROVIDER")
    elif provider == _normalize_provider(_read_first(("LLM_PROVIDER",), "openai")):
        logger.error("LLM fallback disabled: LLM_FALLBACK_PROVIDER equals LLM_PROVIDER")
    elif not model:
        logger.error("LLM fallback disabled: LLM_FALLBACK_MODEL is missing")
    elif _read_env(_PROVIDER_KEYS[provider]) is None:
        logger.error("LLM fallback disabled: API key of the fallback provider is missing")
    else:
        return FallbackTarget(provider=provider, model=model)
    return None


def build_openai_client_kwargs(
    *,
    api_key: str | None = None,
    timeout: float | None = None,
) -> dict[str, object]:
    client_kwargs: dict[str, object] = {}

    resolved_api_key = api_key if api_key is not None else _read_first(("OPENAI_API_KEY",), "")
    if resolved_api_key:
        client_kwargs["api_key"] = resolved_api_key

    base_url = _read_first(("OPENAI_BASE_URL",), "")
    if base_url:
        client_kwargs["base_url"] = base_url

    organization = _read_first(("OPENAI_ORG_ID",), "")
    if organization:
        client_kwargs["organization"] = organization

    project = _read_first(("OPENAI_PROJECT",), "")
    if project:
        client_kwargs["project"] = project

    if timeout is not None:
        client_kwargs["timeout"] = timeout

    return client_kwargs
