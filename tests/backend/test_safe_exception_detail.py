import json
import logging
import sys

import anthropic
import httpx
import openai
import pydantic
import pytest
from sqlalchemy import exc as sa_exc

from app.backend.core import logging_config
from app.backend.core.safe_exception_detail import safe_exception_detail

SECRET = "오늘 엄마랑 크게 싸웠어"  # 사용자 대화로 가정한 문장. 어떤 예외로도 알림에 실리면 안 된다.


class _DriverError(Exception):
    pass


def _db_error(cls=sa_exc.OperationalError, driver_msg="server closed the connection unexpectedly"):
    return cls(
        "INSERT INTO emotionstep (user_input) VALUES (%(u)s)",
        {"u": SECRET},
        _DriverError(driver_msg + "\n\tThis probably means the server terminated abnormally"),
    )


class _Card(pydantic.BaseModel):
    summary: str
    scores: dict[str, int]


def _validation_error():
    try:
        _Card.model_validate({"summary": {"text": SECRET}, "scores": {SECRET: "high"}})
    except pydantic.ValidationError as e:
        return e
    raise AssertionError("expected ValidationError")


def _openai_status_error():
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    body = {"message": f"Rate limit reached; your prompt: {SECRET}", "type": "requests", "code": "rate_limit_exceeded"}
    return openai.RateLimitError(f"Error code: 429 - {body}", response=httpx.Response(429, request=request), body=body)


def _anthropic_status_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    body = {"type": "error", "error": {"type": "overloaded_error", "message": SECRET}}
    return anthropic.APIStatusError(SECRET, response=httpx.Response(529, request=request), body=body)


def _http_status_error():
    request = httpx.Request("GET", f"https://oauth2.googleapis.com/tokeninfo?id_token={SECRET}")
    response = httpx.Response(503, request=request)
    return httpx.HTTPStatusError(f"Server error '503' for url '{request.url}'", request=request, response=response)


# (예외, 알림에 나와야 하는 설명). 설명은 장애 원인을 알 수 있을 만큼은 남아야 한다.
CASES = [
    pytest.param(_db_error(), "server closed the connection unexpectedly", id="db-operational"),
    pytest.param(
        _db_error(sa_exc.InterfaceError, "connection already closed"), "connection already closed", id="db-interface"
    ),
    pytest.param(
        sa_exc.TimeoutError("QueuePool limit of size 5 overflow 10 reached, connection timed out, timeout 30.00"),
        "QueuePool limit of size 5 overflow 10 reached, connection timed out, timeout 30.00",
        id="db-pool",
    ),
    pytest.param(_validation_error(), "2 errors: summary (string_type), scores.? (int_parsing)", id="pydantic"),
    pytest.param(_openai_status_error(), "HTTP 429 rate_limit_exceeded", id="openai-status"),
    pytest.param(_anthropic_status_error(), "HTTP 529 overloaded_error", id="anthropic-status"),
    pytest.param(openai.APIConnectionError(request=httpx.Request("POST", "https://x")), "connection error", id="openai-conn"),
    pytest.param(openai.APITimeoutError(request=httpx.Request("POST", "https://x")), "timeout", id="openai-timeout"),
    pytest.param(_http_status_error(), "HTTP 503", id="httpx-status"),
    pytest.param(httpx.ConnectError("All connection attempts failed"), "All connection attempts failed", id="httpx-connect"),
    pytest.param(httpx.ReadTimeout("timed out"), "timed out", id="httpx-timeout"),
    pytest.param(ConnectionRefusedError(111, "Connection refused"), "[Errno 111] Connection refused", id="os-conn"),
]


@pytest.mark.parametrize("exc, expected", CASES)
def test_safe_detail_keeps_cause_and_drops_user_text(exc, expected):
    detail = safe_exception_detail(exc)

    assert detail == expected
    assert SECRET not in detail


class _StrictCard(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid")
    summary: str


def _extra_key_error():
    try:
        _StrictCard.model_validate({"summary": "ok", "i_hate_my_mom": 1})
    except pydantic.ValidationError as e:
        return e
    raise AssertionError("expected ValidationError")


def _ascii_dict_key_error():
    try:
        _Card.model_validate({"summary": "ok", "scores": {"i_hate_my_mom": "high"}})
    except pydantic.ValidationError as e:
        return e
    raise AssertionError("expected ValidationError")


def _openai_error_with_code(code):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    return openai.BadRequestError("x", response=httpx.Response(400, request=request), body={"code": code})


@pytest.mark.parametrize(
    "exc, expected",
    [
        pytest.param(_extra_key_error(), "1 errors: ? (extra_forbidden)", id="pydantic-extra-key"),
        pytest.param(_openai_error_with_code("hello world mom fight"), "HTTP 400", id="openai-code-with-spaces"),
        pytest.param(_ascii_dict_key_error(), "1 errors: scores.? (int_parsing)", id="pydantic-ascii-dict-key"),
        pytest.param(
            openai.APIConnectionError(message="failed for i_hate_my_mom", request=httpx.Request("POST", "https://x")),
            "connection error",
            id="openai-conn-custom-message",
        ),
        pytest.param(ConnectionRefusedError(111, "Connection refused", "i_hate_my_mom"), "[Errno 111] Connection refused", id="os-filename"),
    ],
)
def test_safe_detail_drops_llm_or_runtime_names(exc, expected):
    assert safe_exception_detail(exc) == expected


@pytest.mark.parametrize(
    "exc",
    [ValueError(SECRET), RuntimeError(SECRET), KeyError(SECRET), Exception(SECRET), TimeoutError(SECRET), ConnectionError(SECRET)],
)
def test_unknown_exception_types_have_no_detail(exc):
    assert safe_exception_detail(exc) is None


def _record_for(exc: BaseException) -> logging.LogRecord:
    try:
        raise exc
    except BaseException:
        exc_info = sys.exc_info()
    return logging.LogRecord("app.test", logging.ERROR, __file__, 1, "failed", (), exc_info)


@pytest.mark.parametrize("exc, expected", CASES)
def test_payload_never_contains_user_text_for_any_rule(exc, expected):
    text = json.dumps(logging_config.build_error_payload(_record_for(exc), "운영 서버"), ensure_ascii=False)

    assert SECRET not in text
    assert expected in text


def test_payload_summary_shows_nearest_cause_detail():
    # openai_provider가 SDK 오류를 RuntimeError로 감싸는 모양.
    try:
        try:
            raise _openai_status_error()
        except openai.RateLimitError as inner:
            raise RuntimeError(f"OpenAI text streaming failed; last={inner}") from inner
    except RuntimeError:
        exc_info = sys.exc_info()
    record = logging.LogRecord("app.test", logging.ERROR, __file__, 1, "failed", (), exc_info)

    embed = logging_config.build_error_payload(record, "운영 서버")["embeds"][0]
    summary = embed["description"].split("\n", 1)[0]

    assert summary.startswith("**RuntimeError @ test_safe_exception_detail.py:")
    assert summary.endswith(" ← 원인: RateLimitError: HTTP 429 rate_limit_exceeded**")
    assert SECRET not in json.dumps(embed, ensure_ascii=False)
