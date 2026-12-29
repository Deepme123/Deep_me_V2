import logging
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID

import httpx

from app.backend.core.runtime_env import ENV_PROD, ENV_TEST, runtime_env_label
from app.backend.core.safe_exception_detail import safe_exception_detail
from app.core.alert_notice import NOTICE_ATTR, AlertNotice

DISCORD_ERROR_WEBHOOK_URL = os.getenv("DISCORD_ERROR_WEBHOOK_URL", "")
_ERROR_NOTIFY_THROTTLE_SEC = 30

# uvicorn은 요청 처리 중 예외("Exception in ASGI application")를 이 로거에 남기는데,
# 상위 로거 "uvicorn"이 propagate=False라 루트 로거에 닿지 않는다. 그래서 따로 붙인다.
_UVICORN_ERROR_LOGGER = "uvicorn.error"
_URL_LOGGING_LIBRARIES = ("httpx", "httpcore")
# uvicorn은 요청 경로를 쿼리째 남긴다. 웹은 감정대화 WebSocket에 JWT를 쿼리로 붙인다(ws_protocol의 토큰 쿼리 이름).
_REQUEST_LOGGERS = ("uvicorn.error", "uvicorn.access")
_SECRET_QUERY_RE = re.compile(r"([?&](?:token|access_token|auth_token)=)[^&\s\"]*", re.IGNORECASE)


def redact_query_secrets(text: str) -> str:
    """경로·URL 문자열에서 토큰 쿼리 값을 가린다."""
    return _SECRET_QUERY_RE.sub(r"\1<redacted>", text)


class SecretQueryFilter(logging.Filter):
    """uvicorn 요청 로그(`"WebSocket /ws/emotion?…&token=…"`)의 토큰 쿼리 값을 가린다."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_query_secrets(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact_query_secrets(a) if isinstance(a, str) else a for a in record.args)
        return True


def _sensitive_exception_types() -> tuple[type[BaseException], ...]:
    types_: list[type[BaseException]] = []
    try:
        import pydantic

        types_.append(pydantic.ValidationError)  # input_value에 LLM 출력(카드 quote는 사용자 말 인용)
    except ImportError:  # pragma: no cover
        pass
    try:
        from fastapi.exceptions import ValidationException as FastAPIValidationException

        types_.append(FastAPIValidationException)  # 응답 검증 오류의 input에 응답 원문(대화·카드)
    except ImportError:  # pragma: no cover
        pass
    try:
        import sqlalchemy.exc as sa_exc

        types_.append(sa_exc.StatementError)  # [SQL]·[parameters]에 대화 원문
    except ImportError:  # pragma: no cover
        pass
    try:
        import httpx

        types_.append(httpx.HTTPStatusError)  # 요청 URL에 토큰 쿼리
    except ImportError:  # pragma: no cover
        pass
    return tuple(types_)


_SENSITIVE_EXCEPTIONS = _sensitive_exception_types()


def safe_exception_message(exc: BaseException) -> str:
    """로그에 남길 예외 설명. 원문을 싣는 예외는 안전한 부분만, 나머지는 그대로."""
    if isinstance(exc, _SENSITIVE_EXCEPTIONS):
        return safe_exception_detail(exc) or "<내용 생략>"
    return str(exc)


def _has_sensitive_exception(exc: BaseException) -> bool:
    for item in _exception_chain(exc):
        if isinstance(item, _SENSITIVE_EXCEPTIONS):
            return True
        if isinstance(item, BaseExceptionGroup) and any(_has_sensitive_exception(sub) for sub in item.exceptions):
            return True
    return False


def _exception_name(item: BaseException) -> str:
    name = type(item).__qualname__
    module = type(item).__module__
    return name if module in ("builtins", "__main__") else f"{module}.{name}"


def _exception_line(item: BaseException) -> str:
    message = safe_exception_message(item)
    return f"{_exception_name(item)}: {message}" if message else _exception_name(item)


def _group_members(group: BaseExceptionGroup, depth: int = 1) -> list[str]:
    # 하위 예외는 이름과 안전한 설명만 남긴다(하위 traceback은 생략).
    lines: list[str] = []
    for sub in group.exceptions:
        lines.append(f"{'  ' * depth}+ {_exception_line(sub)}\n")
        if isinstance(sub, BaseExceptionGroup):
            lines.extend(_group_members(sub, depth + 1))
    return lines


def safe_format_exception(exc: BaseException) -> str:
    """traceback 형식 그대로, 예외 설명만 [safe_exception_message]로 바꾼다. ExceptionGroup 하위 예외는 이름·설명만 남긴다."""
    parts: list[str] = []
    for i, item in enumerate(_exception_chain(exc)):
        if i:
            parts.append(
                "\nThe above exception was the direct cause of the following exception:\n\n"
                if item.__cause__ is not None
                else "\nDuring handling of the above exception, another exception occurred:\n\n"
            )
        if item.__traceback__ is not None:
            parts.append("Traceback (most recent call last):\n")
            parts.extend(traceback.format_tb(item.__traceback__))
        parts.append(_exception_line(item) + "\n")
        if isinstance(item, BaseExceptionGroup):
            parts.extend(_group_members(item))
    return "".join(parts).rstrip("\n")


class SensitiveExceptionFilter(logging.Filter):
    """로그 줄과 traceback에서 원문을 싣는 예외(검증 오류·SQL 오류·HTTP 상태 오류)의 설명을 가린다.

    traceback은 `exc_text`에 미리 만들어 두면 Formatter가 그대로 쓴다. 다른 핸들러(Discord)는 `exc_info`를 보므로 영향이 없다.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and any(isinstance(a, _SENSITIVE_EXCEPTIONS) for a in record.args):
            record.args = tuple(
                safe_exception_message(a) if isinstance(a, _SENSITIVE_EXCEPTIONS) else a for a in record.args
            )
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None and not record.exc_text and _has_sensitive_exception(exc):
            record.exc_text = safe_format_exception(exc)
        return True


