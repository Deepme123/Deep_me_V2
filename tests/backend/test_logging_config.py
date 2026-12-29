import importlib
import logging
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

logging_config = importlib.import_module("app.backend.core.logging_config")


class _SyncThread:
    """threading.Thread 대역 — emit()이 백그라운드 스레드로 _post를 실행하므로,
    스레드 완료를 기다리지 않고 sent 리스트를 검사하면 실행 환경(CPU 부하 등)에 따라
    레이스 컨디션으로 flaky해진다. start()에서 target을 동기 실행해 이를 제거한다."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self) -> None:
        self._target(*self._args, **self._kwargs)


def _use_sync_thread(monkeypatch) -> None:
    fake_threading = types.SimpleNamespace(Thread=_SyncThread, Lock=threading.Lock)
    monkeypatch.setattr(logging_config, "threading", fake_threading)


def _record(msg: str, args: tuple = (), name: str = "app.test") -> logging.LogRecord:
    return logging.LogRecord(
        name=name,
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )


def test_emit_sends_once_per_throttle_window(monkeypatch):
    _use_sync_thread(monkeypatch)
    sent = []
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook", throttle_sec=60)
    monkeypatch.setattr(handler, "_post", lambda message: sent.append(message))

    handler.emit(_record("failed | session_id=%s", ("aaa",)))
    handler.emit(_record("failed | session_id=%s", ("bbb",)))

    assert len(sent) == 1


def test_emit_sends_first_message_even_when_monotonic_clock_is_near_zero(monkeypatch):
    # 컨테이너가 막 시작된 직후에는 time.monotonic()이 throttle_sec보다 작은 값을
    # 반환할 수 있다. 이때 "처음 보는 키"가 0.0 sentinel과 혼동되어 첫 메시지부터
    # 조용히 씹히면 안 된다.
    _use_sync_thread(monkeypatch)
    monkeypatch.setattr(logging_config.time, "monotonic", lambda: 2.0)
    sent = []
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook", throttle_sec=60)
    monkeypatch.setattr(handler, "_post", lambda message: sent.append(message))

    handler.emit(_record("failed"))

    assert len(sent) == 1


def test_emit_allows_again_after_throttle_window(monkeypatch):
    _use_sync_thread(monkeypatch)
    sent = []
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook", throttle_sec=0)
    monkeypatch.setattr(handler, "_post", lambda message: sent.append(message))

    handler.emit(_record("failed"))
    time.sleep(0.01)
    handler.emit(_record("failed"))

    assert len(sent) == 2


def test_post_swallows_network_errors(monkeypatch):
    class _BoomClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def post(self, *args, **kwargs):
            raise RuntimeError("network down")

    monkeypatch.setattr(logging_config.httpx, "Client", lambda *a, **k: _BoomClient())
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook")

    handler._post("boom")  # 예외가 올라오면 테스트 실패


def _exc_record(exc: BaseException, msg: str = "boom", name: str = "app.test") -> logging.LogRecord:
    try:
        raise exc
    except BaseException:
        exc_info = sys.exc_info()
    return logging.LogRecord(
        name=name, level=logging.ERROR, pathname=__file__, lineno=1, msg=msg, args=(), exc_info=exc_info,
    )


def _raise_chained():
    # 앞쪽 원인 예외가 길어 전체 트레이스백이 embed 한도를 넘게 만든다(재귀 프레임은 파이썬이 접어서 길어지지 않음).
    try:
        raise RuntimeError("pool checkout " + "x" * 6000)
    except RuntimeError as inner:
        raise ConnectionRefusedError(111, "Connection refused") from inner


def _embed(record, env="운영 서버"):
    return logging_config.build_error_payload(record, env)["embeds"][0]


def test_payload_title_shows_env_exception_and_logger():
    embed = _embed(_exc_record(ValueError("bad"), name="apscheduler.executors.default"), env="테스트 서버")

    assert embed["title"] == "🔴 [테스트 서버] ValueError — apscheduler.executors.default"
    assert embed["description"].startswith("**ValueError @ test_logging_config.py:")
    assert "_exc_record" in embed["description"].split("\n", 1)[0]


def test_payload_colors_differ_by_env():
    record = _record("failed")
    colors = {env: _embed(record, env)["color"] for env in ("운영 서버", "테스트 서버", "local")}

    assert len(set(colors.values())) == 3


def _call_path_block(embed) -> str:
    return embed["description"].split("\n```\n", 1)[1].removesuffix("\n```")


def _record_from_raise(fn) -> logging.LogRecord:
    try:
        fn()
    except BaseException:
        exc_info = sys.exc_info()
    return logging.LogRecord("app.test", logging.ERROR, __file__, 1, "boom", (), exc_info)


def _parse_bad_json():
    import json

    json.loads("{not json")  # json 패키지 안에서 실패해 라이브러리 프레임이 생긴다


def test_call_path_keeps_only_app_frames_without_traceback_header(monkeypatch):
    # 이 테스트 디렉터리를 앱 코드로 보게 하고, 라이브러리(json) 프레임이 빠지는지와 경로 표시를 본다.
    monkeypatch.setattr(logging_config, "_APP_ROOT", str(Path(__file__).resolve().parent))

    block = _call_path_block(_embed(_record_from_raise(_parse_bad_json)))

    assert "Traceback (most recent call last)" not in block
    assert "decoder.py" not in block
    lines = block.split("\n")
    assert lines[0].startswith("backend/test_logging_config.py:") and lines[0].endswith(" in _record_from_raise")
    assert lines[2].startswith("backend/test_logging_config.py:") and lines[2].endswith(" in _parse_bad_json")
    assert lines[3] == '  json.loads("{not json")  # json 패키지 안에서 실패해 라이브러리 프레임이 생긴다'


def test_call_path_falls_back_to_last_frames_without_app_frames():
    # 기본 _APP_ROOT(app/) 밖인 테스트·json 프레임뿐이면 마지막 몇 프레임을 그대로 싣는다.
    block = _call_path_block(_embed(_record_from_raise(_parse_bad_json)))

    frame_lines = [line for line in block.split("\n") if not line.startswith("  ")]
    assert len(frame_lines) == logging_config._FALLBACK_FRAMES
    assert frame_lines[-1].startswith("decoder.py:")


def test_call_path_puts_last_exception_first_and_separates_causes():
    record = _record_from_raise(_raise_chained)

    block = _call_path_block(_embed(record))

    raise_line = "raise ConnectionRefusedError(111, \"Connection refused\") from inner"
    cause_line = "── 원인: RuntimeError"
    assert cause_line in block.split("\n")
    assert block.index(raise_line) < block.index(cause_line)
    assert "x" * 100 not in block  # 원인 RuntimeError의 메시지는 싣지 않는다


def test_call_path_labels_implicit_context():
    def _raise_during_handling():
        try:
            raise KeyError("k")
        except KeyError:
            raise ValueError("v")

    block = _call_path_block(_embed(_record_from_raise(_raise_during_handling)))

    assert "── 처리 중이던 예외: KeyError" in block.split("\n")


def test_payload_cuts_long_call_path_to_description_limit(monkeypatch):
    monkeypatch.setattr(logging_config, "_DESCRIPTION_LIMIT", 200)

    embed = _embed(_record_from_raise(_raise_chained))

    assert len(embed["description"]) <= 200
    assert embed["description"].endswith("…\n```")
    # 마지막 예외 쪽(앞)을 남기고 원인 쪽(뒤)을 자른다.
    assert "in _record_from_raise" in embed["description"]
    assert "── 원인" not in embed["description"]


def test_payload_without_exception_uses_message_as_summary():
    embed = _embed(_record("task recommend failed | %s", ("timeout",)))

    assert embed["title"] == "🔴 [운영 서버] ERROR — app.test"
    assert embed["description"] == "**task recommend failed | ‹생략›**"
    assert [f["name"] for f in embed["fields"]] == ["발생 시각", "로거"]


def test_payload_shows_log_message_field_when_exception_present():
    embed = _embed(_exc_record(RuntimeError("x"), msg="Exception in ASGI application\n"))

    assert {"name": "로그", "value": "Exception in ASGI application", "inline": False} in embed["fields"]


def test_payload_time_is_kst():
    record = _record("failed")
    record.created = 0  # 1970-01-01 00:00:00 UTC

    time_field = _embed(record)["fields"][0]

    assert time_field["value"] == "1970-01-01 09:00:00 KST"


def test_throttle_key_separates_exception_types_with_same_message():
    a = _exc_record(ValueError("a"), msg="Exception in ASGI application")
    b = _exc_record(KeyError("b"), msg="Exception in ASGI application")
    c = _exc_record(ValueError("c"), msg="Exception in ASGI application")

    assert logging_config.throttle_key(a) != logging_config.throttle_key(b)
    assert logging_config.throttle_key(a) == logging_config.throttle_key(c)


def test_emit_sends_different_exceptions_from_same_logger_separately(monkeypatch):
    _use_sync_thread(monkeypatch)
    sent = []
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook", throttle_sec=60)
    monkeypatch.setattr(handler, "_post", lambda payload: sent.append(payload))

    handler.emit(_exc_record(ValueError("a"), msg="Exception in ASGI application", name="uvicorn.error"))
    handler.emit(_exc_record(KeyError("b"), msg="Exception in ASGI application", name="uvicorn.error"))

    assert len(sent) == 2


def test_emit_posts_payload_with_runtime_env(monkeypatch):
    _use_sync_thread(monkeypatch)
    monkeypatch.setenv("DEPLOY_ENV", "test")
    sent = []
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook")
    monkeypatch.setattr(handler, "_post", lambda payload: sent.append(payload))

    handler.emit(_record("failed"))

    assert sent[0]["embeds"][0]["title"].startswith("🔴 [테스트 서버] ")


def test_warning_is_sent_only_with_notice(monkeypatch):
    _use_sync_thread(monkeypatch)
    monkeypatch.setenv("DEPLOY_ENV", "prod")
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "handlers", [])
    monkeypatch.setattr(logging_config, "DISCORD_ERROR_WEBHOOK_URL", "http://example.invalid/webhook")
    sent = []
    monkeypatch.setattr(logging_config.DiscordErrorHandler, "_post", lambda self, payload: sent.append(payload))
    logging_config.setup_logging()
    log = logging.getLogger("app.test")

    log.warning("ordinary")
    for title in ("첫 알림", "둘째 알림"):
        notice = logging_config.AlertNotice("🟠", title, "원인: 크레딧 소진")
        log.warning("notice", extra={logging_config.NOTICE_ATTR: notice})

    embeds = [p["embeds"][0] for p in sent]
    assert [e["title"] for e in embeds] == ["🟠 [운영 서버] 첫 알림", "🟠 [운영 서버] 둘째 알림"]
    assert embeds[0]["description"] == "원인: 크레딧 소진"


def test_setup_logging_attaches_handler_to_uvicorn_error(monkeypatch):
    # uvicorn 기본 설정은 상위 "uvicorn"이 propagate=False라, 루트 핸들러만으로는 요청 처리 중 예외가 안 잡힌다.
    # dictConfig는 다른 로거·핸들러까지 바꾸므로 쓰지 않고, 그 조건(propagate=False)만 재현한다.
    root = logging.getLogger()
    uv = logging.getLogger("uvicorn")
    uv_error = logging.getLogger("uvicorn.error")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(uv, "propagate", False)
    monkeypatch.setattr(uv, "handlers", [])
    monkeypatch.setattr(uv_error, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(logging_config, "DISCORD_ERROR_WEBHOOK_URL", "http://example.invalid/webhook")
    _use_sync_thread(monkeypatch)
    sent = []
    monkeypatch.setattr(logging_config.DiscordErrorHandler, "_post", lambda self, payload: sent.append(payload))

    logging_config.setup_logging()
    try:
        raise RuntimeError("db down")
    except RuntimeError:
        uv_error.exception("Exception in ASGI application\n")

    assert len(sent) == 1
    assert sent[0]["embeds"][0]["description"].startswith("**RuntimeError @ ")


def test_payload_neutralizes_code_fence_inside_traceback():
    embed = _embed(_exc_record(ValueError("LLM said ```json {} ```")))

    body = embed["description"].split("\n```\n", 1)[1]
    assert body.endswith("\n```")
    assert "```" not in body[: -len("\n```")]


def test_emit_swallows_thread_start_failure(monkeypatch):
    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(logging_config, "threading", types.SimpleNamespace(Thread=_NoThread, Lock=threading.Lock))
    handler = logging_config.DiscordErrorHandler("http://example.invalid/webhook")

    handler.emit(_record("failed"))  # 예외가 올라오면 테스트 실패


def test_payload_neutralizes_unpaired_code_fence_in_summary():
    embed = _embed(_exc_record(ValueError("LLM said ```json {")))

    assert embed["description"].count("```") == 2  # 트레이스백 블록의 여닫는 펜스만 남는다


def test_post_reports_rejected_payload_to_stderr(monkeypatch, capsys):
    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def post(self, *args, **kwargs):
            return types.SimpleNamespace(status_code=400, text='{"embeds": ["0"]}')

    monkeypatch.setattr(logging_config.httpx, "Client", lambda *a, **k: _Client())

    logging_config.DiscordErrorHandler("http://example.invalid/webhook")._post({"embeds": []})

    assert "Discord error alert rejected: 400" in capsys.readouterr().err


_SECRET = "오늘 엄마랑 크게 싸웠어"  # 사용자 대화로 가정한 문장. 어떤 경로로도 payload에 실리면 안 된다.


def _payload_text(record) -> str:
    import json

    return json.dumps(logging_config.build_error_payload(record, "운영 서버"), ensure_ascii=False)


def test_payload_never_contains_exception_message():
    assert _SECRET not in _payload_text(_exc_record(ValueError(f"input_value='{_SECRET}'")))


def test_payload_never_contains_chained_exception_message():
    try:
        try:
            raise ValueError(_SECRET)
        except ValueError as inner:
            raise RuntimeError(f"wrapped: {inner}") from inner
    except RuntimeError:
        exc_info = sys.exc_info()
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", (), exc_info)

    text = _payload_text(record)

    assert _SECRET not in text
    assert "ValueError" in text and "RuntimeError" in text  # 예외 종류는 남는다


def test_payload_never_contains_implicit_context_exception_message():
    try:
        try:
            raise ValueError(_SECRET)
        except ValueError:
            raise RuntimeError("during handling")
    except RuntimeError:
        exc_info = sys.exc_info()
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", (), exc_info)

    assert _SECRET not in _payload_text(record)


def test_payload_never_contains_string_log_args():
    record = _exc_record(RuntimeError("x"), msg="analysis failed: %s | session_id=%s")
    record.args = (ValueError(_SECRET), "s")

    assert _SECRET not in _payload_text(record)


def test_payload_never_contains_dict_log_args():
    record = _record("failed %(text)s")
    record.args = {"text": _SECRET}

    assert _SECRET not in _payload_text(record)


def test_payload_never_contains_non_string_log_msg():
    record = _record("x")
    record.msg = ValueError(_SECRET)

    assert _SECRET not in _payload_text(record)


def test_payload_keeps_safe_log_args():
    from uuid import UUID

    session_id = UUID("12345678-1234-5678-1234-567812345678")
    record = _record("WS assistant reply empty | session_id=%s turn=%s", (session_id, 3))

    embed = _embed(record)

    assert embed["description"] == f"**WS assistant reply empty | session_id={session_id} turn=3**"


def test_payload_omits_message_from_untrusted_logger():
    # asyncio는 런타임 값을 미리 채운 문장을 args 없이 넘긴다.
    record = _record(
        f"Task exception was never retrieved\nfuture: <Task exception=ValueError('{_SECRET}')>",
        name="asyncio",
    )

    assert _SECRET not in _payload_text(record)
    assert _embed(record)["description"] == "**‹생략›**"


def test_payload_keeps_uvicorn_error_message():
    embed = _embed(_exc_record(RuntimeError("x"), msg="Exception in ASGI application\n", name="uvicorn.error"))

    assert {"name": "로그", "value": "Exception in ASGI application", "inline": False} in embed["fields"]


_ALERT_LEVEL_METHODS = {"error", "exception", "critical", "fatal"}


def _non_literal_alert_log_calls() -> list[str]:
    """app/ 안의 ERROR 이상 로그 호출 중 포맷 문자열이 상수가 아닌 곳. 상수여야 알림에 런타임 값이 섞이지 않는다."""
    import ast

    found = []
    for path in sorted((ROOT_DIR / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            receiver = ast.unparse(node.func.value)
            if "log" not in receiver.lower():
                continue
            method = node.func.attr
            if method in _ALERT_LEVEL_METHODS:
                fmt = node.args[0] if node.args else None
            elif method == "log":
                fmt = node.args[1] if len(node.args) > 1 else None
            else:
                continue
            if not (isinstance(fmt, ast.Constant) and isinstance(fmt.value, str)):
                found.append(f"{path.relative_to(ROOT_DIR)}:{node.lineno}")
    return found


def test_app_alert_logs_use_constant_format_strings():
    assert _non_literal_alert_log_calls() == []


def test_payload_omits_uvicorn_lifespan_failure_text():
    # uvicorn은 lifespan 실패 때 트레이스백 전문을 args 없이 문장으로 넘긴다.
    record = _record(f"Traceback (most recent call last):\nRuntimeError: {_SECRET}", name="uvicorn.error")

    assert _SECRET not in _payload_text(record)


def test_payload_omits_single_dict_arg_keys():
    record = _record("bad %s", ({_SECRET: "v"},))  # logging이 args를 dict 하나로 바꾼다

    assert _SECRET not in _payload_text(record)


def test_payload_omits_dict_arg_with_mixed_format():
    record = _record("bad %s 100%(a)s", ({_SECRET: "v"},))

    assert _SECRET not in _payload_text(record)


def test_payload_omits_log_field_when_message_redacted():
    embed = _embed(_exc_record(RuntimeError("x"), msg="Job raised", name="apscheduler.executors.default"))

    assert [f["name"] for f in embed["fields"]] == ["발생 시각", "로거"]


def _error_logs_dropping_exception() -> list[str]:
    """except 블록 안에서 잡은 예외를 문자열 인자로만 넘기는 logger.error 호출.

    알림은 문자열 인자를 생략하므로 원인이 사라진다. logger.exception(exc_info)으로 남겨야
    예외 종류와 안전한 설명(safe_exception_detail)이 알림에 실린다.
    """
    import ast

    found = []
    for path in sorted((ROOT_DIR / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for handler in ast.walk(tree):
            if not (isinstance(handler, ast.ExceptHandler) and handler.name):
                continue
            for node in ast.walk(handler):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"error", "critical"}
                    and "log" in ast.unparse(node.func.value).lower()
                ):
                    continue
                if any(kw.arg == "exc_info" for kw in node.keywords):
                    continue
                # e.response.status_code처럼 속성만 꺼내 쓰는 건 허용한다(숫자는 알림에 채워진다).
                # e 자체를 넘기거나 str(e)·safe_str(e)로 감싸면 문자열이 되어 알림에서 생략된다.
                attribute_bases = {
                    id(n.value) for a in node.args for n in ast.walk(a) if isinstance(n, ast.Attribute)
                }
                if any(
                    isinstance(n, ast.Name) and n.id == handler.name and id(n) not in attribute_bases
                    for a in node.args
                    for n in ast.walk(a)
                ):
                    found.append(f"{path.relative_to(ROOT_DIR)}:{node.lineno}")
    return found


def test_error_logs_keep_exception_info():
    assert _error_logs_dropping_exception() == []


def test_setup_logging_silences_url_logging_libraries(monkeypatch):
    # httpx는 INFO로 요청 URL 전체(웹훅 토큰, 배포 훅 키, id_token 쿼리)를 남긴다.
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    for name in ("httpx", "httpcore"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.NOTSET)
    monkeypatch.setattr(logging_config, "DISCORD_ERROR_WEBHOOK_URL", "")

    logging_config.setup_logging()

    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)
    assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/ws/emotion?user_id=u1&token=eyJa.b.c", "/ws/emotion?user_id=u1&token=<redacted>"),
        ("/ws/emotion?token=eyJa.b.c&user_id=u1", "/ws/emotion?token=<redacted>&user_id=u1"),
        ("/ws/emotion?access_token=x&auth_token=y", "/ws/emotion?access_token=<redacted>&auth_token=<redacted>"),
        ("/ws/emotion?TOKEN=x", "/ws/emotion?TOKEN=<redacted>"),
        # 이름이 token으로 끝나기만 하는 다른 쿼리와 쿼리 없는 경로는 그대로 둔다.
        ("/emotion/sessions?limit=50&csrf_token_hint=1", "/emotion/sessions?limit=50&csrf_token_hint=1"),
        ("/ws/emotion?mytoken=x", "/ws/emotion?mytoken=x"),
        ("/health", "/health"),
    ],
)
def test_redact_query_secrets(text, expected):
    assert logging_config.redact_query_secrets(text) == expected


@pytest.mark.parametrize(
    ("logger_name", "fmt", "args"),
    [
        # uvicorn의 실제 형식: WebSocket 수락(uvicorn.error), HTTP 접근 로그(uvicorn.access).
        ("uvicorn.error", '%s - "WebSocket %s" [accepted]', ("1.2.3.4:0", "/ws/emotion?user_id=u1&token=eyJa.b.c")),
        ("uvicorn.access", '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:0", "GET", "/x?token=eyJa.b.c", "1.1", 200)),
    ],
)
def test_setup_logging_redacts_token_query_in_uvicorn_logs(monkeypatch, logger_name, fmt, args):
    root = logging.getLogger()
    target = logging.getLogger(logger_name)
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(target, "filters", [])
    monkeypatch.setattr(target, "handlers", [])
    monkeypatch.setattr(target, "propagate", False)
    monkeypatch.setattr(target, "level", logging.INFO)
    monkeypatch.setattr(logging_config, "DISCORD_ERROR_WEBHOOK_URL", "")
    lines = []

    class _Capture(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    target.addHandler(_Capture())

    logging_config.setup_logging()
    logging_config.setup_logging()  # 다시 불러도 필터가 겹치지 않는다
    target.info(fmt, *args)

    assert len([f for f in target.filters if isinstance(f, logging_config.SecretQueryFilter)]) == 1
    assert "eyJa.b.c" not in lines[0]
    assert "token=<redacted>" in lines[0]


def _validation_error(secret: str):
    import pydantic

    class _Card(pydantic.BaseModel):
        model_config = pydantic.ConfigDict(extra="forbid")
        summary: int

    try:
        _Card.model_validate({"summary": secret})
    except pydantic.ValidationError as e:
        return e
    raise AssertionError("ValidationError가 나야 한다")


def _statement_error(secret: str):
    import sqlalchemy as sa

    engine = sa.create_engine("sqlite://")
    try:
        with engine.connect() as conn:
            conn.execute(sa.text("INSERT INTO missing_table (v) VALUES (:v)"), {"v": secret})
    except sa.exc.StatementError as e:
        return e
    raise AssertionError("StatementError가 나야 한다")


def _format_through_root_handler(monkeypatch, emit):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(logging_config, "DISCORD_ERROR_WEBHOOK_URL", "")
    logging_config.setup_logging()
    handler = root.handlers[0]
    lines = []
    monkeypatch.setattr(handler, "emit", lambda record: lines.append(handler.format(record)))
    emit(logging.getLogger("app.test.sensitive"))
    return lines[0]


@pytest.mark.parametrize("make_error", [_validation_error, _statement_error])
def test_root_output_hides_sensitive_exception_text_in_traceback(monkeypatch, make_error):
    secret = "팀장이소리친비밀"
    err = make_error(secret)
    assert secret in str(err)  # 대조: 원래 예외 문구에는 원문이 있다

    def emit(log):
        try:
            raise RuntimeError("wrapped") from err
        except RuntimeError:
            log.exception("analysis failed")

    out = _format_through_root_handler(monkeypatch, emit)
    assert secret not in out
    assert "Traceback (most recent call last)" in out and "RuntimeError: wrapped" in out
    assert type(err).__name__ in out


def test_root_output_hides_sensitive_exception_in_log_args(monkeypatch):
    secret = "팀장이소리친비밀"
    err = _validation_error(secret)
    out = _format_through_root_handler(monkeypatch, lambda log: log.warning("card attempt failed: %s", err))
    assert secret not in out and "card attempt failed:" in out


def test_root_output_keeps_ordinary_exception_text(monkeypatch):
    # 원문을 싣지 않는 예외는 디버깅을 위해 그대로 둔다.
    def emit(log):
        try:
            {}["missing_key"]
        except KeyError:
            log.exception("lookup failed")

    out = _format_through_root_handler(monkeypatch, emit)
    assert "KeyError: 'missing_key'" in out


def test_uvicorn_error_traceback_hides_sensitive_exception(monkeypatch):
    # 처리되지 않은 요청 예외는 uvicorn.error가 자기 핸들러로 traceback을 남긴다.
    secret = "팀장이소리친비밀"
    err = _validation_error(secret)
    target = logging.getLogger("uvicorn.error")
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setattr(target, "filters", [])
    monkeypatch.setattr(target, "handlers", [])
    monkeypatch.setattr(target, "propagate", False)
    monkeypatch.setattr(logging_config, "DISCORD_ERROR_WEBHOOK_URL", "")
    lines = []

    class _Capture(logging.Handler):
        def emit(self, record):
            lines.append(logging.Formatter("%(message)s").format(record))

    target.addHandler(_Capture())
    logging_config.setup_logging()
    try:
        raise err
    except Exception:
        target.error("Exception in ASGI application\n", exc_info=True)

    assert secret not in lines[0] and "ValidationError" in lines[0]


def test_engine_hides_sql_parameters(monkeypatch):
    from app.db import session as db_session

    captured = {}
    monkeypatch.setattr(db_session, "get_database_url", lambda: "postgresql://u:p@h/db")
    monkeypatch.setattr(db_session, "create_engine", lambda url, **kw: captured.update(kw) or object())
    db_session.get_engine.cache_clear()
    try:
        db_session.get_engine()
    finally:
        db_session.get_engine.cache_clear()
    assert captured.get("hide_parameters") is True


def _raise_wrapping(kind: str, inner: BaseException):
    try:
        if kind == "cause":
            try:
                raise inner
            except BaseException as e:
                raise RuntimeError("wrapped") from e
        else:
            try:
                raise inner
            except BaseException:
                raise RuntimeError("while handling")
    except RuntimeError as outer:
        return outer
    raise AssertionError


@pytest.mark.parametrize(
    ("kind", "separator"),
    [
        ("cause", "The above exception was the direct cause of the following exception:"),
        ("context", "During handling of the above exception, another exception occurred:"),
    ],
)
def test_safe_format_exception_keeps_standard_order_and_frames(kind, separator):
    import traceback

    secret = "팀장이소리친비밀"
    outer = _raise_wrapping(kind, _validation_error(secret))
    standard = "".join(traceback.format_exception(outer))
    safe = logging_config.safe_format_exception(outer)

    assert secret not in safe
    # 원인 예외가 먼저, 구분 문구, 마지막 예외 순서와 프레임 줄은 표준 traceback과 같다.
    assert safe.index("ValidationError") < safe.index(separator) < safe.index("RuntimeError")
    def frames(text):
        return [line for line in text.splitlines() if line.startswith("  File ")]
    assert frames(safe) == frames(standard)


def test_exception_group_with_sensitive_member_is_hidden(monkeypatch):
    secret = "팀장이소리친비밀"
    group = ExceptionGroup("tg", [_validation_error(secret), ValueError("plain detail")])

    def emit(log):
        try:
            raise RuntimeError("wrapped") from group
        except RuntimeError:
            log.exception("task group failed")

    out = _format_through_root_handler(monkeypatch, emit)
    assert secret not in out
    assert "ValidationError" in out and "ValueError: plain detail" in out


def test_fastapi_response_validation_error_is_hidden(monkeypatch):
    # 응답 모델과 맞지 않는 DB 행은 처리되지 않은 예외로 uvicorn traceback에 남는다. input에 응답 원문이 실린다.
    from fastapi.exceptions import ResponseValidationError

    secret = "팀장이소리친비밀"
    err = ResponseValidationError([{"type": "missing", "loc": ("response", "b"), "msg": "Field required", "input": {"a": secret}}])
    assert secret in str(err)

    def emit(log):
        try:
            raise err
        except ResponseValidationError:
            log.exception("request failed")

    out = _format_through_root_handler(monkeypatch, emit)
    assert secret not in out
    assert "ResponseValidationError: 1 errors:" in out and "(missing)" in out
