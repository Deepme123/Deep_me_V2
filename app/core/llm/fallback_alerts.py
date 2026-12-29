from __future__ import annotations

import threading
import time
from typing import Callable

from app.core.alert_notice import AlertNotice

# 장애로 보지 않는 실패의 폴백과, 둘 다 실패한 요청을 다시 알리기까지의 간격. 어림값이다.
REPEAT_ALERT_SEC = 600.0


class FallbackAlerts:
    """폴백 상태가 바뀔 때 보낼 알림을 정한다. 보낼 것이 없으면 None."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._outage: str | None = None  # 기본 회사 장애의 원인. 장애가 아니면 None
        self._last_icon: str | None = None  # 이번 장애에서 마지막으로 보낸 알림
        self._announced = False  # 이번 장애를 알렸다. 회복되면 🟢을 보낸다
        self._partial_count = 0  # 마지막 🟡 뒤로 장애가 아닌 실패로 폴백한 요청 수
        self._last_partial: float | None = None
        self._last_both: float | None = None

    def outage_started(self, reason: str) -> None:
        with self._lock:
            if self._outage is None:
                self._outage = reason
                self._last_icon, self._announced = None, False

    def fallback_answered(self, primary: str, fallback: str, error: str | None) -> AlertNotice | None:
        """error는 이 요청에서 기본 회사가 실패한 원인. 건너뛰었으면 None."""
        with self._lock:
            if self._outage is not None:
                if self._last_icon == "🟠":
                    return None
                self._last_icon, self._announced = "🟠", True
                return AlertNotice(
                    "🟠",
                    f"{primary} 실패 → {fallback}로 대신 답하는 중",
                    f"원인: {self._outage}\n{primary}가 회복되면 다시 알립니다.",
                )
            if error is None:
                return None
            self._partial_count += 1
            if not self._due(self._last_partial):
                return None
            count, self._partial_count = self._partial_count, 0
            self._last_partial = self._clock()
            return AlertNotice(
                "🟡",
                f"{primary} 일부 실패 → {fallback}로 {count}건 답함",
                f"최근 원인: {error}\n이어지면 {REPEAT_ALERT_SEC / 60:.0f}분 간격으로 건수를 모아 다시 알립니다.",
            )

    def both_failed(self, primary: str, fallback: str, error: str | None, fallback_error: str) -> AlertNotice | None:
        with self._lock:
            in_outage = self._outage is not None
            if in_outage and self._last_icon == "🔴":
                return None
            if not self._due(self._last_both):
                if in_outage:
                    self._announced = True  # 조금 전 🔴이 이 장애도 알린 셈이다
                return None
            self._last_both = self._clock()
            if in_outage:
                self._last_icon, self._announced = "🔴", True
            return AlertNotice(
                "🔴",
                f"{primary}와 {fallback} 모두 실패",
                f"{primary}: {error or self._outage or '알 수 없음'}\n{fallback}: {fallback_error}\n"
                "이 요청은 답을 받지 못했습니다.",
            )

    def primary_recovered(self, primary: str) -> AlertNotice | None:
        with self._lock:
            announced = self._outage is not None and self._announced
            self._outage = None
            self._last_icon, self._announced = None, False
            if not announced:
                return None
            self._last_both = None
            return AlertNotice("🟢", f"{primary} 회복", "원래대로 돌아왔습니다.")

    def _due(self, last: float | None) -> bool:
        return last is None or self._clock() - last >= REPEAT_ALERT_SEC
