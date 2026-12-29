import logging

import httpx
import openai
import pytest

from app.core.llm import LLMJsonSchema, LLMMessage, LLMRequestOptions
from app.core.llm import openai_provider as op
from app.core.alert_notice import NOTICE_ATTR
from app.core.llm.errors import failure_label, is_provider_down
from app.core.llm.fallback_alerts import REPEAT_ALERT_SEC, FallbackAlerts
from app.core.llm.fallback_provider import (
    COOLDOWN_SEC,
    MAX_TIMEOUTS_IN_ROW,
    PRIMARY_TIME_SHARE,
    FallbackProvider,
    PrimaryCooldown,
)
from app.core.llm.providers import (
    get_backend_provider,
    get_card_provider,
    get_desire_provider,
    get_judge_provider,
    llm_models_summary,
)

MESSAGES = [LLMMessage(role="user", content="hi")]
SCHEMA = LLMJsonSchema(name="s", schema={"type": "object"})
REQUEST = httpx.Request("POST", "https://api.openai.com/v1/responses")


def _status_error(status, code=None):
    cls = {401: openai.AuthenticationError, 403: openai.PermissionDeniedError, 429: openai.RateLimitError}.get(
        status, openai.InternalServerError
    )
    return cls("x", response=httpx.Response(status, request=REQUEST), body={"code": code})


def _wrapped(cause):
    error = RuntimeError("OpenAI request failed")
    error.__cause__ = cause
    return error


QUOTA = _wrapped(_status_error(429, "credit_balance_exhausted"))
TIMEOUT = _wrapped(openai.APITimeoutError(request=REQUEST))


class FakeProvider:
    def __init__(self, *, pieces=("ok",), error=None):
        self.pieces, self.error, self.calls = pieces, error, []

    def stream_text(self, *, messages, options=None):
        self.calls.append(options)
        yield from self.pieces
        if self.error:
            raise self.error

    def generate_text(self, *, messages, options=None):
        return "".join(self.stream_text(messages=messages, options=options))

    def generate_json(self, *, messages, schema, options=None):
        return {"text": self.generate_text(messages=messages, options=options)}


def _pair(primary, fallback=None, clock=lambda: 0.0):
    fallback = fallback or FakeProvider(pieces=("fb",))
    provider = FallbackProvider(
        primary=primary,
        fallback=fallback,
        primary_name="A",
        fallback_name="B",
        cooldown=PrimaryCooldown(clock),
        alerts=FallbackAlerts(clock),
    )
    return provider, fallback


def _notices(caplog):
    return [getattr(r, NOTICE_ATTR) for r in caplog.records if hasattr(r, NOTICE_ATTR)]


CALLS = {
    "stream": lambda p, o=None: "".join(p.stream_text(messages=MESSAGES, options=o)),
    "text": lambda p, o=None: p.generate_text(messages=MESSAGES, options=o),
    "json": lambda p, o=None: p.generate_json(messages=MESSAGES, schema=SCHEMA, options=o)["text"],
}
each_call = pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())


@each_call
def test_primary_success_does_not_call_fallback(call):
    provider, fallback = _pair(FakeProvider())
    assert call(provider) == "ok"
    assert fallback.calls == []


@each_call
def test_primary_failure_uses_fallback_without_primary_model_name(call):
    provider, fallback = _pair(FakeProvider(pieces=(), error=QUOTA))
    options = LLMRequestOptions(model="gpt-judge", max_tokens=7, timeout_sec=3.0, reasoning_effort="low")
    assert call(provider, options) == "fb"
    assert fallback.calls == [LLMRequestOptions(max_tokens=7, timeout_sec=3.0, reasoning_effort="low")]


@pytest.mark.parametrize("call", [CALLS["stream"], CALLS["text"]], ids=["stream", "text"])
def test_empty_primary_reply_uses_fallback(call):
    provider, _ = _pair(FakeProvider(pieces=()))
    assert call(provider) == "fb"


def test_stream_does_not_append_fallback_after_text_was_sent():
    provider, fallback = _pair(FakeProvider(pieces=("half",), error=QUOTA))
    got = []
    with pytest.raises(RuntimeError):
        for piece in provider.stream_text(messages=MESSAGES):
            got.append(piece)
    assert (got, fallback.calls) == (["half"], [])


@each_call
def test_both_failures_keep_primary_error_as_cause(call):
    provider, _ = _pair(FakeProvider(pieces=(), error=QUOTA), FakeProvider(pieces=(), error=ValueError("x")))
    with pytest.raises(RuntimeError) as info:
        call(provider)
    assert info.value.__cause__ is QUOTA


