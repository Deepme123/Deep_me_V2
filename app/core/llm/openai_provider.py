from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterator, Sequence

from app.core.llm_settings import default_reasoning_effort

from .base import LLMProvider
from .errors import is_account_blocked, is_timeout
from .types import JSONValue, LLMJsonSchema, LLMMessage, LLMRequestOptions

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.core.llm_settings import LLMSettings

try:
    from openai import BadRequestError, OpenAI  # type: ignore
except ImportError:  # pragma: no cover
    OpenAI = None  # type: ignore

    class BadRequestError(Exception):
        pass


@dataclass(frozen=True)
class _ResolvedOptions:
    model: str
    temperature: float
    max_tokens: int
    timeout_sec: float
    reasoning_effort: str | None = None


# temperature를 받지 않고 Responses API를 쓰는 reasoning 모델 접두사.
# LLM_REASONING_MODEL_PREFIXES(쉼표 구분)로 추가할 수 있다.
_DEFAULT_REASONING_PREFIXES = ("gpt-5", "gpt-6", "o3", "o4")


def _reasoning_prefixes() -> tuple[str, ...]:
    extra = os.getenv("LLM_REASONING_MODEL_PREFIXES") or ""
    added = tuple(p.strip().lower() for p in extra.split(",") if p.strip())
    return _DEFAULT_REASONING_PREFIXES + added


# 접두사로는 못 알아본 모델이 temperature를 거절하면 여기에 기억해 다음 호출부터 temperature를 빼고 보낸다.
_TEMPERATURE_REJECTED_MODELS: set[str] = set()


def _is_temperature_rejection(exc: Exception) -> bool:
    return "temperature" in str(exc).lower()


