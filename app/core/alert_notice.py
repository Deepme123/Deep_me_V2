from __future__ import annotations

from dataclasses import dataclass

NOTICE_ATTR = "alert_notice"


@dataclass(frozen=True)
class AlertNotice:
    """로그에 `extra={NOTICE_ATTR: …}`로 붙이면 이 문구 그대로 Discord 알림이 간다(ERROR가 아니어도).

    문구는 코드에 있는 말로만 만든다. 예외 메시지나 사용자 대화를 넣지 않는다.
    """

    icon: str
    title: str
    text: str