@each_call
def test_primary_is_skipped_during_cooldown_then_tried_again(call):
    now = [0.0]
    primary = FakeProvider(pieces=(), error=QUOTA)
    provider, _ = _pair(primary, clock=lambda: now[0])
    call(provider)
    now[0] = COOLDOWN_SEC - 1
    assert call(provider) == "fb"
    assert len(primary.calls) == 1
    now[0] = COOLDOWN_SEC
    primary.pieces, primary.error = ("back",), None
    assert call(provider) == "back"


@each_call
def test_alerts_only_when_state_changes(call, caplog):
    now = [0.0]
    primary, fallback = FakeProvider(pieces=(), error=QUOTA), FakeProvider(pieces=("fb",))
    provider, _ = _pair(primary, fallback, clock=lambda: now[0])

    def step(seconds=0.0):
        caplog.clear()
        now[0] += seconds
        try:
            call(provider)
        except RuntimeError:
            pass
        return [n.icon for n in _notices(caplog)]

    assert step() == ["🟠"]
    assert step() == []
    assert step(COOLDOWN_SEC) == []  # 다시 시도했지만 여전히 장애
    fallback.pieces, fallback.error = (), ValueError("x")
    assert step() == ["🔴"]
    assert step() == []
    fallback.pieces, fallback.error = ("fb",), None
    assert step() == ["🟠"]
    primary.pieces, primary.error = ("ok",), None
    assert step(COOLDOWN_SEC) == ["🟢"]
    assert step() == []


def test_notice_text_names_companies_and_cause_only(caplog):
    provider, _ = _pair(FakeProvider(pieces=(), error=QUOTA))
    CALLS["text"](provider)
    [notice] = _notices(caplog)
    assert notice.title == "A 실패 → B로 대신 답하는 중"
    assert "크레딧 소진" in notice.text
    assert "OpenAI request failed" not in notice.text


@each_call
def test_single_failure_is_not_reported_as_outage(call, caplog):
    now = [0.0]
    limited = _wrapped(_status_error(429, "rate_limit_exceeded"))
    primary = FakeProvider(pieces=(), error=limited)
    provider, _ = _pair(primary, clock=lambda: now[0])
    call(provider)
    call(provider)
    primary.pieces, primary.error = ("ok",), None
    call(provider)
    assert [n.icon for n in _notices(caplog)] == ["🟡"]
    now[0] = REPEAT_ALERT_SEC
    primary.pieces, primary.error = (), limited
    call(provider)
    assert [n.title for n in _notices(caplog)] == ["A 일부 실패 → B로 1건 답함", "A 일부 실패 → B로 2건 답함"]


@pytest.mark.parametrize("still_down, icons", [(False, ["🔴", "🟢"]), (True, ["🔴", "🔴", "🟢"])])
def test_outage_right_after_both_failed_is_still_reported(caplog, still_down, icons):
    now = [0.0]
    primary = FakeProvider(pieces=(), error=TIMEOUT)
    provider, _ = _pair(primary, FakeProvider(pieces=(), error=ValueError("x")), clock=lambda: now[0])
    for _ in range(MAX_TIMEOUTS_IN_ROW):
        with pytest.raises(RuntimeError):
            CALLS["text"](provider)
    if still_down:
        now[0] = REPEAT_ALERT_SEC
        with pytest.raises(RuntimeError):
            CALLS["text"](provider)
    now[0] += COOLDOWN_SEC
    primary.pieces, primary.error = ("ok",), None
    CALLS["text"](provider)
    assert [n.icon for n in _notices(caplog)] == icons


def test_late_success_of_older_request_is_not_recovery(caplog):
    slow = FakeProvider(pieces=("a", "b"))
    provider, _ = _pair(slow)
    older = provider.stream_text(messages=MESSAGES)
    next(older)
    slow.pieces, slow.error = (), QUOTA
    CALLS["text"](provider)
    slow.error = None
    list(older)
    assert [n.icon for n in _notices(caplog)] == ["🟠"]


def test_empty_fallback_stream_is_a_failure(caplog):
    provider, _ = _pair(FakeProvider(pieces=(), error=QUOTA), FakeProvider(pieces=()))
    with pytest.raises(RuntimeError):
        CALLS["stream"](provider)
    assert [n.icon for n in _notices(caplog)] == ["🔴"]


