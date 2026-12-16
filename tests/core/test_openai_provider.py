from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.llm import LLMJsonSchema, LLMMessage, OpenAIProvider


def _build_settings(model: str):
    return SimpleNamespace(
        provider="openai",
        model=model,
        temperature=0.3,
        max_tokens=256,
        timeout_sec=12.0,
        openai_api_key="test-key",
        anthropic_api_key="",
    )


def _make_chunk(text: str):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=text),
            )
        ]
    )


class FakeStreamContext:
    def __init__(self, events, final_response=None):
        self._events = list(events)
        self._final_response = final_response or SimpleNamespace(output_text="")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def __iter__(self):
        return iter(self._events)

    def get_final_response(self):
        return self._final_response


class FakeResponsesAPI:
    def __init__(self, *, create_result=None, create_errors=None, stream_result=None, stream_error=None):
        self.create_result = create_result
        self.create_errors = list(create_errors or [])
        self.stream_result = stream_result
        self.stream_error = stream_error
        self.create_calls = []
        self.stream_calls = []

    def create(self, **kwargs):
        self.create_calls.append(kwargs)
        if self.create_errors:
            raise self.create_errors.pop(0)
        return self.create_result

    def stream(self, **kwargs):
        self.stream_calls.append(kwargs)
        if self.stream_error is not None:
            raise self.stream_error
        return self.stream_result


class FakeChatCompletionsAPI:
    def __init__(self, *, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


class FakeClient:
    def __init__(self, *, responses: FakeResponsesAPI, chat_result=None, chat_error=None):
        self.responses = responses
        self.chat = SimpleNamespace(
            completions=FakeChatCompletionsAPI(result=chat_result, error=chat_error)
        )


def test_generate_json_parses_responses_output_text():
    responses = FakeResponsesAPI(create_result=SimpleNamespace(output_text='{"ok": true}'))
    client = FakeClient(responses=responses)
    provider = OpenAIProvider(settings=_build_settings("gpt-4.1-mini"), client=client)

    result = provider.generate_json(
        messages=[
            LLMMessage(role="system", content="Return JSON."),
            LLMMessage(role="user", content="Ping"),
        ],
        schema=LLMJsonSchema(name="sample", schema={"type": "object"}),
    )

    assert result == {"ok": True}
    assert responses.create_calls[0]["model"] == "gpt-4.1-mini"
    assert responses.create_calls[0]["text"]["format"]["name"] == "sample"


def test_generate_json_normalizes_openai_strict_schema_for_optional_fields():
    schema = LLMJsonSchema(
        name="sample",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "summary": {"type": "string"},
                "tags": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "label": {"type": "string"},
                            "score": {"type": "integer"},
                        },
                        "required": ["label"],
                    },
                },
            },
            "required": ["summary"],
        },
    )

    normalized = schema.to_openai_response_format()["json_schema"]["schema"]

    assert normalized["required"] == ["summary", "tags"]
    assert normalized["properties"]["summary"]["type"] == "string"
    assert normalized["properties"]["tags"]["type"] == ["array", "null"]
    assert normalized["properties"]["tags"]["items"]["required"] == ["label", "score"]
    assert normalized["properties"]["tags"]["items"]["properties"]["score"]["type"] == [
        "integer",
        "null",
    ]


def test_generate_json_falls_back_to_legacy_responses_response_format():
    responses = FakeResponsesAPI(
        create_result=SimpleNamespace(output_text='{"ok": true}'),
        create_errors=[TypeError("got an unexpected keyword argument 'text'")],
    )
    client = FakeClient(responses=responses)
    provider = OpenAIProvider(settings=_build_settings("gpt-4.1-mini"), client=client)

    result = provider.generate_json(
        messages=[
            LLMMessage(role="system", content="Return JSON."),
            LLMMessage(role="user", content="Ping"),
        ],
        schema=LLMJsonSchema(name="sample", schema={"type": "object"}),
    )

    assert result == {"ok": True}
    assert "text" in responses.create_calls[0]
    assert responses.create_calls[1]["response_format"]["json_schema"]["name"] == "sample"


def test_stream_text_uses_primary_chat_model_for_non_reasoning_model():
    responses = FakeResponsesAPI()
    client = FakeClient(responses=responses, chat_result=[_make_chunk("hello "), _make_chunk("world")])
    provider = OpenAIProvider(settings=_build_settings("gpt-4o-mini"), client=client)

    output = "".join(
        provider.stream_text(
            messages=[
                LLMMessage(role="system", content="Be brief."),
                LLMMessage(role="user", content="Say hi"),
            ]
        )
    )

    assert output == "hello world"
    assert client.chat.completions.calls[0]["model"] == "gpt-4o-mini"
    assert responses.stream_calls == []


