from __future__ import annotations

import logging
from dataclasses import dataclass
from collections.abc import Generator
from typing import Optional

from app.backend.core.prompt_loader import get_claude_style
from app.core.llm import (
    LLMMessage,
    LLMRequestOptions,
)
from app.core.llm.providers import get_backend_provider
from app.core.llm_settings import DEFAULT_LLM_MODEL, get_llm_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackendLLMInfo:
    provider: str
    model: str


def _compose_system(system_prompt: str, task_prompt: Optional[str]) -> str:
    if task_prompt:
        return f"{system_prompt}\n\n---\n[Task Prompt]\n{task_prompt}"
    return system_prompt


def _build_messages(
    system_prompt: str,
    task_prompt: Optional[str],
    conversation: list[tuple[str, str]],
) -> list[LLMMessage]:
    messages = [
        LLMMessage(
            role="system",
            content=_compose_system(system_prompt, task_prompt),
        )
    ]
    for role, text in conversation:
        messages.append(
            LLMMessage(
                role="user" if role == "user" else "assistant",
                content=text or "",
            )
        )
    return messages


def _build_request_options(
    *,
    temperature: Optional[float],
    max_tokens: Optional[int],
    model: Optional[str],
    styled: bool,
) -> LLMRequestOptions:
    return LLMRequestOptions(
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        claude_system=get_claude_style() if styled else None,
    )


def get_backend_llm_info(*, model: Optional[str] = None) -> BackendLLMInfo:
    settings = get_llm_settings(model_default=DEFAULT_LLM_MODEL, timeout_default=60.0)
    resolved_model = (model or settings.model).strip() or settings.model
    return BackendLLMInfo(
        provider=settings.provider,
        model=resolved_model,
    )


def stream_noa_response(
    *,
    system_prompt: str,
    task_prompt: Optional[str],
    conversation: list[tuple[str, str]],
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = 800,
    model: Optional[str] = None,
    styled: bool = True,
) -> Generator[str, None, None]:
    provider = get_backend_provider()
    messages = _build_messages(system_prompt, task_prompt, conversation)
    options = _build_request_options(
        temperature=temperature,
        max_tokens=max_tokens,
        model=model,
        styled=styled,
    )
    logger.debug("LLM stream request prepared | messages=%s model=%s", len(messages), model)
    yield from provider.stream_text(messages=messages, options=options)


def generate_noa_response(
    *,
    system_prompt: str,
    task_prompt: Optional[str],
    conversation: list[tuple[str, str]],
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = 800,
    model: Optional[str] = None,
    styled: bool = True,
) -> str:
    provider = get_backend_provider()
    messages = _build_messages(system_prompt, task_prompt, conversation)
    options = _build_request_options(
        temperature=temperature,
        max_tokens=max_tokens,
        model=model,
        styled=styled,
    )
    logger.debug("LLM text request prepared | messages=%s model=%s", len(messages), model)
    return provider.generate_text(messages=messages, options=options)


def rewrite_noa_reply(
    *,
    instruction: str,
    draft: str,
    max_tokens: Optional[int] = 1500,
    timeout_sec: Optional[float] = None,
) -> str:
    """노아 답 초안을 지시대로 다시 쓴다(데모 1.2 ⑤ 고쳐 쓰기). 노아와 같은 모델을 쓴다."""
    provider = get_backend_provider()
    messages = [
        LLMMessage(role="system", content=instruction),
        LLMMessage(role="user", content=draft),
    ]
    options = LLMRequestOptions(
        temperature=0.0,
        max_tokens=max_tokens,
        timeout_sec=timeout_sec,
    )
    return provider.generate_text(messages=messages, options=options)