@pytest.mark.parametrize(
    "error, label",
    [
        (QUOTA, "크레딧 소진"),
        (_wrapped(_status_error(401)), "API 키 오류"),
        (TIMEOUT, "시간 초과"),
        (_wrapped(openai.APIConnectionError(request=REQUEST)), "연결 오류"),
        (_wrapped(_status_error(429, "rate_limit_exceeded")), "요청 한도 초과"),
        (_wrapped(_status_error(503)), "HTTP 503 오류"),
        (RuntimeError("사용자 대화"), "답이 비었거나 형식이 잘못됨"),
    ],
)
def test_failure_label(error, label):
    assert failure_label(error) == label


@pytest.mark.parametrize(
    "error, down",
    [
        (QUOTA, True),
        (_wrapped(_status_error(429, "insufficient_quota")), True),
        (_wrapped(_status_error(401)), True),
        (_wrapped(_status_error(503)), True),
        (_wrapped(openai.APIConnectionError(request=REQUEST)), True),
        (TIMEOUT, False),
        (_wrapped(httpx.ReadTimeout("slow")), False),
        (_wrapped(_status_error(429, "rate_limit_exceeded")), False),
        (_wrapped(_status_error(403)), False),
        (RuntimeError("not valid JSON"), False),
    ],
)
def test_only_provider_wide_failures_start_cooldown(error, down):
    assert is_provider_down(error) is down
    primary = FakeProvider(pieces=(), error=error)
    provider, _ = _pair(primary)
    CALLS["stream"](provider)
    CALLS["stream"](provider)
    assert len(primary.calls) == (1 if down else 2)


@each_call
def test_timeouts_in_a_row_start_cooldown_and_success_resets(call):
    primary = FakeProvider(pieces=(), error=TIMEOUT)
    provider, _ = _pair(primary)
    for _ in range(MAX_TIMEOUTS_IN_ROW - 1):
        call(provider)
    primary.pieces, primary.error = ("ok",), None
    assert call(provider) == "ok"
    primary.pieces, primary.error = (), TIMEOUT
    for _ in range(MAX_TIMEOUTS_IN_ROW + 1):
        call(provider)
    assert len(primary.calls) == 2 * MAX_TIMEOUTS_IN_ROW


@each_call
@pytest.mark.parametrize("error, fallback_share", [(TIMEOUT, 1 - PRIMARY_TIME_SHARE), (QUOTA, 1.0)])
def test_caller_time_limit_is_shared_after_timeout(call, error, fallback_share):
    primary = FakeProvider(pieces=(), error=error)
    provider, fallback = _pair(primary)
    call(provider, LLMRequestOptions(timeout_sec=20.0))
    assert primary.calls[0].timeout_sec == pytest.approx(20 * PRIMARY_TIME_SHARE)
    assert fallback.calls[0].timeout_sec == pytest.approx(20 * fallback_share)


@pytest.fixture
def env(monkeypatch):
    for key in ("LLM_PROVIDER", "LLM_FALLBACK_PROVIDER", "LLM_FALLBACK_MODEL", "LLM_FALLBACK_CHAT_MODEL", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-o")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-a")
    getters = (get_backend_provider, get_judge_provider, get_card_provider, get_desire_provider)
    for getter in getters:
        getter.cache_clear()
    yield monkeypatch
    for getter in getters:
        getter.cache_clear()


def test_fallback_is_off_by_default(env):
    assert isinstance(get_backend_provider(), op.OpenAIProvider)
    assert llm_models_summary().endswith("fallback=off chat_fallback=off")


def test_fallback_is_built_from_env(env):
    env.setenv("LLM_FALLBACK_PROVIDER", "Anthropic")
    env.setenv("LLM_FALLBACK_MODEL", "claude-x")
    env.setenv("LLM_TIMEOUT_SEC", "90")
    provider = get_backend_provider()
    assert isinstance(provider, FallbackProvider)
    assert (provider._fallback._settings.model, provider._primary._fail_fast) == ("claude-x", True)
    assert provider._names == ("OpenAI", "클로드")
    assert provider._primary._settings.timeout_sec == pytest.approx(90 * PRIMARY_TIME_SHARE)
    assert llm_models_summary().endswith("fallback=anthropic/claude-x chat_fallback=anthropic/claude-x")


