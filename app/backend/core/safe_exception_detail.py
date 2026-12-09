"""외부 알림(Discord)에 실어도 되는 예외 설명.

예외 메시지에는 사용자 대화·LLM 출력이 섞일 수 있다. SQLAlchemy 오류는 연결이 끊긴 경우에도
SQL문과 파라미터(사용자 입력)를 붙이고, pydantic ValidationError는 input_value(LLM 출력)를 싣고,
httpx.HTTPStatusError는 URL(Google 토큰 쿼리 포함)을 싣는다. 그래서 예외 종류마다 안전한 부분만
골라 낸다. 여기 없는 예외는 None(메시지를 싣지 않음)이다.
"""

from __future__ import annotations

import re
import socket
from typing import Any, Callable

_DETAIL_LIMIT = 300
_MAX_VALIDATION_ERRORS = 5
_API_CODE_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0].strip() if text and text.strip() else ""


def _sqlalchemy_db_error(exc: Any) -> str | None:
    # SQL문·파라미터를 붙이기 전의 드라이버 메시지만 쓴다.
    orig = getattr(exc, "orig", None)
    return _first_line(str(orig)) if orig is not None else None


def _plain_message(exc: BaseException) -> str:
    return _first_line(str(exc))


def _os_error(exc: OSError) -> str | None:
    # str(exc)는 filename이나 직접 넣은 문장까지 담으므로, 운영체제가 정한 errno·strerror만 쓴다.
    if exc.errno is None or not exc.strerror:
        return None
    return f"[Errno {exc.errno}] {exc.strerror}"


def _api_status(exc: Any) -> str:
    status = getattr(exc, "status_code", None)
    code = getattr(exc, "code", None)
    if code is None:
        body = getattr(exc, "body", None)
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("type") if isinstance(error, dict) else None
    # 코드는 API가 정한 식별자다. 문자열 길이·문자를 제한해 다른 내용이 끼지 않게 한다.
    code_text = code if isinstance(code, str) and _API_CODE_PATTERN.fullmatch(code) else ""
    return f"HTTP {status} {code_text}".strip()


def _model_field_names() -> set[str]:
    """코드에 정의된 pydantic 모델들의 필드 이름. loc에서 이 이름만 남기고 dict 키(LLM 출력일 수 있음)는 가린다."""
    import pydantic

    names: set[str] = set()
    stack = list(pydantic.BaseModel.__subclasses__())
    seen: set[type] = set()
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        names.update(getattr(cls, "model_fields", {}).keys())
        stack.extend(cls.__subclasses__())
    return names


def _validation_errors(exc: Any) -> str:
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    return _summarize_errors(errors, exc.error_count())


def _fastapi_validation_errors(exc: Any) -> str:
    # FastAPI 검증 오류(응답·요청)는 pydantic ValidationError가 아니고, errors()에 input(응답 원문)이 실린다.
    errors = list(exc.errors())
    return _summarize_errors(errors, len(errors))


def _summarize_errors(errors: list[Any], count: int) -> str:
    field_names = _model_field_names()
    parts = []
    for err in errors[:_MAX_VALIDATION_ERRORS]:
        # loc의 문자열 중 dict 키는 LLM 출력일 수 있어, 스키마 필드 이름 모양(ASCII 식별자)만 남긴다.
        loc_parts = [
            str(p) if isinstance(p, int) or (isinstance(p, str) and p in field_names) else "?"
            for p in err.get("loc", ())
        ]
        if err.get("type") == "extra_forbidden" and loc_parts:
            loc_parts[-1] = "?"  # 스키마에 없는 키 — LLM이 만든 이름이다
        loc = ".".join(loc_parts)
        parts.append(f"{loc or '?'} ({err.get('type', '?')})")
    return f"{count} errors: " + ", ".join(parts)


def _api_connection_error(exc: Any) -> str:
    # 메시지는 호출하는 쪽이 넣을 수 있으므로 종류만 고정 문장으로 쓴다(원인 httpx 오류는 체인에 따로 보인다).
    return "timeout" if "Timeout" in type(exc).__name__ else "connection error"


def _http_status_error(exc: Any) -> str:
    response = getattr(exc, "response", None)
    return f"HTTP {getattr(response, 'status_code', '?')}"


def _build_rules() -> list[tuple[type[BaseException], Callable[[Any], str | None]]]:
    rules: list[tuple[type[BaseException], Callable[[Any], str | None]]] = []
    try:
        import sqlalchemy.exc as sa_exc

        rules += [
            (sa_exc.OperationalError, _sqlalchemy_db_error),
            (sa_exc.InterfaceError, _sqlalchemy_db_error),
            (sa_exc.TimeoutError, _plain_message),  # 연결 풀 고갈 — 메시지가 고정 문장
        ]
    except ImportError:  # pragma: no cover
        pass
    try:
        import pydantic

        rules.append((pydantic.ValidationError, _validation_errors))
    except ImportError:  # pragma: no cover
        pass
    try:
        from fastapi.exceptions import ValidationException as FastAPIValidationException

        rules.append((FastAPIValidationException, _fastapi_validation_errors))
    except ImportError:  # pragma: no cover
        pass
    try:
        import httpx

        rules += [
            (httpx.HTTPStatusError, _http_status_error),
            (httpx.TimeoutException, _plain_message),
            (httpx.NetworkError, _plain_message),
        ]
    except ImportError:  # pragma: no cover
        pass
    for module_name in ("openai", "anthropic"):
        try:
            module = __import__(module_name)
        except ImportError:  # pragma: no cover
            continue
        rules += [
            (module.APIStatusError, _api_status),
            (module.APIConnectionError, _api_connection_error),
        ]
    rules += [
        (ConnectionError, _os_error),
        (TimeoutError, _os_error),
        (socket.gaierror, _os_error),
    ]
    return rules


_RULES = _build_rules()


def safe_exception_detail(exc: BaseException) -> str | None:
    """알림에 실어도 되는 설명. 규칙이 없는 예외나 설명을 만들 수 없으면 None."""
    for exc_type, extract in _RULES:
        if isinstance(exc, exc_type):
            try:
                detail = extract(exc)
            except Exception:
                return None
            if not detail:
                return None
            return detail if len(detail) <= _DETAIL_LIMIT else detail[: _DETAIL_LIMIT - 1] + "…"
    return None
