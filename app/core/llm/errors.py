from __future__ import annotations

from typing import Iterator

import httpx

_QUOTA_CODES = frozenset({"insufficient_quota", "credit_balance_exhausted", "billing_error"})
# 403은 특정 모델만 막힌 것일 수 있어 뺀다.
_ACCOUNT_STATUSES = frozenset({401, 402})


def _causes(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__


def is_timeout(exc: BaseException) -> bool:
    # SDK는 응답 헤더를 받은 뒤 본문이 멈추면 httpx 예외를 감싸지 않고 그대로 올린다.
    return any(
        isinstance(e, httpx.TimeoutException) or type(e).__name__ == "APITimeoutError" for e in _causes(exc)
    )


def is_account_blocked(exc: BaseException) -> bool:
    """크레딧 소진·키 오류처럼 같은 회사의 다른 모델로 바꿔도 풀리지 않는 실패."""
    return any(
        getattr(e, "status_code", None) in _ACCOUNT_STATUSES
        or getattr(e, "code", None) in _QUOTA_CODES
        or getattr(e, "type", None) in _QUOTA_CODES
        for e in _causes(exc)
    )


def failure_label(exc: BaseException) -> str:
    """알림에 쓸 실패 원인. 정해진 말만 돌려주고 예외 메시지는 쓰지 않는다."""
    causes = list(_causes(exc))
    statuses = {getattr(e, "status_code", None) for e in causes}
    codes = {getattr(e, name, None) for e in causes for name in ("code", "type")}
    if codes & _QUOTA_CODES or 402 in statuses:
        return "크레딧 소진"
    if 401 in statuses:
        return "API 키 오류"
    if is_timeout(exc):
        return "시간 초과"
    if any(type(e).__name__ == "APIConnectionError" for e in causes):
        return "연결 오류"
    status = next((s for s in statuses if isinstance(s, int)), None)
    if status == 429:
        return "요청 한도 초과"
    return f"HTTP {status} 오류" if status else "답이 비었거나 형식이 잘못됨"


def is_provider_down(exc: BaseException) -> bool:
    """잠시 동안 이 회사를 건너뛰어도 되는 실패. 시간 초과와 일반 429는 한 요청만의 일일 수 있어 뺀다."""
    if is_account_blocked(exc):
        return True
    if is_timeout(exc):
        return False
    return any(
        type(e).__name__ == "APIConnectionError" or (getattr(e, "status_code", None) or 0) >= 500
        for e in _causes(exc)
    )