def test_chat_fallback_model_applies_only_to_noa_replies(env):
    env.setenv("LLM_FALLBACK_PROVIDER", "anthropic")
    env.setenv("LLM_FALLBACK_MODEL", "small")
    env.setenv("LLM_FALLBACK_CHAT_MODEL", "big")
    getters = (get_backend_provider, get_judge_provider, get_card_provider, get_desire_provider)
    assert [g()._fallback._settings.model for g in getters] == ["big", "small", "small", "small"]
    assert llm_models_summary().endswith("fallback=anthropic/small chat_fallback=anthropic/big")


@pytest.mark.parametrize(
    "values",
    [
        {"LLM_FALLBACK_PROVIDER": "gemini", "LLM_FALLBACK_MODEL": "m"},
        {"LLM_FALLBACK_PROVIDER": "openai", "LLM_FALLBACK_MODEL": "m"},
        {"LLM_FALLBACK_PROVIDER": "anthropic"},
        {"LLM_FALLBACK_PROVIDER": "anthropic", "LLM_FALLBACK_MODEL": "m", "ANTHROPIC_API_KEY": ""},
    ],
)
def test_bad_fallback_settings_keep_primary_and_log_error(env, caplog, values):
    for key, value in values.items():
        env.setenv(key, value)
    assert isinstance(get_backend_provider(), op.OpenAIProvider)
    assert [r.levelno for r in caplog.records] == [logging.ERROR]


def _real_openai(monkeypatch, handler, *, fail_fast):
    """진짜 OpenAI SDK에 가짜 서버를 물린다. 요청 수에 SDK 재시도까지 잡힌다."""
    seen = []

    def _handle(request):
        seen.append(request.url.path)
        return handler(request)

    real = openai.OpenAI
    monkeypatch.setattr(
        op, "OpenAI", lambda **kw: real(**kw, http_client=httpx.Client(transport=httpx.MockTransport(_handle)))
    )
    monkeypatch.setattr("openai._base_client.BaseClient._calculate_retry_timeout", lambda *a, **k: 0)
    from app.core.llm_settings import LLMSettings

    settings = LLMSettings("openai", "gpt-6-luna", 0.7, 100, 5.0, "sk-test", "")
    return op.OpenAIProvider(settings=settings, backup_models=("gpt-6-luna", "gpt-b"), fail_fast=fail_fast), seen


def _timeout(request):
    raise httpx.ReadTimeout("slow", request=request)


class _StalledBody(httpx.SyncByteStream):
    def __iter__(self):
        yield b": connected\n\n"
        raise httpx.ReadTimeout("stalled")


def _stalled(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_StalledBody())


def _reply(status, code):
    return lambda request: httpx.Response(status, json={"error": {"message": "x", "type": code, "code": code}})


@each_call
@pytest.mark.parametrize(
    "handler, fail_fast, requests",
    [
        (_timeout, True, 1),
        (_timeout, False, 9),
        (_reply(429, "credit_balance_exhausted"), True, 1),
        (_reply(401, "invalid_api_key"), False, 1),
        (_reply(503, "server_error"), True, 3),
        (_reply(403, "model_not_found"), True, 3),
    ],
    ids=["timeout-fast", "timeout-default", "quota-fast", "auth-default", "5xx-fast", "403-fast"],
)
def test_openai_request_count_before_giving_up(monkeypatch, call, handler, fail_fast, requests):
    provider, seen = _real_openai(monkeypatch, handler, fail_fast=fail_fast)
    with pytest.raises(RuntimeError):
        call(provider)
    assert len(seen) == requests


@pytest.mark.parametrize("call", [CALLS["stream"], CALLS["text"]], ids=["stream", "text"])
def test_stalled_stream_gives_up_after_one_request(monkeypatch, call):
    provider, seen = _real_openai(monkeypatch, _stalled, fail_fast=True)
    with pytest.raises(RuntimeError):
        call(provider)
    assert len(seen) == 1


def test_openai_does_not_append_backup_model_after_text_was_sent(monkeypatch):
    chunk = 'data: {"id":"1","object":"chat.completion.chunk","created":1,"model":"m","choices":[{"index":0,"delta":{"content":"half"}}]}\n\n'
    broken = 'data: {"error":{"message":"x","code":"server_error"}}\n\n'

    def _handler(request):
        if request.url.path.endswith("/responses"):
            return httpx.Response(503, json={"error": {"message": "x"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=chunk + broken)

    provider, seen = _real_openai(monkeypatch, _handler, fail_fast=True)
    got = []
    with pytest.raises(RuntimeError):
        for piece in provider.stream_text(messages=MESSAGES):
            got.append(piece)
    assert (got, len(seen)) == (["half"], 2)