def test_stream_text_falls_back_from_reasoning_responses_to_chat_backups():
    responses = FakeResponsesAPI(stream_error=RuntimeError("responses failed"))
    client = FakeClient(responses=responses, chat_result=[_make_chunk("fallback")])
    provider = OpenAIProvider(
        settings=_build_settings("gpt-5-mini"),
        client=client,
        backup_models=("gpt-4o-mini",),
    )

    output = "".join(
        provider.stream_text(
            messages=[
                LLMMessage(role="system", content="System"),
                LLMMessage(role="user", content="User"),
            ]
        )
    )

    assert output == "fallback"
    assert responses.stream_calls[0]["model"] == "gpt-5-mini"
    assert client.chat.completions.calls[0]["model"] == "gpt-4o-mini"


def test_generate_json_reports_truncation_when_max_tokens_hit():
    responses = FakeResponsesAPI(create_errors=[RuntimeError("responses unavailable")])
    chat_result = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content='{"summary": "tru'),
                finish_reason="length",
            )
        ]
    )
    client = FakeClient(responses=responses, chat_result=chat_result)
    provider = OpenAIProvider(
        settings=_build_settings("gpt-5-mini"),
        client=client,
        backup_models=("gpt-4o-mini",),
    )

    with pytest.raises(RuntimeError) as exc_info:
        provider.generate_json(
            messages=[
                LLMMessage(role="system", content="Return JSON."),
                LLMMessage(role="user", content="Ping"),
            ],
            schema=LLMJsonSchema(name="sample", schema={"type": "object"}),
        )

    assert "max_output_tokens" in str(exc_info.value)


def test_generate_json_falls_back_to_backup_model_not_primary_reasoning_model():
    # P2-1 (docs/analysis-card-error-audit.md) 확인용: responses API가 실패하면
    # chat-completions 폴백은 reasoning 모델 자기 자신은 건너뛰고 곧바로 backup
    # 모델(gpt-4o-mini 등)로 넘어간다. 분석카드 기본 모델이 reasoning 모델이라
    # 이 경로를 그대로 탄다 — 조용한 모델 다운그레이드.
    responses = FakeResponsesAPI(create_errors=[RuntimeError("responses unavailable")])
    chat_result = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content='{"ok": true}'),
                finish_reason="stop",
            )
        ]
    )
    client = FakeClient(responses=responses, chat_result=chat_result)
    provider = OpenAIProvider(
        settings=_build_settings("gpt-5-mini"),
        client=client,
        backup_models=("gpt-4o-mini", "gpt-4o"),
    )

    result = provider.generate_json(
        messages=[
            LLMMessage(role="system", content="Return JSON."),
            LLMMessage(role="user", content="Ping"),
        ],
        schema=LLMJsonSchema(name="sample", schema={"type": "object"}),
    )

    assert result == {"ok": True}
    assert client.chat.completions.calls[0]["model"] == "gpt-4o-mini"
    assert all(call["model"] != "gpt-5-mini" for call in client.chat.completions.calls)


def test_responses_input_uses_output_text_for_assistant_history():
    provider = OpenAIProvider(settings=_build_settings("gpt-5-mini"), client=FakeClient(responses=FakeResponsesAPI()))

    payload = provider._to_responses_input(
        [
            LLMMessage(role="system", content="System"),
            LLMMessage(role="assistant", content="Earlier reply"),
            LLMMessage(role="user", content="Latest user message"),
        ]
    )

    assert payload[0]["content"] == [{"type": "input_text", "text": "System"}]
    assert payload[1]["content"] == [{"type": "output_text", "text": "Earlier reply"}]
    assert payload[2]["content"] == [{"type": "input_text", "text": "Latest user message"}]


def _delta_event(text):
    return SimpleNamespace(type="response.output_text.delta", delta=text)


def test_gpt6_is_reasoning_model_and_sends_effort_without_temperature(monkeypatch):
    from app.core.llm import LLMRequestOptions

    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)
    responses = FakeResponsesAPI(stream_result=FakeStreamContext([_delta_event("ok")]))
    client = FakeClient(responses=responses, chat_result=[])
    provider = OpenAIProvider(settings=_build_settings("gpt-6-luna"), client=client)

    out = "".join(
        provider.stream_text(
            messages=[LLMMessage(role="user", content="hi")],
            options=LLMRequestOptions(temperature=0.7, reasoning_effort="low"),
        )
    )

    assert out == "ok"
    call = responses.stream_calls[0]
    assert call["model"] == "gpt-6-luna"
    assert "temperature" not in call
    assert call["reasoning"] == {"effort": "low"}


def test_reasoning_effort_defaults_from_env(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "low")
    responses = FakeResponsesAPI(stream_result=FakeStreamContext([_delta_event("ok")]))
    provider = OpenAIProvider(
        settings=_build_settings("gpt-6-luna"), client=FakeClient(responses=responses, chat_result=[])
    )
    "".join(provider.stream_text(messages=[LLMMessage(role="user", content="hi")]))
    assert responses.stream_calls[0]["reasoning"] == {"effort": "low"}


