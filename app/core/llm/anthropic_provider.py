from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterator, Sequence

from app.core.llm_settings import default_reasoning_effort

from .base import LLMProvider
from .types import JSONValue, LLMJsonSchema, LLMMessage, LLMRequestOptions

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.core.llm_settings import LLMSettings

# Anthropic JSON 출력 스키마가 400으로 거절하는 제약(minItems는 0·1만 허용).
_UNSUPPORTED_SCHEMA_KEYS = frozenset({"minimum", "maximum", "multipleOf", "maxItems"})

_EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})
# effort를 보내면 400으로 거절하는 모델.
_NO_EFFORT_PREFIXES = ("claude-haiku-4-5",)

try:
    from anthropic import APIError, Anthropic  # type: ignore
except ImportError:  # pragma: no cover
    Anthropic = None  # type: ignore

    class APIError(Exception):
        pass


def _to_anthropic_schema(node: Any) -> Any:
    """지원하지 않는 제약을 description으로 옮긴다. SDK의 transform_schema는 0.84.0에서 enum까지 빼 버려 쓰지 않는다."""
    if not isinstance(node, dict):
        return node
    result: dict[str, Any] = {}
    moved: list[str] = []
    for key, value in node.items():
        if key in _UNSUPPORTED_SCHEMA_KEYS or (key == "minItems" and value not in (0, 1)):
            moved.append(f"{key}: {value}")
        elif key == "properties":
            result[key] = {name: _to_anthropic_schema(prop) for name, prop in value.items()}
        elif key == "items":
            result[key] = _to_anthropic_schema(value)
        else:
            result[key] = value
    if moved:
        result["description"] = " ".join(filter(None, [result.get("description"), "{" + ", ".join(moved) + "}"]))
    return result


@dataclass(frozen=True)
class _ResolvedOptions:
    model: str
    max_tokens: int
    timeout_sec: float
    effort: str | None = None


