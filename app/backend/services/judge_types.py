"""판단기 출력 타입. judge_service와 대화 흐름(convo_flow)이 순환 import 없이 함께 쓴다."""
from __future__ import annotations

from dataclasses import dataclass, field

CARD_ITEMS = ("상황", "감정", "신체반응", "생각", "기준", "대처행동", "바람")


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
    risk: bool = False

    @property
    def wants_close(self) -> bool:
        """노아가 마무리를 물었고 사용자가 동의했을 때만 True."""
        return self.end_ok == "예"