def test_extra_reasoning_prefixes_from_env(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_MODEL_PREFIXES", "luna-")
    provider = OpenAIProvider(settings=_build_settings("x"), client=object())
    assert provider._is_reasoning_model("luna-1")
    assert provider._is_reasoning_model("gpt-6-luna")
    assert not provider._is_reasoning_model("gpt-4o-mini")


class _RejectTemperatureChat:
    """temperature가 들어오면 BadRequestError를 내고, 빼면 성공하는 chat API."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        import httpx
        from app.core.llm.openai_provider import BadRequestError

        self.calls.append(dict(kwargs))
        if "temperature" in kwargs:
            request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
            raise BadRequestError(
                "Unsupported value: 'temperature' does not support 0.0",
                response=httpx.Response(400, request=request),
                body=None,
            )
        return [_make_chunk("ok")]


def test_unknown_model_retries_without_temperature_and_remembers(monkeypatch):
    from app.core.llm import openai_provider as op

    monkeypatch.setattr(op, "_TEMPERATURE_REJECTED_MODELS", set())
    chat = _RejectTemperatureChat()
    client = SimpleNamespace(responses=FakeResponsesAPI(), chat=SimpleNamespace(completions=chat))
    provider = OpenAIProvider(settings=_build_settings("mystery-model"), client=client)
    messages = [LLMMessage(role="user", content="hi")]

    assert "".join(provider.stream_text(messages=messages)) == "ok"
    assert "temperature" in chat.calls[0] and "temperature" not in chat.calls[1]

    # 한 번 거절된 모델은 다음 호출부터 처음부터 temperature 없이 보낸다.
    chat.calls.clear()
    assert "".join(provider.stream_text(messages=messages)) == "ok"
    assert len(chat.calls) == 1 and "temperature" not in chat.calls[0]


def test_per_request_reasoning_effort_overrides_env_default(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "high")
    responses = FakeResponsesAPI(stream_result=FakeStreamContext([]))
    provider = OpenAIProvider(
        settings=_build_settings("gpt-6-luna"), client=FakeClient(responses=responses)
    )

    from app.core.llm import LLMRequestOptions

    list(
        provider.stream_text(
            messages=[LLMMessage(role="user", content="hi")],
            options=LLMRequestOptions(reasoning_effort="low"),
        )
    )

    assert responses.stream_calls[0]["reasoning"] == {"effort": "low"}
    assert "temperature" not in responses.stream_calls[0]


def _auth_error():
    import httpx
    from openai import AuthenticationError

    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return AuthenticationError(
        "Incorrect API key provided",
        response=httpx.Response(401, request=request),
        body={"code": "invalid_api_key"},
    )


def _alert_summary(exc: BaseException) -> str:
    import logging

    from app.backend.core.logging_config import build_error_payload

    record = logging.LogRecord("app.test", logging.ERROR, __file__, 1, "failed", (), (type(exc), exc, exc.__traceback__))
    return build_error_payload(record, "운영 서버")["embeds"][0]["description"].split("\n", 1)[0]


def test_stream_text_failure_keeps_api_error_as_cause_for_alerts():
    client = FakeClient(responses=FakeResponsesAPI(), chat_error=_auth_error())
    provider = OpenAIProvider(settings=_build_settings("gpt-4o-mini"), client=client)

    with pytest.raises(RuntimeError) as exc_info:
        list(provider.stream_text(messages=[LLMMessage(role="user", content="hi")]))

    assert exc_info.value.__cause__ is not None
    assert _alert_summary(exc_info.value).endswith("← 원인: AuthenticationError: HTTP 401 invalid_api_key**")


def test_generate_json_failure_keeps_api_error_as_cause_for_alerts():
    client = FakeClient(responses=FakeResponsesAPI(), chat_error=_auth_error())
    provider = OpenAIProvider(settings=_build_settings("gpt-4o-mini"), client=client)

    with pytest.raises(RuntimeError) as exc_info:
        provider.generate_json(
            messages=[LLMMessage(role="user", content="hi")],
            schema=LLMJsonSchema(name="sample", schema={"type": "object"}),
        )

    assert exc_info.value.__cause__ is not None
    assert _alert_summary(exc_info.value).endswith("← 원인: AuthenticationError: HTTP 401 invalid_api_key**")


# 예비 모델 기본값(#159): gpt-4o 계열은 2027-01-14 종료라 기본값에 남으면 예비 경로가 전부 실패한다.
def test_backup_models_default_when_env_unset(monkeypatch):
    from app.core.llm_settings import DEFAULT_LLM_BACKUP_MODELS, DEFAULT_LLM_MODEL

    monkeypatch.delenv("LLM_BACKUP_MODELS", raising=False)
    provider = OpenAIProvider(settings=_build_settings(DEFAULT_LLM_MODEL), client=object())

    assert provider._backup_models == DEFAULT_LLM_BACKUP_MODELS
    assert provider._backup_models[0] == DEFAULT_LLM_MODEL
    assert not [m for m in provider._backup_models if m.startswith("gpt-4o")]


def test_backup_models_env_overrides_default(monkeypatch):
    monkeypatch.setenv("LLM_BACKUP_MODELS", " gpt-5.4-mini-2026-03-17 , gpt-6-luna ,")
    provider = OpenAIProvider(settings=_build_settings("gpt-5.4-mini-2026-03-17"), client=object())

    assert provider._backup_models == ("gpt-5.4-mini-2026-03-17", "gpt-6-luna")


# 운영처럼 메인이 추론 모델이면 Chat 경로에서 메인은 빠지므로, 같은 모델을 예비 목록 첫째로 두어야 Chat으로 다시 시도된다.
def test_chat_fallback_retries_reasoning_primary_only_via_backup_list(monkeypatch):
    monkeypatch.delenv("LLM_BACKUP_MODELS", raising=False)
    provider = OpenAIProvider(settings=_build_settings("gpt-6-luna"), client=object())

    assert provider._chat_fallback_models("gpt-6-luna") == ("gpt-6-luna", "gpt-5.4-mini-2026-03-17")


class _SequencedChat:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.results.pop(0)


# 예비 경로에 추론 모델이 들어오면서(#159): Chat 호출에도 추론 강도를 싣고, 빈 스트림은 다음 예비 모델로 넘긴다.
def test_chat_stream_sends_reasoning_effort_and_skips_empty_backup():
    from app.core.llm import LLMRequestOptions

    chat = _SequencedChat([iter([_make_chunk("")]), iter([_make_chunk("안녕"), _make_chunk("하세요")])])
    client = SimpleNamespace(
        responses=FakeResponsesAPI(stream_error=RuntimeError("responses unavailable")),
        chat=SimpleNamespace(completions=chat),
    )
    provider = OpenAIProvider(
        settings=_build_settings("gpt-6-luna"),
        client=client,
        backup_models=("gpt-6-luna", "gpt-5.4-mini-2026-03-17"),
    )

    text = "".join(
        provider.stream_text(
            messages=[LLMMessage(role="user", content="Ping")],
            options=LLMRequestOptions(reasoning_effort="low"),
        )
    )

    assert text == "안녕하세요"
    assert [c["model"] for c in chat.calls] == ["gpt-6-luna", "gpt-5.4-mini-2026-03-17"]
    assert all(c.get("reasoning_effort") == "low" and "temperature" not in c for c in chat.calls)


def test_chat_omits_reasoning_effort_for_non_reasoning_model():
    from app.core.llm import LLMRequestOptions

    chat = _SequencedChat([iter([_make_chunk("ok")])])
    client = SimpleNamespace(responses=FakeResponsesAPI(), chat=SimpleNamespace(completions=chat))
    provider = OpenAIProvider(settings=_build_settings("gpt-4.1-mini"), client=client, backup_models=("gpt-4.1-mini",))

    assert "".join(provider.stream_text(messages=[LLMMessage(role="user", content="Ping")], options=LLMRequestOptions(reasoning_effort="low"))) == "ok"
    assert "reasoning_effort" not in chat.calls[0] and "temperature" in chat.calls[0]


class _RejectReasoningEffortChat:
    """reasoning_effort가 들어오면 BadRequestError를 내고, 빼면 성공하는 chat API."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        import httpx
        from app.core.llm.openai_provider import BadRequestError

        self.calls.append(dict(kwargs))
        if "reasoning_effort" in kwargs:
            request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
            raise BadRequestError(
                "Unrecognized request argument supplied: reasoning_effort",
                response=httpx.Response(400, request=request),
                body=None,
            )
        return [_make_chunk("ok")]


def test_chat_retries_without_reasoning_effort_when_rejected():
    from app.core.llm import LLMRequestOptions

    chat = _RejectReasoningEffortChat()
    client = SimpleNamespace(
        responses=FakeResponsesAPI(stream_error=RuntimeError("responses unavailable")),
        chat=SimpleNamespace(completions=chat),
    )
    provider = OpenAIProvider(settings=_build_settings("gpt-6-luna"), client=client, backup_models=("gpt-6-luna",))

    out = "".join(provider.stream_text(messages=[LLMMessage(role="user", content="hi")], options=LLMRequestOptions(reasoning_effort="low")))
    assert out == "ok"
    assert "reasoning_effort" in chat.calls[0] and "reasoning_effort" not in chat.calls[1]