class AnthropicProvider(LLMProvider):
    # 최신 Claude 모델은 temperature와 도구 강제(tool_choice)를 400으로 거절해 둘 다 쓰지 않는다.
    def __init__(
        self,
        *,
        settings: LLMSettings,
        client: Any | None = None,
    ) -> None:
        self._settings = settings
        self._client = client

    def generate_text(
        self,
        *,
        messages: Sequence[LLMMessage],
        options: LLMRequestOptions | None = None,
    ) -> str:
        resolved = self._resolve_options(options)
        client = self._get_request_client(timeout_sec=resolved.timeout_sec)
        params = self._build_message_params(
            messages=messages, extra_system=options.claude_system if options else None
        )
        try:
            response = client.messages.create(
                model=resolved.model,
                max_tokens=resolved.max_tokens,
                **self._output_config(resolved),
                **params,
            )
            self._ensure_complete(response)
            return self._extract_text_response(response)
        except Exception as exc:
            raise RuntimeError(
                f"Anthropic text generation failed for model={resolved.model}: {exc}"
            ) from exc

    def stream_text(
        self,
        *,
        messages: Sequence[LLMMessage],
        options: LLMRequestOptions | None = None,
    ) -> Iterator[str]:
        resolved = self._resolve_options(options)
        client = self._get_request_client(timeout_sec=resolved.timeout_sec)
        params = self._build_message_params(
            messages=messages, extra_system=options.claude_system if options else None
        )

        try:
            with client.messages.stream(
                model=resolved.model,
                max_tokens=resolved.max_tokens,
                **self._output_config(resolved),
                **params,
            ) as stream:
                emitted = False
                for piece in getattr(stream, "text_stream", None) or ():
                    if piece:
                        emitted = True
                        yield piece

                final_message = stream.get_final_message()
                self._ensure_complete(final_message)
                if not emitted:
                    final_text = self._extract_text_response(final_message)
                    if final_text:
                        yield final_text
        except Exception as exc:
            raise RuntimeError(
                f"Anthropic text streaming failed for model={resolved.model}: {exc}"
            ) from exc

    def generate_json(
        self,
        *,
        messages: Sequence[LLMMessage],
        schema: LLMJsonSchema,
        options: LLMRequestOptions | None = None,
    ) -> JSONValue:
        resolved = self._resolve_options(options)
        client = self._get_request_client(timeout_sec=resolved.timeout_sec)
        params = self._build_message_params(messages=messages)
        try:
            response = client.messages.create(
                model=resolved.model,
                max_tokens=resolved.max_tokens,
                **self._output_config(
                    resolved,
                    format={"type": "json_schema", "schema": _to_anthropic_schema(dict(schema.schema))},
                ),
                **params,
            )
            self._ensure_complete(response)
            return self._extract_json(response)
        except Exception as exc:
            raise RuntimeError(
                f"Anthropic JSON generation failed for model={resolved.model}: {exc}"
            ) from exc

    def _resolve_options(self, options: LLMRequestOptions | None) -> _ResolvedOptions:
        if options is None:
            return _ResolvedOptions(
                model=self._settings.model,
                max_tokens=max(1, int(self._settings.max_tokens)),
                timeout_sec=self._settings.timeout_sec,
                effort=self._resolve_effort(None, self._settings.model),
            )

        resolved_model = (options.model or self._settings.model).strip() or self._settings.model
        resolved_max_tokens = (
            self._settings.max_tokens if options.max_tokens is None else int(options.max_tokens)
        )
        resolved_timeout = (
            self._settings.timeout_sec
            if options.timeout_sec is None
            else float(options.timeout_sec)
        )
        return _ResolvedOptions(
            model=resolved_model,
            max_tokens=max(1, resolved_max_tokens),
            timeout_sec=resolved_timeout,
            effort=self._resolve_effort(options.reasoning_effort, resolved_model),
        )

    @staticmethod
    def _resolve_effort(requested: str | None, model: str) -> str | None:
        effort = (requested or "").strip().lower() or default_reasoning_effort()
        if effort not in _EFFORT_LEVELS or model.startswith(_NO_EFFORT_PREFIXES):
            return None
        return effort

    @staticmethod
    def _output_config(options: _ResolvedOptions, **extra: Any) -> dict[str, Any]:
        config = {**({"effort": options.effort} if options.effort else {}), **extra}
        return {"output_config": config} if config else {}

    @staticmethod
    def _ensure_complete(response: Any) -> None:
        """잘림·거절·스키마 불일치로 끝난 답은 정상 답처럼 쓰지 않는다."""
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason not in ("end_turn", "stop_sequence"):
            raise RuntimeError(f"Anthropic response stopped early: {stop_reason}")

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if Anthropic is None:
            raise RuntimeError("anthropic package is not installed. Check requirements.txt.")
        if not self._settings.anthropic_api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured.")
        return Anthropic(api_key=self._settings.anthropic_api_key)

    def _get_request_client(self, *, timeout_sec: float) -> Any:
        client = self._get_client()
        if hasattr(client, "with_options"):
            return client.with_options(timeout=timeout_sec)
        return client

    def _build_message_params(
        self, *, messages: Sequence[LLMMessage], extra_system: str | None = None
    ) -> dict[str, Any]:
        system_parts: list[str] = []
        conversation: list[dict[str, str]] = []

        for message in messages:
            if message.role == "system":
                if message.content:
                    system_parts.append(message.content)
                continue
            conversation.append({"role": message.role, "content": message.content})

        if not conversation:
            raise ValueError("Anthropic requests require at least one non-system message.")

        if extra_system:
            system_parts.append(extra_system)
        params: dict[str, Any] = {"messages": conversation}
        if system_parts:
            params["system"] = "\n\n".join(system_parts)
        return params

    def _extract_text_response(self, response: Any) -> str:
        fragments = self._text_blocks(response)
        if fragments:
            return "".join(fragments)

        raise ValueError("Unable to read text from Anthropic response.")

    def _text_blocks(self, response: Any) -> list[str]:
        blocks = [b for b in self._iter_content_blocks(response) if self._block_type(b) == "text"]
        return [text for text in (self._read_block_value(b, "text") for b in blocks) if text]

    def _extract_json(self, response: Any) -> JSONValue:
        # 앞쪽 text 블록에는 쓰다 만 JSON이 남을 수 있어 마지막 것만 읽는다(공식 안내).
        texts = self._text_blocks(response)
        if not texts:
            raise ValueError("Unable to read text from Anthropic response.")
        return json.loads(texts[-1])

    def _iter_content_blocks(self, response: Any) -> list[Any]:
        content = getattr(response, "content", None)
        if content is None and isinstance(response, dict):
            content = response.get("content")
        if not content:
            return []
        return list(content)

    def _block_type(self, block: Any) -> str | None:
        value = getattr(block, "type", None)
        if value is None and isinstance(block, dict):
            value = block.get("type")
        return value

    def _read_block_value(self, block: Any, key: str) -> Any:
        value = getattr(block, key, None)
        if value is None and isinstance(block, dict):
            value = block.get(key)
        return value
