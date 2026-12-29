from __future__ import annotations

from dataclasses import replace
from typing import Sequence

from app.core.llm_settings import LLMSettings, get_fallback_target, get_llm_settings

from .anthropic_provider import AnthropicProvider
from .base import LLMProvider
from .fallback_provider import PRIMARY_TIME_SHARE, FallbackProvider
from .openai_provider import OpenAIProvider


_COMPANY_NAMES = {"openai": "OpenAI", "anthropic": "클로드"}


def create_llm_provider(
    *,
    model_default: str,
    model_legacy_names: Sequence[str] = (),
    temperature_default: float = 0.7,
    max_tokens_default: int = 800,
    max_tokens_override_names: Sequence[str] = (),
    timeout_default: float = 60.0,
    fallback_model_names: Sequence[str] = (),
) -> LLMProvider:
    settings = get_llm_settings(
        model_default=model_default,
        model_legacy_names=model_legacy_names,
        temperature_default=temperature_default,
        max_tokens_default=max_tokens_default,
        max_tokens_override_names=max_tokens_override_names,
        timeout_default=timeout_default,
    )
    target = get_fallback_target(model_names=fallback_model_names)
    if target is None:
        return create_llm_provider_from_settings(settings)
    # 바깥 제한(LLM_STREAM_TIMEOUT, ANALYSIS_CARD_TIMEOUT)이 끝나기 전에 폴백할 시간을 남긴다.
    primary = replace(settings, timeout_sec=settings.timeout_sec * PRIMARY_TIME_SHARE)
    fallback = replace(settings, provider=target.provider, model=target.model)
    return FallbackProvider(
        primary=create_llm_provider_from_settings(primary, fail_fast=True),
        fallback=create_llm_provider_from_settings(fallback),
        primary_name=_COMPANY_NAMES[settings.provider],
        fallback_name=_COMPANY_NAMES[target.provider],
    )


def create_llm_provider_from_settings(settings: LLMSettings, *, fail_fast: bool = False) -> LLMProvider:
    provider = settings.provider.strip().lower()
    if provider == "openai":
        return OpenAIProvider(settings=settings, fail_fast=fail_fast)
    if provider == "anthropic":
        return AnthropicProvider(settings=settings)
    raise ValueError(f"Unsupported LLM provider: {settings.provider}")