def _attach_filter(target: logging.Logger | logging.Handler, filter_type: type[logging.Filter]) -> None:
    if not any(isinstance(f, filter_type) for f in target.filters):
        target.addFilter(filter_type())


def _attach_request_log_filters() -> None:
    for name in _REQUEST_LOGGERS:
        target = logging.getLogger(name)
        _attach_filter(target, SecretQueryFilter)
        _attach_filter(target, SensitiveExceptionFilter)

# 알림의 호출 경로에는 이 디렉터리(app/) 아래 프레임만 싣는다.
_APP_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_FALLBACK_FRAMES = 3

_KST = timezone(timedelta(hours=9))
_ENV_COLORS = {ENV_PROD: 0xED4245, ENV_TEST: 0x95A5A6}
_OTHER_ENV_COLOR = 0xFEE75C

# Discord embed 한도: title 256, description 4096, field value 1024.
_TITLE_LIMIT = 256
_SUMMARY_LIMIT = 500
_DESCRIPTION_LIMIT = 4096
_FIELD_LIMIT = 1024


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# Discord는 외부 서비스다. 예외 메시지와 로그 인자에는 사용자 대화·LLM 출력이 섞일 수 있으므로
# (pydantic ValidationError의 input_value, SQLAlchemy 오류의 parameters, `%s`로 넣은 예외 등)
# 알림에는 예외 종류·코드 위치·포맷 문자열과, 종류별로 안전한 부분만 고른 예외 설명
# (safe_exception_detail: DB 드라이버 메시지, 네트워크 오류, API 상태 코드 등)만 보낸다. 전체 내용은 서버 로그(stdout, VM journald)에서 본다.
_SAFE_ARG_TYPES = (int, float, bool, type(None), UUID)
_REDACTED = "‹생략›"
# 로그 문장은 포맷 문자열이 상수임을 확인한 곳에서만 싣는다. 앱 코드(app.*)는 테스트(AST)로 고정한다.
# 외부 라이브러리는 런타임 값을 미리 채운 문장을 넘기기도 하므로 싣지 않는다
# (asyncio "Task exception was never retrieved ... exception=ValueError('...')",
# uvicorn.error의 lifespan 실패는 트레이스백 전문을 문장으로 넘김). uvicorn.error는 요청 처리 중 예외 문장만 허용한다.
_TRUSTED_MESSAGE_LOGGER_PREFIX = "app."
_TRUSTED_EXTERNAL_MESSAGES = {
    _UVICORN_ERROR_LOGGER: {"Exception in ASGI application\n"},
}


