"""판단기 출력 타입. judge_service와 대화 흐름(convo_flow)이 순환 import 없이 함께 쓴다."""
from __future__ import annotations

from dataclasses import dataclass, field

CARD_ITEMS = ("상황", "감정", "신체반응", "생각", "기준", "대처행동", "바람")
# 위험한 말이 나온 뒤 살필 것. 이 순서로 아직 모르는 것을 하나씩 묻는다(convo_flow).
SAFETY_ITEMS = ("계획", "곁에 있는 사람", "알릴 사람")


@dataclass(frozen=True)
class JudgeResult:
    read: str = ""
    context: str = ""
    thread: str = ""
    deeper: str = ""
    open: bool = False
    insight: str = ""
    offer: bool = False
    want_deep: bool = False
    accept: str = ""
    end_ok: str = ""
    ask_item: str = ""
    ask: str = ""
    covered: tuple[str, ...] = field(default_factory=tuple)
    wrap: bool = False
    stop: bool = False  # 이 대화를 끝내겠다고 직접 말함
    risk: bool = False
    safety_done: tuple[str, ...] = field(default_factory=tuple)  # SAFETY_ITEMS 중 이미 묻거나 들은 것
    urgent: bool = False  # 방금 말에 계획·준비·행동처럼 당장 위험한 신호가 새로 나옴(risk에 포함)
    strained: bool = False  # 방금 말에서 지금 버티기 힘들다거나 버티는 게 소용없다고 함
    hopeless: bool = False  # 그중 사는 것이나 버티는 것 자체가 의미 없다고 함
    seeks_ok: bool = False  # 별일 아니라거나 자기가 짐이라는 말에 맞장구쳐 주길 바람
    harmed: bool = False  # 이번 일로 이미 약을 먹었거나 다쳤다고 이 대화에서 말함
    secured: bool = False  # urgent 뒤 실제로 안전해졌는지. 조건은 judge_prompt.txt
    safety_ok: bool = False  # 지금 안전하다거나 다른 얘기를 하고 싶다고 분명히 말함

    @property
    def wants_close(self) -> bool:
        """노아가 마무리를 물었고 사용자가 동의했을 때만 True."""
        return self.end_ok == "예"
