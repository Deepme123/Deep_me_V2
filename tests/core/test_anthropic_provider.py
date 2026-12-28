from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from anthropic import Anthropic

from app.analyze.services.llm_card_schema import CARD_SCHEMA
from app.core.llm import AnthropicProvider, LLMJsonSchema, LLMMessage, LLMRequestOptions
from app.desire.services.need_analyzer import NEED_CODES, RESPONSE_JSON_SCHEMA
from app.desire.services.reflection_writer import _build_schema


def _build_settings(model: str):
    return SimpleNamespace(
        provider="anthropic",
        model=model,
        temperature=0.25,
        max_tokens=256,
        timeout_sec=18.0,
        openai_api_key="",
        anthropic_api_key="anthropic-test-key",
    )


def _text_block(text: str):
    return SimpleNamespace(type="text", text=text)


class FakeMessagesStream:
    def __init__(self, pieces, *, final_message=None):
        self.text_stream = list(pieces)
        self._final_message = final_message or SimpleNamespace(stop_reason="end_turn", content=[])

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get_final_message(self):
        return self._final_message


class FakeMessagesAPI:
    def __init__(self, *, create_result=None, create_error=None, stream_result=None, stream_error=None):
        self.create_result = create_result
        self.create_error = create_error
        self.stream_result = stream_result
        self.stream_error = stream_error
        self.create_calls = []
        self.stream_calls = []

    def create(self, **kwargs):
        self.create_calls.append(kwargs)
        if self.create_error is not None:
            raise self.create_error
        return self.create_result

    def stream(self, **kwargs):
        self.stream_calls.append(kwargs)
        if self.stream_error is not None:
            raise self.stream_error
        return self.stream_result


class FakeClient:
    def __init__(self, *, messages: FakeMessagesAPI):
        self.messages = messages
        self.with_options_calls = []

    def with_options(self, **kwargs):
        self.with_options_calls.append(kwargs)
        return self


def test_generate_text_uses_messages_api_and_system_prompt_separately():
    client = FakeClient(
        messages=FakeMessagesAPI(
            create_result=SimpleNamespace(stop_reason="end_turn", content=[_text_block("hello "), _text_block("world")])
        )
    )
    provider = AnthropicProvider(settings=_build_settings("claude-sonnet-4-5"), client=client)

    result = provider.generate_text(
        messages=[
            LLMMessage(role="system", content="You are brief."),
            LLMMessage(role="assistant", content="Earlier reply"),
            LLMMessage(role="user", content="Say hi"),
        ]
    )

    assert result == "hello world"
    assert client.with_options_calls == [{"timeout": 18.0}]
    call = client.messages.create_calls[0]
    assert call["model"] == "claude-sonnet-4-5"
    assert call["system"] == "You are brief."
    assert call["messages"] == [
        {"role": "assistant", "content": "Earlier reply"},
        {"role": "user", "content": "Say hi"},
    ]


def test_stream_text_yields_text_stream_chunks():
    client = FakeClient(
        messages=FakeMessagesAPI(
            stream_result=FakeMessagesStream(["hel", "lo"], final_message=SimpleNamespace(stop_reason="end_turn", content=[]))
        )
    )
    provider = AnthropicProvider(settings=_build_settings("claude-sonnet-4-5"), client=client)

    output = "".join(
        provider.stream_text(
            messages=[
                LLMMessage(role="system", content="System"),
                LLMMessage(role="user", content="User"),
            ]
        )
    )

    assert output == "hello"
    call = client.messages.stream_calls[0]
    assert "temperature" not in call
    assert call["system"] == "System"
    assert call["messages"] == [{"role": "user", "content": "User"}]


def test_stream_text_falls_back_to_final_message_when_text_stream_is_empty():
    client = FakeClient(
        messages=FakeMessagesAPI(
            stream_result=FakeMessagesStream(
                [],
                final_message=SimpleNamespace(stop_reason="end_turn", content=[_text_block("fallback text")]),
            )
        )
    )
    provider = AnthropicProvider(settings=_build_settings("claude-sonnet-4-5"), client=client)

    output = "".join(
        provider.stream_text(
            messages=[
                LLMMessage(role="system", content="System"),
                LLMMessage(role="user", content="User"),
            ]
        )
    )

    assert output == "fallback text"


@pytest.fixture(autouse=True)
def _no_effort_env(monkeypatch):
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)


def _sdk_provider(sent: list, *, text='{"ok": true}', stop_reason="end_turn", first_text=None, model="claude-sonnet-5-6"):
    """실제 SDK를 거치고 네트워크만 막는다. 가짜 클라이언트는 SDK에 없는 인자도 받아 준다."""

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6",
            "content": [
                {"type": "thinking", "thinking": "", "signature": "sig"},
                *([{"type": "text", "text": first_text}] if first_text else []),
                {"type": "text", "text": text},
            ],
            "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    client = Anthropic(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return AnthropicProvider(settings=_build_settings(model), client=client)