class OpenAIProvider(LLMProvider):
    def __init__(
        self,
        *,
        settings: LLMSettings,
        client: Any | None = None,
        backup_models: Sequence[str] = (),
        fail_fast: bool = False,
    ) -> None:
        self._settings = settings
        self._client = client
        self._backup_models = self._resolve_backup_models(backup_models)
        # 뒤에 다른 회사가 기다릴 때 켠다. SDK 재시도와 시간 초과 뒤 예비 모델 시도를 빼 넘길 시간을 남긴다.
        self._fail_fast = fail_fast

    def generate_text(
        self,
        *,
        messages: Sequence[LLMMessage],
        options: LLMRequestOptions | None = None,
    ) -> str:
        return "".join(self.stream_text(messages=messages, options=options))

    def stream_text(
        self,
        *,
        messages: Sequence[LLMMessage],
        options: LLMRequestOptions | None = None,
    ) -> Iterator[str]:
        resolved = self._resolve_options(options)
        client = self._get_client(timeout_sec=resolved.timeout_sec)
        emitted = False

        if self._is_reasoning_model(resolved.model):
            try:
                for piece in self._stream_with_responses(
                    client=client,
                    model=resolved.model,
                    messages=messages,
                    options=resolved,
                ):
                    emitted = True
                    yield piece
                return
            except Exception as exc:
                self._raise_if_final(exc, emitted=emitted)
                logger.warning(
                    "OpenAI responses stream failed for %s; falling back to chat: %s",
                    resolved.model,
                    exc,
                )

        last_error: Exception | None = None
        for model in self._chat_fallback_models(resolved.model):
            try:
                for piece in self._stream_with_chat(
                    client=client,
                    model=model,
                    messages=messages,
                    options=resolved,
                ):
                    emitted = True
                    yield piece
                return
            except Exception as exc:
                self._raise_if_final(exc, emitted=emitted)
                last_error = exc
                logger.warning("OpenAI chat stream failed for %s: %s", model, exc)

        # 원인 예외를 이어 둬야 오류 알림이 API 상태 코드(예: HTTP 401 invalid_api_key)를 보여 줄 수 있다.
        raise RuntimeError(
            f"OpenAI text streaming failed for model={resolved.model}; last={last_error}"
        ) from last_error

    def generate_json(
        self,
        *,
        messages: Sequence[LLMMessage],
        schema: LLMJsonSchema,
        options: LLMRequestOptions | None = None,
    ) -> JSONValue:
        resolved = self._resolve_options(options)
        client = self._get_client(timeout_sec=resolved.timeout_sec)
        response_format = schema.to_openai_response_format()

        try:
            response = self._create_responses_json(
                client=client,
                model=resolved.model,
                messages=messages,
                options=resolved,
                response_format=response_format,
            )
            return self._parse_json_response(response)
        except Exception as exc:
            self._raise_if_final(exc)
            logger.warning(
                "OpenAI responses JSON request failed for %s; falling back to chat: %s",
                resolved.model,
                exc,
            )

        last_error: Exception | None = None
        for model in self._chat_fallback_models(resolved.model):
            try:
                response = self._create_chat_completion(
                    client=client,
                    model=model,
                    messages=messages,
                    options=resolved,
                    stream=False,
                    response_format=response_format,
                )
                return self._parse_json_response(response)
            except Exception as exc:
                self._raise_if_final(exc)
                last_error = exc
                logger.warning("OpenAI chat JSON request failed for %s: %s", model, exc)

        raise RuntimeError(
            f"OpenAI JSON generation failed for model={resolved.model}; last={last_error}"
        ) from last_error

    def _raise_if_final(self, exc: Exception, *, emitted: bool = False) -> None:
        """다음 모델로 넘기지 않을 실패면 그대로 올린다. 이미 나간 답 뒤에 다른 답을 이어 붙이지 않는다."""
        if emitted or is_account_blocked(exc) or (self._fail_fast and is_timeout(exc)):
            raise RuntimeError(f"OpenAI request failed: {exc}") from exc

    def _chat_to_responses_format(self, response_format: dict[str, Any]) -> dict[str, Any]:
        # chat.completions uses {"type": "json_schema", "json_schema": {"name": ..., "schema": ...}}
        # responses API uses {"type": "json_schema", "name": ..., "schema": ...} (flattened)
        if response_format.get("type") == "json_schema":
            inner = response_format.get("json_schema", {})
            return {
                "type": "json_schema",
                "name": inner.get("name", "output"),
                "schema": inner.get("schema", {}),
                "strict": inner.get("strict", True),
            }
        return response_format

    def _create_responses_json(
        self,
        *,
        client: Any,
        model: str,
        messages: Sequence[LLMMessage],
        options: _ResolvedOptions,
        response_format: dict[str, Any],
    ) -> Any:
        params: dict[str, Any] = {
            "model": model,
            "input": self._to_responses_input(messages),
            "text": {"format": self._chat_to_responses_format(response_format)},
        }
        if options.max_tokens > 0:
            params["max_output_tokens"] = options.max_tokens
        if self._accepts_temperature(model):
            params["temperature"] = options.temperature
        elif options.reasoning_effort and self._is_reasoning_model(model):
            params["reasoning"] = {"effort": options.reasoning_effort}

        try:
            return client.responses.create(**params)
        except TypeError as exc:
            if "text" not in str(exc):
                raise

        legacy_params = dict(params)
        legacy_params.pop("text", None)
        legacy_params["response_format"] = response_format
        return client.responses.create(**legacy_params)

    def _resolve_backup_models(self, backup_models: Sequence[str]) -> tuple[str, ...]:
        cleaned = tuple(model.strip() for model in backup_models if model.strip())
        if cleaned:
            return cleaned

        raw = os.getenv("LLM_BACKUP_MODELS")
        if not raw:
            from app.core.llm_settings import DEFAULT_LLM_BACKUP_MODELS

            return DEFAULT_LLM_BACKUP_MODELS
        return tuple(model.strip() for model in raw.split(",") if model.strip())

    def _resolve_options(self, options: LLMRequestOptions | None) -> _ResolvedOptions:
        if options is None:
            return _ResolvedOptions(
                model=self._settings.model,
                temperature=self._settings.temperature,
                max_tokens=self._settings.max_tokens,
                timeout_sec=self._settings.timeout_sec,
                reasoning_effort=default_reasoning_effort(),
            )

        return _ResolvedOptions(
            model=(options.model or self._settings.model).strip() or self._settings.model,
            temperature=(
                self._settings.temperature
                if options.temperature is None
                else float(options.temperature)
            ),
            max_tokens=(
                self._settings.max_tokens if options.max_tokens is None else int(options.max_tokens)
            ),
            timeout_sec=(
                self._settings.timeout_sec
                if options.timeout_sec is None
                else float(options.timeout_sec)
            ),
            reasoning_effort=(
                (options.reasoning_effort or "").strip().lower() or default_reasoning_effort()
            ),
        )

    def _get_client(self, *, timeout_sec: float) -> Any:
        if self._client is not None:
            return self._client
        if OpenAI is None:
            raise RuntimeError("openai package is not installed. Check requirements.txt.")
        from app.core.llm_settings import build_openai_client_kwargs

        return OpenAI(
            **build_openai_client_kwargs(
                api_key=self._settings.openai_api_key or None,
                timeout=timeout_sec,
            ),
            **({"max_retries": 0} if self._fail_fast else {}),
        )

    def _chat_fallback_models(self, primary_model: str) -> tuple[str, ...]:
        ordered: list[str] = []
        if not self._is_reasoning_model(primary_model):
            ordered.append(primary_model)
        ordered.extend(self._backup_models)

        deduped: list[str] = []
        for model in ordered:
            cleaned = model.strip()
            if cleaned and cleaned not in deduped:
                deduped.append(cleaned)
        return tuple(deduped)

    def _stream_with_responses(
        self,
        *,
        client: Any,
        model: str,
        messages: Sequence[LLMMessage],
        options: _ResolvedOptions,
    ) -> Iterator[str]:
        params: dict[str, Any] = {
            "model": model,
            "input": self._to_responses_input(messages),
        }
        if options.max_tokens > 0:
            params["max_output_tokens"] = options.max_tokens
        if self._accepts_temperature(model):
            params["temperature"] = options.temperature
        elif options.reasoning_effort and self._is_reasoning_model(model):
            params["reasoning"] = {"effort": options.reasoning_effort}

        with client.responses.stream(**params) as stream:
            emitted = False
            for event in stream:
                event_type = getattr(event, "type", None)
                if event_type == "response.output_text.delta":
                    piece = getattr(event, "delta", None)
                    if piece:
                        emitted = True
                        yield piece
                elif event_type == "response.error":
                    error = getattr(event, "error", None)
                    raise RuntimeError(str(error) if error else "responses stream error")

            if emitted:
                return

            final_response = stream.get_final_response()
            try:
                final_text = self._extract_response_text(final_response)
            except ValueError:
                final_text = ""
            if final_text:
                yield final_text

    def _stream_with_chat(
        self,
        *,
        client: Any,
        model: str,
        messages: Sequence[LLMMessage],
        options: _ResolvedOptions,
    ) -> Iterator[str]:
        stream = self._create_chat_completion(
            client=client,
            model=model,
            messages=messages,
            options=options,
            stream=True,
        )
        emitted = False
        for chunk in stream:
            try:
                delta = chunk.choices[0].delta.content
            except Exception:
                delta = None
            text = self._coerce_text(delta)
            if text:
                emitted = True
                yield text
        # 추론 토큰이 출력 예산을 다 쓰면 내용 없이 끝난다. 빈 답을 보내지 않고 다음 예비 모델로 넘긴다.
        if not emitted:
            raise RuntimeError(f"OpenAI chat stream returned no text for model={model}")

    def _create_chat_completion(
        self,
        *,
        client: Any,
        model: str,
        messages: Sequence[LLMMessage],
        options: _ResolvedOptions,
        stream: bool,
        response_format: dict[str, Any] | None = None,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": self._to_chat_messages(messages),
            "stream": stream,
        }
        if options.max_tokens > 0:
            kwargs["max_completion_tokens"] = options.max_tokens
        if response_format is not None:
            kwargs["response_format"] = response_format
        if self._accepts_temperature(model):
            kwargs["temperature"] = options.temperature
        elif options.reasoning_effort and self._is_reasoning_model(model):
            # Responses 경로와 같은 추론 강도. 빠지면 모델 기본 강도로 돌아 출력 예산을 추론이 먼저 쓴다.
            kwargs["reasoning_effort"] = options.reasoning_effort

        # 400 거절 사유 하나씩 고쳐 가며 재시도한다(temperature, max_completion_tokens, reasoning_effort).
        # 같은 사유로 두 번 거절되는 일은 없으므로 각각 최대 한 번만 시도한다.
        for _ in range(4):
            try:
                return client.chat.completions.create(**kwargs)
            except BadRequestError as exc:
                if "temperature" in kwargs and _is_temperature_rejection(exc):
                    logger.warning(
                        "OpenAI rejected temperature for %s; retrying without it", model
                    )
                    _TEMPERATURE_REJECTED_MODELS.add(model)
                    kwargs.pop("temperature", None)
                elif "reasoning_effort" in kwargs and "reasoning_effort" in str(exc):
                    kwargs.pop("reasoning_effort", None)
                elif "max_completion_tokens" in kwargs and "max_completion_tokens" in str(exc):
                    kwargs.pop("max_completion_tokens", None)
                    if options.max_tokens > 0:
                        kwargs["max_tokens"] = options.max_tokens
                else:
                    raise
        return client.chat.completions.create(**kwargs)

    def _parse_json_response(self, response: Any) -> JSONValue:
        raw_text = self._extract_response_text(response).strip()
        truncated = self._hit_max_tokens(response)
        if not raw_text:
            if truncated:
                raise RuntimeError("OpenAI JSON generation hit max_output_tokens before any output.")
            raise RuntimeError("LLM returned an empty JSON response.")
        try:
            return json.loads(raw_text)
        except json.JSONDecodeError as exc:
            if truncated:
                raise RuntimeError(
                    "OpenAI JSON generation was truncated by max_output_tokens before completing valid JSON."
                ) from exc
            raise RuntimeError("LLM response was not valid JSON.") from exc

    def _hit_max_tokens(self, response: Any) -> bool:
        if getattr(response, "status", None) == "incomplete":
            return True
        choices = getattr(response, "choices", None)
        if choices:
            finish_reason = getattr(choices[0], "finish_reason", None)
            if finish_reason == "length":
                return True
        return False

    def _extract_response_text(self, response: Any) -> str:
        output_text = getattr(response, "output_text", None)
        text = self._coerce_text(output_text)
        if text:
            return text

        choices = getattr(response, "choices", None)
        if choices:
            choice = choices[0]
            message = getattr(choice, "message", None)
            text = self._coerce_text(getattr(message, "content", None))
            if text:
                return text

        output = getattr(response, "output", None)
        if output:
            fragments: list[str] = []
            for block in output:
                content_items = getattr(block, "content", None)
                if content_items is None and isinstance(block, dict):
                    content_items = block.get("content")
                for item in content_items or []:
                    text = getattr(item, "text", None)
                    if text is None and isinstance(item, dict):
                        text = item.get("text")
                    fragment = self._coerce_text(text)
                    if fragment:
                        fragments.append(fragment)
            if fragments:
                return "".join(fragments)

        raise ValueError("Unable to read content from OpenAI response.")

    def _to_responses_input(self, messages: Sequence[LLMMessage]) -> list[dict[str, Any]]:
        return [
            {
                "role": message.role,
                "content": [
                    {
                        "type": self._responses_content_type_for_role(message.role),
                        "text": message.content,
                    }
                ],
            }
            for message in messages
        ]

    def _responses_content_type_for_role(self, role: str) -> str:
        return "output_text" if role == "assistant" else "input_text"

    def _to_chat_messages(self, messages: Sequence[LLMMessage]) -> list[dict[str, str]]:
        return [{"role": message.role, "content": message.content} for message in messages]

    def _coerce_text(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            fragments = [self._coerce_text(item) for item in value]
            return "".join(fragment for fragment in fragments if fragment)
        if isinstance(value, dict):
            text = value.get("text")
            if text is not None:
                return self._coerce_text(text)
            value_text = value.get("value")
            if value_text is not None:
                return self._coerce_text(value_text)
            return ""

        text_attr = getattr(value, "text", None)
        if text_attr is not None:
            return self._coerce_text(text_attr)
        value_attr = getattr(value, "value", None)
        if value_attr is not None:
            return self._coerce_text(value_attr)
        return ""

    def _is_reasoning_model(self, model: str) -> bool:
        normalized = (model or "").lower()
        return normalized.startswith(_reasoning_prefixes())

    def _accepts_temperature(self, model: str) -> bool:
        if self._is_reasoning_model(model):
            return False
        return model not in _TEMPERATURE_REJECTED_MODELS
