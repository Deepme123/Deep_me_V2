from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from typing import Callable, Iterator, Sequence, TypeVar

from app.core.alert_notice import NOTICE_ATTR, AlertNotice

from .base import LLMProvider
from .errors import failure_label, is_provider_down, is_timeout
from .fallback_alerts import FallbackAlerts
from .types import JSONValue, LLMJsonSchema, LLMMessage, LLMRequestOptions

logger = logging.getLogger(__name__)

T = TypeVar("T")

# 회사 단위 장애 뒤 기본 회사를 건너뛰는 시간. 어림값이다.
COOLDOWN_SEC = 60.0
# 시간 초과가 이만큼 이어지면 회사 단위 장애로 본다. 어림값이다.
MAX_TIMEOUTS_IN_ROW = 2
# 제한 시간 중 기본 회사가 쓰는 몫. 나머지는 폴백이 쓴다. 어림값이다.
PRIMARY_TIME_SHARE = 0.6


_EMPTY = "LLM returned no text."


def _require_text(text: str) -> str:
    if not text.strip():
        raise RuntimeError(_EMPTY)
    return text


class PrimaryCooldown:
    """기본 회사를 언제까지 건너뛸지. 감정대화·분석 카드·욕구 프로바이더가 하나를 함께 쓴다."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until = 0.0
        self._timeouts = 0
        self._outages = 0
        self._lock = threading.Lock()

    def failed(self, exc: Exception) -> bool:
        """실패를 기록하고, 이 실패로 건너뛰기를 시작했는지 돌려준다."""
        with self._lock:
            self._timeouts = self._timeouts + 1 if is_timeout(exc) else 0
            down = is_provider_down(exc) or self._timeouts >= MAX_TIMEOUTS_IN_ROW
            if down:
                self._until = self._clock() + COOLDOWN_SEC
                self._outages += 1
                self._timeouts = 0
            return down

    def succeeded(self, attempt: int) -> bool:
        """성공을 기록하고, 마지막 장애 뒤에 시작한 요청인지 돌려준다. 장애 전에 보낸 요청의 늦은 성공은 회복이 아니다."""
        with self._lock:
            self._timeouts = 0
            return attempt == self._outages

    def begin(self) -> int | None:
        """기본 회사에 보낼 요청의 번호. 건너뛸 때면 None."""
        with self._lock:
            return None if self._clock() < self._until else self._outages


SHARED_COOLDOWN = PrimaryCooldown()
SHARED_ALERTS = FallbackAlerts()


class FallbackProvider(LLMProvider):
    """기본 회사가 실패한 요청을 다른 회사로 한 번 더 보낸다."""

    def __init__(
        self,
        *,
        primary: LLMProvider,
        fallback: LLMProvider,
        primary_name: str = "기본 회사",
        fallback_name: str = "폴백 회사",
        cooldown: PrimaryCooldown = SHARED_COOLDOWN,
        alerts: FallbackAlerts = SHARED_ALERTS,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._names = (primary_name, fallback_name)
        self._cooldown = cooldown
        self._alerts = alerts

    def generate_text(
        self,
        *,
        messages: Sequence[LLMMessage],
        options: LLMRequestOptions | None = None,
    ) -> str:
        return self._call(
            lambda p, o: _require_text(p.generate_text(messages=messages, options=o)), options
        )

    def generate_json(
        self,
        *,
        messages: Sequence[LLMMessage],
        schema: LLMJsonSchema,
        options: LLMRequestOptions | None = None,
    ) -> JSONValue:
        return self._call(
            lambda p, o: p.generate_json(messages=messages, schema=schema, options=o), options
        )

    def stream_text(
        self,
        *,
        messages: Sequence[LLMMessage],
        options: LLMRequestOptions | None = None,
    ) -> Iterator[str]:
        primary_error: Exception | None = None
        attempt = self._cooldown.begin()
        if attempt is not None:
            emitted = False
            try:
                for piece in self._primary.stream_text(
                    messages=messages, options=self._primary_options(options)
                ):
                    emitted = True
                    yield piece
                if emitted:
                    self._note_success(attempt)
                    return
                raise RuntimeError(_EMPTY)
            except Exception as exc:
                self._note_failure(exc)
                # 나가기 시작한 답 뒤에 다른 답을 이어 붙이지 않는다.
                if emitted:
                    raise
                primary_error = exc
        emitted = False
        try:
            for piece in self._fallback.stream_text(
                messages=messages, options=self._fallback_options(options, primary_error)
            ):
                emitted = True
                yield piece
            if not emitted:
                raise RuntimeError(_EMPTY)
        except Exception as exc:
            raise self._both_failed(primary_error, exc) from (primary_error or exc)
        self._note_fallback(primary_error)

    def _call(
        self,
        send: Callable[[LLMProvider, LLMRequestOptions | None], T],
        options: LLMRequestOptions | None,
    ) -> T:
        primary_error: Exception | None = None
        attempt = self._cooldown.begin()
        if attempt is not None:
            try:
                result = send(self._primary, self._primary_options(options))
                self._note_success(attempt)
                return result
            except Exception as exc:
                self._note_failure(exc)
                primary_error = exc
        try:
            result = send(self._fallback, self._fallback_options(options, primary_error))
        except Exception as exc:
            raise self._both_failed(primary_error, exc) from (primary_error or exc)
        self._note_fallback(primary_error)
        return result

    def _note_success(self, attempt: int) -> None:
        if self._cooldown.succeeded(attempt):
            self._notify(self._alerts.primary_recovered(self._names[0]))

    def _note_failure(self, exc: Exception) -> None:
        down = self._cooldown.failed(exc)
        if down:
            self._alerts.outage_started(failure_label(exc))
        logger.warning("Primary LLM failed | provider_down=%s", down, exc_info=exc)

    def _note_fallback(self, primary_error: Exception | None) -> None:
        self._notify(self._alerts.fallback_answered(*self._names, primary_error and failure_label(primary_error)))

    def _both_failed(self, primary_error: Exception | None, exc: Exception) -> RuntimeError:
        logger.warning("Fallback LLM failed", exc_info=exc)
        self._notify(
            self._alerts.both_failed(*self._names, primary_error and failure_label(primary_error), failure_label(exc))
        )
        return RuntimeError("Both primary and fallback LLM providers failed.")

    @staticmethod
    def _notify(notice: AlertNotice | None) -> None:
        if notice is not None:
            logger.warning("LLM fallback notice | %s", notice.title, extra={NOTICE_ATTR: notice})

    @staticmethod
    def _primary_options(options: LLMRequestOptions | None) -> LLMRequestOptions | None:
        # 제한 시간을 주는 호출자(판단기·고쳐 쓰기)는 그 시간이 지나면 결과를 버린다. 폴백할 시간을 남긴다.
        if options is None or options.timeout_sec is None:
            return options
        return replace(options, timeout_sec=options.timeout_sec * PRIMARY_TIME_SHARE)

    @staticmethod
    def _fallback_options(
        options: LLMRequestOptions | None, primary_error: Exception | None
    ) -> LLMRequestOptions | None:
        if options is None:
            return None
        timeout = options.timeout_sec
        if timeout is not None and primary_error is not None and is_timeout(primary_error):
            timeout *= 1 - PRIMARY_TIME_SHARE
        # 모델 이름(JUDGE_MODEL 등)은 기본 회사 것이라 넘기지 않는다.
        return replace(options, model=None, timeout_sec=timeout)