def _stream_provider(sent: list, *, stop_reason="end_turn"):
    events = [
        {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6", "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
        }},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "안녕"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
         "usage": {"output_tokens": 2}},
        {"type": "message_stop"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    client = Anthropic(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return AnthropicProvider(settings=_build_settings("claude-sonnet-5-6"), client=client)


def _schema_nodes(node):
    yield node
    for child in node.get("properties", {}).values():
        yield from _schema_nodes(child)
    if "items" in node:
        yield from _schema_nodes(node["items"])


@pytest.mark.parametrize(
    "schema",
    [RESPONSE_JSON_SCHEMA, CARD_SCHEMA, _build_schema(["자율", "안전"])],
    ids=lambda schema: schema.name,
)
def test_generate_json_sends_request_anthropic_accepts(schema):
    original = json.dumps(schema.schema)
    sent = []

    result = _sdk_provider(sent).generate_json(
        messages=[LLMMessage(role="system", content="Return JSON."), LLMMessage(role="user", content="Analyze")],
        schema=schema,
    )

    assert result == {"ok": True}
    body = sent[0]
    assert set(body) == {"model", "max_tokens", "messages", "system", "output_config"}
    assert body["output_config"]["format"]["type"] == "json_schema"
    for node in _schema_nodes(body["output_config"]["format"]["schema"]):
        assert not {"minimum", "maximum", "multipleOf", "maxItems"} & set(node)
        assert node.get("minItems", 0) in (0, 1)
        if node["type"] == "object":
            assert node["additionalProperties"] is False
    assert json.dumps(schema.schema) == original


def test_generate_json_keeps_enum_and_describes_removed_limits():
    sent = []
    _sdk_provider(sent).generate_json(
        messages=[LLMMessage(role="user", content="Analyze")], schema=RESPONSE_JSON_SCHEMA
    )

    needs = sent[0]["output_config"]["format"]["schema"]["properties"]["needs"]
    assert needs["description"] == "{minItems: 8, maxItems: 8}"
    assert needs["items"]["properties"]["code"]["enum"] == NEED_CODES
    assert needs["items"]["properties"]["score"]["description"] == "{minimum: 0, maximum: 100}"


def test_generate_json_reads_last_text_block():
    provider = _sdk_provider([], first_text='{"needs": [')
    assert provider.generate_json(
        messages=[LLMMessage(role="user", content="Analyze")], schema=CARD_SCHEMA
    ) == {"ok": True}


def test_generate_text_does_not_send_temperature():
    sent = []
    assert _sdk_provider(sent, text="hi").generate_text(messages=[LLMMessage(role="user", content="Hi")]) == "hi"
    assert set(sent[0]) == {"model", "max_tokens", "messages"}


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal", "schema_enforcement_failed"])
def test_generate_json_rejects_incomplete_response_even_if_it_parses(stop_reason):
    with pytest.raises(RuntimeError, match=stop_reason):
        _sdk_provider([], stop_reason=stop_reason).generate_json(
            messages=[LLMMessage(role="user", content="Analyze")], schema=CARD_SCHEMA
        )


def test_generate_json_raises_when_output_is_not_json():
    with pytest.raises(RuntimeError, match="Anthropic JSON generation failed"):
        _sdk_provider([], text="not json").generate_json(
            messages=[LLMMessage(role="user", content="Analyze")],
            schema=LLMJsonSchema(name="need_analysis", schema={"type": "object"}),
        )


_USER = [LLMMessage(role="user", content="Hi")]


@pytest.mark.parametrize(
    "env, requested, model, expected",
    [
        ("low", None, "claude-sonnet-5-6", "low"),
        ("low", "high", "claude-haiku-5-5", "high"),
        (None, None, "claude-sonnet-5-6", None),
        ("minimal", None, "claude-sonnet-5-6", None),
        ("low", None, "claude-haiku-4-5", None),
        ("low", "low", "claude-haiku-4-5-20251001", None),
    ],
)
def test_effort_is_sent_only_when_model_accepts_it(monkeypatch, env, requested, model, expected):
    if env:
        monkeypatch.setenv("LLM_REASONING_EFFORT", env)
    sent = []
    options = LLMRequestOptions(reasoning_effort=requested)
    provider = _sdk_provider(sent, model=model)
    provider.generate_text(messages=_USER, options=options)
    provider.generate_json(messages=_USER, schema=CARD_SCHEMA, options=options)

    assert sent[0].get("output_config", {}).get("effort") == expected
    assert sent[1]["output_config"].get("effort") == expected
    assert sent[1]["output_config"]["format"]["type"] == "json_schema"


def test_stream_sends_effort_and_yields_text(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "low")
    sent = []
    assert list(_stream_provider(sent).stream_text(messages=_USER)) == ["안녕"]
    assert sent[0]["output_config"] == {"effort": "low"}


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_text_paths_reject_incomplete_response(stop_reason):
    with pytest.raises(RuntimeError, match=stop_reason):
        _sdk_provider([], text="잘린 답", stop_reason=stop_reason).generate_text(messages=_USER)
    with pytest.raises(RuntimeError, match=stop_reason):
        list(_stream_provider([], stop_reason=stop_reason).stream_text(messages=_USER))