def _exception_chain(exc: BaseException) -> list[BaseException]:
    """원인 예외부터 마지막 예외 순. traceback 모듈과 같은 규칙(__cause__, 숨기지 않은 __context__)."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return chain[::-1]


def _is_app_frame(filename: str) -> bool:
    return os.path.abspath(filename).startswith(_APP_ROOT + os.sep)


def _format_frame(frame: traceback.FrameSummary) -> str:
    path = frame.filename
    path = os.path.relpath(path, os.path.dirname(_APP_ROOT)) if _is_app_frame(path) else os.path.basename(path)
    text = f"{path}:{frame.lineno} in {frame.name}"
    return f"{text}\n  {frame.line}" if frame.line else text


def _call_path(exc: BaseException) -> str:
    """알림용 호출 경로. 예외마다 앱 코드(app/) 프레임만 바깥→안쪽 순으로 싣고, 앱 프레임이 없으면
    마지막 몇 프레임을 싣는다. 마지막 예외를 먼저 두고 원인 예외는 구분선 아래에 둔다.
    라이브러리 프레임 전체와 예외 메시지는 서버 로그(stdout, VM journald)에서 본다."""
    chain = _exception_chain(exc)[::-1]
    blocks = []
    for index, item in enumerate(chain):
        frames = traceback.StackSummary.extract(traceback.walk_tb(item.__traceback__))
        shown = [f for f in frames if _is_app_frame(f.filename)] or list(frames)[-_FALLBACK_FRAMES:]
        lines = [_format_frame(f) for f in shown]
        if index > 0:
            label = "원인" if chain[index - 1].__cause__ is item else "처리 중이던 예외"
            lines.insert(0, f"── {label}: {_describe(item)}")
        if lines:
            blocks.append("\n".join(lines))
    return "\n".join(blocks)


def _safe_message(record: logging.LogRecord) -> str:
    """포맷 문자열에 안전한 인자(숫자·UUID 등)만 채운다. 문자열 인자는 생략 표시로 바꾼다."""
    if not record.name.startswith(_TRUSTED_MESSAGE_LOGGER_PREFIX):
        allowed = _TRUSTED_EXTERNAL_MESSAGES.get(record.name, set())
        return record.msg if isinstance(record.msg, str) and record.msg in allowed and not record.args else _REDACTED
    if not isinstance(record.msg, str):
        return type(record.msg).__name__
    args = record.args
    if not args:
        return record.msg
    if isinstance(args, dict):
        # dict 인자(키 지정 포맷이나 logger.error("bad %s", some_dict))는 키에 LLM 출력이 섞일 수 있어
        # 채우지 않고 포맷 문자열만 보낸다.
        return record.msg
    safe = tuple(a if isinstance(a, _SAFE_ARG_TYPES) else _REDACTED for a in args)
    try:
        return record.msg % safe
    except Exception:
        return record.msg


def _describe(exc: BaseException) -> str:
    detail = safe_exception_detail(exc)
    return f"{type(exc).__qualname__}: {detail}" if detail else type(exc).__qualname__


def _nearest_cause_with_detail(exc: BaseException) -> BaseException | None:
    """마지막 예외부터 원인 쪽으로 거슬러 가며, 안전한 설명이 있는 첫 원인 예외."""
    for item in reversed(_exception_chain(exc)[:-1]):
        if safe_exception_detail(item):
            return item
    return None


def _exception_location(exc: BaseException) -> str:
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{os.path.basename(last.filename)}:{last.lineno} in {last.name}"


def throttle_key(record: logging.LogRecord) -> str:
    # record.msg(치환 전 포맷 문자열)로 키를 잡아서 session_id 같은 가변 값 때문에 매번 다른
    # 키로 취급돼 throttle이 무력화되는 걸 막는다. uvicorn.error처럼 메시지가 모두 같은 로그에서
    # 서로 다른 예외가 하나로 묶이지 않게 예외 종류도 넣는다.
    exc_info = record.exc_info
    exc_name = exc_info[0].__name__ if exc_info and exc_info[0] is not None else ""
    return f"{record.name}:{record.levelname}:{record.msg}:{exc_name}"


def _kst(created: float) -> str:
    return datetime.fromtimestamp(created, tz=_KST).strftime("%Y-%m-%d %H:%M:%S KST")


def build_error_payload(record: logging.LogRecord, env: str) -> dict[str, Any]:
    """ERROR 로그 하나를 Discord 웹훅 embed로 만든다. 예외 메시지·문자열 인자는 안전한 부분만 싣는다."""
    exc = record.exc_info[1] if record.exc_info and record.exc_info[1] is not None else None
    message = _safe_message(record).strip()
    exc_name = type(exc).__name__ if exc is not None else None

    title = f"🔴 [{env}] {exc_name or record.levelname} — {record.name}"
    if exc is not None:
        location = _exception_location(exc)
        summary = f"{exc_name}" + (f" @ {location}" if location else "")
        detail = safe_exception_detail(exc)
        cause = None if detail else _nearest_cause_with_detail(exc)
        if detail:
            summary += f": {detail}"
        elif cause is not None:
            summary += f" ← 원인: {_describe(cause)}"
    else:
        summary = message
    # 본문 안의 ```가 코드 블록을 열거나 닫지 않게 바꾼다(길이는 같음).
    summary = _truncate(summary, _SUMMARY_LIMIT).replace("```", "ʼʼʼ")

    description = f"**{summary}**"
    if exc is not None:
        fence_overhead = len("\n```\n\n```")
        budget = _DESCRIPTION_LIMIT - len(description) - fence_overhead
        call_path = _call_path(exc)
        if call_path:
            call_path = _truncate(call_path, budget).replace("```", "ʼʼʼ")
            description += f"\n```\n{call_path}\n```"

    fields = [
        {
            "name": "발생 시각",
            "value": _kst(record.created),
            "inline": True,
        },
        {"name": "로거", "value": _truncate(record.name, _FIELD_LIMIT), "inline": True},
    ]
    # 예외가 있으면 본문 첫 줄이 예외 요약이므로, 로그 메시지는 필드로 따로 보여 준다.
    if exc is not None and message and message != _REDACTED:
        fields.append({"name": "로그", "value": _truncate(message, _FIELD_LIMIT), "inline": False})

    return {"embeds": [{
        "title": _truncate(title, _TITLE_LIMIT),
        "description": description,
        "color": _ENV_COLORS.get(env, _OTHER_ENV_COLOR),
        "fields": fields,
    }]}


def build_notice_payload(notice: AlertNotice, created: float, env: str) -> dict[str, Any]:
    return {"embeds": [{
        "title": _truncate(f"{notice.icon} [{env}] {notice.title}", _TITLE_LIMIT),
        "description": notice.text,
        "color": _ENV_COLORS.get(env, _OTHER_ENV_COLOR),
        "fields": [{"name": "발생 시각", "value": _kst(created), "inline": True}],
    }]}


class DiscordErrorHandler(logging.Handler):
    """ERROR 이상 로그와 AlertNotice가 붙은 로그를 Discord 웹훅으로 전송.

    동일 키(throttle_key)는 _ERROR_NOTIFY_THROTTLE_SEC 동안 한 번만 보내서
    장애 폭주 시 같은 에러로 채널이 도배되는 것을 막음. 전송은 백그라운드
    스레드에서 처리해 요청 처리 흐름을 막지 않고, 전송 실패도 앱에 영향을
    주지 않도록 절대 예외를 올리지 않음.
    """

    def __init__(self, webhook_url: str, throttle_sec: int = _ERROR_NOTIFY_THROTTLE_SEC):
        super().__init__(level=logging.WARNING)
        self._webhook_url = webhook_url
        self._throttle_sec = throttle_sec
        self._last_sent: dict[str, float] = {}
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        notice = getattr(record, NOTICE_ATTR, None)
        if notice is not None:
            # 보내는 쪽이 상태가 바뀔 때만 붙이므로 여기서 더 거르지 않는다.
            self._send(lambda: build_notice_payload(notice, record.created, runtime_env_label()))
            return
        if record.levelno < logging.ERROR:
            return
        try:
            key = throttle_key(record)
        except Exception:
            return
        now = time.monotonic()
        with self._lock:
            last = self._last_sent.get(key)
            if last is not None and now - last < self._throttle_sec:
                return
            self._last_sent[key] = now

        self._send(lambda: build_error_payload(record, runtime_env_label()))

    def _send(self, build: Callable[[], dict[str, Any]]) -> None:
        try:
            payload = build()
        except Exception:
            return

        try:
            threading.Thread(target=self._post, args=(payload,), daemon=True).start()
        except Exception:
            # 인터프리터 종료 중이거나 스레드를 더 만들 수 없을 때. 알림만 포기한다.
            return

    def _post(self, payload: dict[str, Any]) -> None:
        try:
            with httpx.Client(timeout=10) as client:
                res = client.post(self._webhook_url, json=payload)
            if res.status_code >= 300:
                # logger로 남기면 이 핸들러로 다시 들어오므로 stderr에 직접 쓴다.
                print(f"Discord error alert rejected: {res.status_code} {res.text[:300]}", file=sys.stderr)
        except Exception:
            pass


def setup_logging(level: int = logging.INFO) -> None:
    # 루트 핸들러 유무와 상관없이 건다. uvicorn 로거는 자기 핸들러로 바로 쓰기 때문이다.
    _attach_request_log_filters()
    logger = logging.getLogger()
    if logger.handlers:
        return  # 중복 설정 방지
    logger.setLevel(level)
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s - %(message)s"
    ))
    # 앱 로거는 여러 개라 루트 출력 핸들러에 건다. 전파돼 오는 레코드는 로거 필터를 거치지 않는다.
    _attach_filter(h, SensitiveExceptionFilter)
    logger.addHandler(h)
    # httpx는 INFO로 모든 요청 URL을 남긴다("HTTP Request: POST <url>"). Discord 웹훅 토큰,
    # Google tokeninfo의 id_token·access_token이 URL에 들어 있으므로 WARNING 이상만 남긴다.
    for name in _URL_LOGGING_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)

    if DISCORD_ERROR_WEBHOOK_URL:
        discord_handler = DiscordErrorHandler(DISCORD_ERROR_WEBHOOK_URL)
        logger.addHandler(discord_handler)
        # 같은 핸들러 인스턴스를 붙여, 실행 설정에 따라 uvicorn.error가 루트까지 전파돼도
        # 같은 레코드는 throttle 키가 같아 한 번만 나간다.
        logging.getLogger(_UVICORN_ERROR_LOGGER).addHandler(discord_handler)
