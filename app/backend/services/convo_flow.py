"""대화 흐름(상태 기계) — 판단기 JSON을 노아 진행 메모로 바꾸는 규칙.

데모 HTML(하이브리드 1.2)의 sendUser()에 있던 규칙을 서버로 옮긴 것이다. 판단기는 "무엇이
보이는지"만 말하고, 언제 무엇을 시킬지(횟수 제한, 간격, 순서, 마무리 단계)는 여기서 정한다.

상태는 JSON(dict)으로 세션에 저장한다(EmotionSession.flow_state). 이 모듈은 DB·LLM 없는 순수 로직이다.

  자유 ──(offer, 4번째 말 이후, 1회)──▶ 제안함 ──(아니오가 아니면)──▶ 단계(같이 정리)
    ▲                                    └─(아니오)─▶ 자유(다시 제안 안 함)
    └─────────(끝인사 직전 end_ok=아니오)──── 마무리(핵심→바람→해주고픈말→마무리→끝인사)
  자유 → 마무리: 판단기 wrap, 사용자 말 FLOW_MAX_TURNS 이상(짧은 답), +8(노아가 먼저 끝냄).
  단계 → 마무리: 필수 항목을 다 묻거나, 정리 시작 뒤 FLOW_DEEP_MAX_TURNS를 넘김.
  위험한 말이 나온 턴은 안전 안내나 안전 질문만 한다. 그 뒤 SAFETY_CARE_TURNS 동안은 안전을 살피고, 사용자가 안전하다고
  하거나 다른 얘기를 원하면(safety_ok) 바로 그친다. 그런 말이 없으면 살피기가 끝나도 원래 고민을 묻거나
  정리하지 않고 지금 상태만 얘기한다. 살필 것은 한 번씩만 묻고, 안전하다고 한 뒤 위험한 말이 또 나왔을 때만
  다시 묻는다. 다 물은 뒤에도 듣기만 하는 턴은 이어지지 않는다(listen_or_check). 더 버티기 힘들다고 하면(strained)
  바로 다시 확인하고, 위험한 말이 없던 대화라도 STRAINED_HOLD_TURNS 동안은 노아가 먼저 마무리하지 않는다
  (사용자가 그만하자고 하면 마무리를 막 거절한 때가 아닌 한 바로 마무리한다). 계획·준비·행동(urgent)이 나오면 묻지 않고 지금 안전해지는 일만 돕고, 실제로 안전해진 것
  (secured, 조건은 judge_prompt.txt)까지 확인돼야 푼다. 그동안에는 그만하자는 뜻이 분명할 때만 대화를 닫고,
  이미 약을 먹었거나 다친 사람(harmed)과는 119나 병원에 연결될 때까지 마무리하지 않는다.
  그 밖에는 사용자가 그만하자고 직접 말하면(stop) 살피는 중에도 마무리로 간다(마무리를 막 거절했으면 잠시
  제외). 위험한 말이 나온 대화에서는 wrap을 보지 않는다.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Optional

from app.analyze.services import risk as explicit_risk
from app.backend.services.flow_phrases import (
    ASK_LIVING,
    ASK_WHAT_HAPPENED,
    HEAR_WHAT_HAPPENED,
    AFTER_SAFETY,
    ASK_HINT,
    CANCEL_CLOSE,
    DECLINED,
    FIRST_HI,
    FIRST_MOOD,
    HOLD_CLOSE,
    HOLD_STRAINED,
    OFFER,
    NOT_NOTHING,
    OPEN,
    PRO_CARE,
    SAFETY,
    SAFETY_AGAIN,
    SAFETY_CARE_ASK,
    SAFETY_CARE_FOLLOW,
    SAFETY_CARE_NOW,
    SAFETY_CARE_STAY,
    SAFETY_CHECK_ASK,
    SAFETY_CHECK_HELP,
    SAFETY_RISK_ASK,
    SAFETY_HARMED,
    SAFETY_URGENT,
    SAFETY_URGENT_FOLLOW,
    THREAD_NO_GUESS,
    URGENT_HOTLINE,
    WRAP_CLOSE_LIGHT,
    WRAP_CLOSE_SAFE,
    WRAP_CLOSE_URGENT,
    WRAP_END_FIRST,
    WRAP_END_SAFE,
    WRAP_GOAL,
    WRAP_LIGHT,
    WRAP_ORDER,
    WRAP_URGENT,
)
from app.backend.services.judge_types import CARD_ITEMS, SAFETY_ITEMS, JudgeResult

FLOW_FREE = "자유"
FLOW_OFFERED = "제안함"
FLOW_DEEP = "단계"
FLOW_DONE = "종료"
_FLOWS = (FLOW_FREE, FLOW_OFFERED, FLOW_DEEP, FLOW_DONE)

FLOW_OFFER_MIN_USER_COUNT = int(os.getenv("FLOW_OFFER_MIN_USER_COUNT", "4"))
FLOW_DEEP_MAX_TURNS = int(os.getenv("FLOW_DEEP_MAX_TURNS", "9"))
# 자유 대화 마무리 상한(사용자 말 수). 상한엔 짧은 답일 때만 마무리를 묻고, 상한+8엔 노아가 먼저 끝낸다.
FLOW_MAX_TURNS = int(os.getenv("FLOW_MAX_TURNS", "14"))
FORCE_END_EXTRA_TURNS = 8

# 같이 정리하는 동안 채울 항목. 몸 반응은 판단기가 고를 때만 묻는다(마무리 판정엔 안 쓴다).
ORDER_DEEP: tuple[str, ...] = ("상황", "감정", "신체반응", "생각", "기준", "대처행동")
ORDER_AUTO: tuple[str, ...] = ("상황", "감정", "생각", "기준", "대처행동")
REQUIRED_ITEMS = ORDER_AUTO

_WRAP_STEPS = tuple(WRAP_GOAL)
ENDING_STEPS = ("끝인사", "먼저끝내기")
# 위험한 말이 나온 턴, 그 뒤 살피는 턴, 살핀 뒤에도 안전하다는 말이 없는 턴, 안전하다고 한 턴의 단계 이름.
STAGE_SAFETY = "안전"
STAGE_SAFETY_CARE = "안전 살피기"
STAGE_SAFETY_NOW = "지금 상태"
STAGE_AFTER_SAFETY = "안전 이후"
# 위험한 말이 나온 뒤 안전을 살피는 사용자 말 수. 이 동안은 길이 상한으로도 마무리하지 않는다.
SAFETY_CARE_TURNS = 3
# 버티기 힘들다고 한 말을 포함해 노아가 먼저 마무리하지 않는 사용자 말 수.
STRAINED_HOLD_TURNS = 3

# 노아가 같은 어미를 반복하지 않도록, 직전 답에 쓰인 어미를 알려 준다.
# 뒤에 한글 음절이 이어지지 않으면 어미로 본다(좋겠다는·같아요는 아님, 구나🌙·겠다ㅋㅋ는 어미).
# 친구나·누구나의 '구나'는 어미가 아니다.
_ENDINGS = tuple(
    (k, re.compile(before + re.escape(k) + r"(?![가-힣])"))
    for k, before in (("겠다", ""), ("겠네", ""), ("것 같아", ""), ("구나", r"(?<![친누])"))
)


def endings_in(text: str) -> list[str]:
    """노아 답에 쓰인 반복 주의 어미(_ENDINGS 순서). 메모의 '이번엔 ~ 쓰지 않기'와 답 검사가 함께 쓴다."""
    return [k for k, rx in _ENDINGS if rx.search(text or "")]
# "버티는 게 무슨 의미가 있나"만 있는 말. 다른 말이 한마디라도 붙으면 맞지 않게 전체를 맞춰 본다.
_ENDURE_ONLY_RE = re.compile(
    r"(?:(?:근데|그냥|이제|요즘|요새|진짜|정말|솔직히|이렇게|계속|더|매일|하루하루|이|여기서|"
    r"(?:회사|직장|학교|상사|팀|일)(?:는|은|에서|에|을|를|이|도)?) )*"
    r"(?:버티(?:는|고|기|다)?|버틸|버텨(?:서|도|야|봤자|봐야)?|견디(?:는|고|기|다)?|견딜|견뎌(?:서|도|야|봤자|봐야)?)"
    r"(?: ?(?:게|것이|것도|거|건|할|하는|다|무슨|뭔|아무))*"
    r" ?(?:의미(?:가|도|는|야|일까|지|냐|인지)?|소용(?:이|도)?|이유(?:가|도|는)?|뭐 ?(?:하나|해|할까|하지|하냐))"
    r"(?: ?(?:있나|있어|있을까|있는지|있냐|있지|있는|없어|없다|없지|없네|없는|건지|걸까|게|것|거|싶어|싶다|싶네|같아|같다|모르겠어|모르겠다))*"
)
# 무슨 일인지 물은 뒤에 판단기가 노아에게 넘기는 글에서 빼는 말(앞의 "버티는 게…"와 죽음·자해 얘기).
_HEAVY_HINT_RE = re.compile(r"버티|버틴|버틸|버텨|견디|견딘|견딜|견뎌|죽|살고 싶|자해|해치|해칠|사라지|없어지|안전|109|무슨 의미|의미가? 없")
# 노아가 해칠 생각이나 계획, 준비가 있는지, 약이나 위험한 물건이 가까이 있는지 물은 문장. 죽고 싶은 마음이 드는지만 물은 것은 뺀다.
_HARM_ASK_RE = re.compile(
    r"(?:(?:해칠|해치|자해|죽을|죽으려)[^.?!\n]*(?:생각|계획|준비|마음)|준비해 ?(?:둔|놓은))[^.?!\n]*\?"
    r"|(?:^|[.?!\n])(?=[^.?!\n]*(?:(?<![가-힣])약(?=[ 이을은도같처])|물건|도구))"
    r"(?=[^.?!\n]*(?:가까이|곁에|옆에|닿|모아))[^.?!\n]*\?"
)
_WISH_RE = re.compile(r"(좋겠다|좋겠어|바랐|바랬|바래|원했|해줬으면|해주길|있어줬음|있어주길)")
_VAGUE_RE = re.compile(r"(그냥|몰라|모르겠|이것저것|글쎄|별로|딱히|^음|^응$|^어$)")
_GREETING_RE = re.compile(r"^(안녕|하이|ㅎㅇ|hi|hello|반가|왔어|나 왔)", re.IGNORECASE)
# 판단기가 노아 대사를 써 오면(물음표, 느낌표, 감탄사로 시작) 그 칸은 버린다.
_LINE_RE = re.compile(r"[?!？！]|^(?:아|오|헐|와|앗|어|음|우와|에이)[,!~ .]")

_INT_DEFAULTS: dict[str, int] = {
    "offers": 0,
    "deep_at": -1,
    "wrap_idx": 0,
    "insight_used": 0,
    "insight_at": -9,
    "deeper_used": 0,
    "deeper_at": -9,
    "signals": 0,
    "q_streak": 0,
    "vague": 0,
    "last_open_at": -9,
    "wrap_hold": 0,
    "end_refusals": 0,
    "wrap_block_until": 0,
    "risk_at": -9,  # 마지막으로 위험한 말이 나온 사용자 말 번호
    "care_over": 0,  # 1이면 그 뒤 사용자가 안전하다고 했거나 다른 얘기를 원했다(정리를 다시 제안해도 된다)
    "care_stays": 0,  # 살필 것을 다 물은 뒤 걱정을 다시 전한 횟수
    "strained_at": -9,  # 마지막으로 버티기 힘들다고 한 사용자 말 번호
    "living_asked": -9,  # 마지막으로 살고 싶지 않은지 물은(ASK_LIVING) 사용자 말 번호
    "what_asked": -9,  # 버티는 게 의미 없다는 말에 무슨 일인지 물은 사용자 말 번호
    "strained_refusal": 0,  # 1이면 마무리할지 물은 데 버티기 힘들다고 답했다(다시 그만하자고 하면 되묻지 않는다)
    "care_listens": 0,  # 1이면 마지막 턴에 안전을 묻거나 도움을 권하지 않았다
    "care_check": 0,  # 다 물은 뒤 마지막으로 한 확인(0 없음, 1 그 생각이 드는지 물음, 2 도움을 권함)
    "urgent": 0,  # 1이면 계획·준비·행동이 나왔고 아직 안전한 상태(safety_ok와 secured 둘 다)를 확인하지 못했다
    "harmed": 0,  # 1이면 그중 이미 약을 먹었거나 다쳤다고 했다
    "pro_told": 0,  # 1이면 병원·상담센터를 한 번 권했다
}
# 위험 턴이 버려져 번호를 모르고 세션의 risk 표시만 남은 경우.
_RISK_TURN_UNKNOWN = -1


# ── 저장되는 상태(JSON) ─────────────────────────────────────────────


def default_flow_state() -> dict[str, Any]:
    return {
        "flow": FLOW_FREE,
        "covered": [],
        "asked": [],
        "safety_asked": [],
        "declined": False,
        "wrap": None,
        **_INT_DEFAULTS,
    }


def _items(existing: Iterable[str], new: Iterable[str] = ()) -> list[str]:
    merged = set(existing) | set(new)
    return [c for c in CARD_ITEMS if c in merged]


def normalize_flow_state(raw: Any) -> dict[str, Any]:
    """DB에서 읽은 값을 검증해 완전한 상태로 만든다. 깨진 값/빠진 키는 기본값으로."""
    state = default_flow_state()
    if not isinstance(raw, dict):
        return state
    if raw.get("flow") in _FLOWS:
        state["flow"] = raw["flow"]
    for key in ("covered", "asked"):
        val = raw.get(key)
        if isinstance(val, list):
            state[key] = [c for c in CARD_ITEMS if c in val]
    safety_asked = raw.get("safety_asked")
    if isinstance(safety_asked, list):
        state["safety_asked"] = [i for i in SAFETY_ITEMS if i in safety_asked]
    for key in _INT_DEFAULTS:
        val = raw.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            state[key] = val
    if raw.get("risk") is True:
        state["risk_at"] = max(state["risk_at"], _RISK_TURN_UNKNOWN)
    state["declined"] = raw.get("declined") is True
    wrap = raw.get("wrap")
    if isinstance(wrap, list) and wrap and all(w in _WRAP_STEPS for w in wrap):
        state["wrap"] = list(wrap)
        state["wrap_idx"] = max(0, min(state["wrap_idx"], len(wrap) - 1))
    else:
        state["wrap"] = None
        state["wrap_idx"] = 0
    return state


def in_guided_flow(state: dict[str, Any]) -> bool:
    """정리를 제안했거나 정리/마무리 중이면 True(액티비티 제안 등 다른 개입을 막는 데 쓴다)."""
    return state.get("flow") in (FLOW_OFFERED, FLOW_DEEP)


def _next_wrap_step(state: dict[str, Any]) -> str:
    wrap = state.get("wrap")
    if not wrap:
        return ""
    return wrap[max(0, min(int(state.get("wrap_idx") or 0), len(wrap) - 1))]


def remaining_items(state: dict[str, Any]) -> list[str]:
    """판단기에 넘길 [남은 항목]. 제안함/정리 중(마무리 전)에는 아직 안 나온 항목,
    마무리에서 바람 차례가 오면 바람."""
    if not state.get("wrap") and state.get("flow") in (FLOW_OFFERED, FLOW_DEEP):
        done = set(state.get("covered") or []) | set(state.get("asked") or [])
        return [i for i in ORDER_DEEP if i not in done]
    return ["바람"] if _next_wrap_step(state) == "바람" else []


def _wrap_memo(parts: list[str]) -> str:
    return f"[진행 메모: {' / '.join(parts)}]" if parts else ""


def _join(*parts: str) -> str:
    return " / ".join(p for p in parts if p)


@dataclass(frozen=True)
class FlowDecision:
    memo: str                      # [진행 메모: ...] 한 줄(전할 게 없으면 빈 문자열)
    state: dict[str, Any]          # 이번 턴 뒤의 상태(성공적으로 저장되면 다음 턴에 쓴다)
    # 마무리 지시가 있는 턴: 이른 턴의 [[CONFIRM_CLOSE]]도 의도된 종료로 본다.
    close_ordered: bool = False
    # 끝인사/먼저끝내기 턴: 노아가 토큰을 빠뜨려도 답을 보낸 뒤 서버가 대화를 종료한다.
    force_close: bool = False
    stage: str = ""                # 로그용(대화/핵심 짚기/마무리/끝인사 …)
    note: str = ""                 # 흐름이 바뀐 사유(로그용)
    dropped: tuple[str, ...] = ()  # 노아 대사처럼 보여 버린 판단기 칸
    avoid_endings: tuple[str, ...] = ()  # 메모로 이번 답에 쓰지 말라고 한 어미(답 검사용)
    # 상담전화를 안내하는 턴: 답에서 안내가 빠지지 않게 고르기 질문·감정 말 고쳐 쓰기를 하지 않는다.
    gives_hotline: bool = False
    # 안전을 살피거나 아직 안전하다는 말이 없는 턴: 걱정한다는 말이나 안전 질문이 고쳐 쓰기로 빠지지 않게 한다.
    safety_care: bool = False

    @property
    def ignores_close_token(self) -> bool:
        """위험한 말이 나온 대화는 흐름이 종료를 지시한 턴에만 닫는다(노아가 붙인 토큰으로는 닫지 않음)."""
        return not self.close_ordered and self.state.get("risk_at", -9) >= _RISK_TURN_UNKNOWN


# ── 한 턴 결정 ──────────────────────────────────────────────────────


@dataclass
class _Flow:
    """저장 상태를 한 턴 동안 다루기 쉽게 푼 작업용 객체(집합 필드, 속성 접근)."""

    flow: str
    covered: set[str]
    asked: set[str]
    safety_asked: set[str]
    declined: bool
    wrap: Optional[list[str]]
    offers: int
    deep_at: int
    wrap_idx: int
    insight_used: int
    insight_at: int
    deeper_used: int
    deeper_at: int
    signals: int
    q_streak: int
    vague: int
    last_open_at: int
    wrap_hold: int
    end_refusals: int
    wrap_block_until: int
    risk_at: int
    care_over: int
    care_stays: int
    strained_at: int
    living_asked: int
    what_asked: int
    strained_refusal: int
    care_listens: int
    care_check: int
    urgent: int
    harmed: int
    pro_told: int
    dropped: list[str] = field(default_factory=list)
    told: bool = False  # 바로 앞 노아 답에서 109를 알렸다(저장하지 않음)

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> "_Flow":
        st = normalize_flow_state(state)
        return cls(
            flow=st["flow"],
            covered=set(st["covered"]),
            asked=set(st["asked"]),
            safety_asked=set(st["safety_asked"]),
            declined=st["declined"],
            wrap=list(st["wrap"]) if st["wrap"] else None,
            **{k: st[k] for k in _INT_DEFAULTS},
        )

    def to_state(self) -> dict[str, Any]:
        return normalize_flow_state(
            {
                "flow": self.flow,
                "covered": list(self.covered),
                "asked": list(self.asked),
                "safety_asked": list(self.safety_asked),
                "declined": self.declined,
                "wrap": self.wrap,
                **{k: getattr(self, k) for k in _INT_DEFAULTS},
            }
        )

    def next_wrap_step(self) -> str:
        return _next_wrap_step({"wrap": self.wrap, "wrap_idx": self.wrap_idx})

    @property
    def had_risk(self) -> bool:
        return self.risk_at >= _RISK_TURN_UNKNOWN

    @property
    def unsettled(self) -> bool:
        """위험한 말이 나온 뒤 사용자가 아직 안전하다거나 다른 얘기를 하고 싶다고 하지 않았다.

        위험 턴이 버려졌거나 흐름 상태가 저장되지 않아 번호를 모르면(_RISK_TURN_UNKNOWN) 뺀다. 버려진 턴은
        대화에 그 말이 없어, 판단기가 안전하다는 말을 가려내지 못하고 세션 끝까지 묶일 수 있다.
        """
        return self.risk_at >= 0 and not self.care_over

    def settle(self, uc: int) -> None:
        """사용자가 안전하다고 했다. 멈춰 둔 턴은 정리 길이 제한에서 뺀다."""
        self.skip_paused_turns(uc)
        self.care_over, self.urgent, self.harmed = 1, 0, 0
        self.safety_asked = set()
        self.care_stays = self.care_listens = self.care_check = 0

    def next_safety_item(self) -> str:
        return next((i for i in SAFETY_ITEMS if i not in self.safety_asked), "")

    def ask_safety(self, item: str) -> str:
        self.safety_asked.add(item)
        self.care_listens = 0
        return _join(SAFETY_CARE_ASK[item], self.pro_care() if item == "알릴 사람" else "")

    def listen_or_check(self, listen: str, strained: bool) -> str:
        """살필 것을 다 물은 뒤 할 일: 듣기와 안전 확인을 번갈아 한다. 더 힘들다고 하면 바로 확인한다.

        바로 앞에서 109를 알렸으면 109를 권하는 확인(SAFETY_CHECK_HELP)은 쓰지 않는다.
        """
        if not self.care_listens and not strained:
            self.care_listens = 1
            return listen
        just_asked = self.care_check == 1 and not self.care_listens
        ask = self.told or (not just_asked if strained else self.care_check != 1)
        self.care_listens, self.care_check = 0, 1 if ask else 2
        return SAFETY_CHECK_ASK if ask else SAFETY_CHECK_HELP

    def urgent_goal(self, *, fresh: bool = False, hotline: bool = False) -> str:
        """급한 위험에서 할 일. fresh: 급한 말이 방금 나왔다. hotline: 위험한 말이 또 나와 109도 알린다."""
        if self.harmed:
            return SAFETY_HARMED
        if fresh:
            return SAFETY_URGENT
        return _join(SAFETY_URGENT_FOLLOW, URGENT_HOTLINE if hotline else "")

    def pro_care(self) -> str:
        """병원·상담센터를 권하는 조각. 대화당 한 번만 준다."""
        if self.pro_told:
            return ""
        self.pro_told = 1
        return PRO_CARE

    def strained_lately(self, uc: int) -> bool:
        return uc - self.strained_at < STRAINED_HOLD_TURNS

    def skip_paused_turns(self, uc: int) -> None:
        if self.unsettled:
            self.deep_at += uc - max(self.risk_at, self.deep_at)

    def start_wrap(self, uc: int, *, deep: bool, forced: bool = False, stop: bool = False) -> None:
        # 위험한 말이 나왔거나, 살고 싶지 않은지나 무슨 일인지 물었거나, 방금 버티기 힘들다고 했으면 바로 끝내지 않고 묻는다.
        must_ask = self.had_risk or self.living_asked >= 0 or self.what_asked >= 0 or self.strained_at == uc
        if not deep and not must_ask and (forced or self.end_refusals >= 1 or (stop and self.strained_refusal)):
            self.wrap = list(WRAP_END_FIRST)
        elif deep:
            self.wrap = [
                w
                for w in WRAP_ORDER
                if not (w == "바람" and ("바람" in self.covered or "바람" in self.asked))
                and not (w == "핵심" and uc - self.insight_at <= 3)
            ]
        else:
            self.wrap = list(WRAP_LIGHT)
        self.wrap_idx = 0


def had_risk(state: Any) -> bool:
    """사용자가 위험한 말을 한 적이 있는 대화인지."""
    return _Flow.from_state(normalize_flow_state(state)).had_risk


def asks_what_happened(state: Any, judge: Optional[JudgeResult], text: str) -> bool:
    """버티는 게 의미 없다는 말만 처음 했으면 사는 얘기인지 알 수 없으므로, 위험한 말로 보기 전에 무슨 일인지 먼저 묻는다."""
    if judge is None or not (judge.risk or judge.hopeless) or judge.urgent or judge.harmed:
        return False
    st = normalize_flow_state(state)
    if st["risk_at"] >= _RISK_TURN_UNKNOWN or st["living_asked"] >= 0 or st["what_asked"] >= 0:
        return False
    # 뜻이 없는 부호와 웃음·울음만 지운다. 초성 줄임말, 영어, 이모지가 붙으면 맞지 않는다.
    words = " ".join(re.sub(r"[.,!?~…ㅋㅎㅠㅜ]", " ", text).split())
    return bool(_ENDURE_ONLY_RE.fullmatch(words))


def with_new_harm(state: Any, judge: Optional[JudgeResult]) -> Optional[JudgeResult]:
    """이미 약을 먹었거나 다쳤다는 것을 처음 안 턴이면 방금 급한 말이 나온 것으로 본다.

    그 말이 나온 턴에 판단기가 실패하면 다음 턴에야 알게 되는데, 그때 마지막 말은 "어지러워"처럼 위험해 보이지 않는다.
    """
    if judge is None or not judge.harmed or normalize_flow_state(state)["harmed"]:
        return judge
    return replace(judge, risk=True, urgent=True)


def decide_flow(
    state: Any,
    judge: Optional[JudgeResult],
    user_count: int,
    *,
    user_text: str = "",
    last_noah_text: str = "",
) -> FlowDecision:
    """상태 + 판단 결과 → (진행 메모, 새 상태). 순수 함수(DB·LLM 없음).

    - user_count: 이번 말을 포함한 사용자 발화 수.
    - 판단 실패(None): 빈 판단으로 진행한다. 첫 말 메모, 길이 상한 같은 서버 규칙은 판단기 없이도
      돌고, 마무리 동의 여부를 모르는 '끝인사' 직전에는 세션을 끝내지 않고 보류한다.
    - risk·urgent: 흐름을 멈추는 안전 메모만 붙인다. 바로 앞 답에서 109를 알렸고 급하지 않으면 번호 대신 안전을 묻는다. 나온 항목·바람·정리 제안 신호를 쌓고 단계는 그대로 둔다.
      마무리 중이었다면 거둔다(안전 안내에 대한 "응"을 마무리 동의로 읽고 닫지 않게).
      판단기가 실패하면 사용자가 직접 한 말(risk.assess)로 대신 판단한다.
    """
    st0 = normalize_flow_state(state)
    failed = judge is None
    J = with_new_harm(st0, judge) or JudgeResult()
    S = _Flow.from_state(st0)
    text = (user_text or "").strip()
    uc = user_count
    S.told = "109" in (last_noah_text or "")
    ask_what = asks_what_happened(st0, J, text)
    if ask_what:
        J = replace(J, risk=False, hopeless=False, strained=True)
    # 이번 턴 시작 시점의 상태로 정해지는 값(판단기에 보낸 [남은 항목]과 같은 기준)
    ask_wish = S.next_wrap_step() == "바람"

    # 살고 싶지 않은지 물었는데 또 의미 없다고 하면 그렇다는 답으로 본다.
    # 위험한 말 뒤 안전하다고 하지 않은 채, 끝내려 하면서 의미 없다고 할 때도 끝내지 않고 위험한 말로 본다.
    leaving = bool(S.wrap) or J.stop or J.wants_close
    risky = J.risk or (J.hopeless and (uc == S.living_asked + 1 or (S.unsettled and leaving)))
    urgent = J.urgent
    if failed:
        risky, level = explicit_risk.assess([text])
        urgent = level == "HIGH"
        # 살고 싶지 않은지 물은 바로 다음 답("응")은 글자만으로 알 수 없어 위험한 말로 본다.
        risky = risky or uc == S.living_asked + 1
    if failed and not risky and S.wrap and S.next_wrap_step() == "끝인사":
        goal = f"아직 끝내지 않기. {S.urgent_goal()}" if S.urgent else HOLD_CLOSE
        held = _finish(S, goal, "끝인사 보류", text, last_noah_text, J, uc, "판단기 실패로 마무리 보류")
        return replace(held, safety_care=bool(S.urgent))

    if urgent:
        S.urgent = 1
    if J.harmed:
        S.harmed = 1

    S.covered |= set(J.covered)
    if _WISH_RE.search(text):
        S.covered.add("바람")
    if J.offer:
        S.signals += 1
    if risky:
        # 정리 제안에 답할 차례였다면 제안은 거둔다(다음 말을 수락으로 읽지 않게). 다시 제안하지는 않는다.
        if S.flow == FLOW_OFFERED:
            S.flow = FLOW_FREE
        if S.wrap:
            S.flow, S.wrap, S.wrap_idx = FLOW_FREE, None, 0
        S.skip_paused_turns(uc)
        goal = SAFETY_AGAIN if S.unsettled else SAFETY
        if S.urgent:
            goal = S.urgent_goal(fresh=urgent, hotline=True)
        S.safety_asked |= set(J.safety_done)
        # 해칠 생각이나 계획, 준비, 가까이 둔 약을 물은 말에 위험한 답을 하면 무엇인지 말하지 않았어도 이 턴에는 급하게 돕는다.
        # 계획이 분명한 것은 아니라서 S.urgent는 세우지 않는다(안전하다고 하면 바로 풀리게).
        admitted = bool(_HARM_ASK_RE.search(last_noah_text or ""))
        if admitted and not S.urgent:
            goal = SAFETY_URGENT
        repeated = S.told and S.unsettled and not S.urgent and not failed and not admitted
        S.risk_at, S.care_over = uc, 0
        S.care_listens = 1  # 번호만 알린 턴은 묻지 않은 턴으로 세어 다음 턴에는 안전을 확인한다.
        if repeated:  # 바로 앞에서 109를 알렸으면 번호를 되풀이하지 않고 안전을 살핀다.
            item = S.next_safety_item()
            if item:
                goal = S.ask_safety(item)
            else:
                goal, S.care_listens, S.care_check = SAFETY_RISK_ASK, 0, 1
        return _safety_decision(S, _not_nothing(S, J, goal), hotline=not repeated)

    if S.had_risk:  # "고마워", "괜찮아졌어"로 잦아든 것은 마무리로 보지 않고, 그만하자고 직접 말했을 때만 묻는다.
        J = replace(J, wrap=J.stop)
    # 급한 위험은 안전하다는 말만으로 풀지 않는다.
    safe = J.safety_ok and (J.secured or not S.urgent)
    if S.harmed and not J.secured:  # 119나 병원에 연결되기 전에는 그만하자고 해도 마무리하지 않는다.
        if S.wrap:
            S.flow, S.wrap, S.wrap_idx = FLOW_FREE, None, 0
        return _safety_care(S, J, safe, failed, text, last_noah_text, uc)
    # 급한 위험에서는 그만하자는 뜻이 분명할 때만 닫는다. 다른 말을 하면 마무리를 거두고 계속 돕는다.
    if S.urgent and not failed and S.next_wrap_step() == "끝인사" and not J.wrap and J.end_ok not in ("예", "아니오"):
        S.flow, S.wrap, S.wrap_idx = FLOW_FREE, None, 0
    if J.strained:
        S.strained_at = uc
    held = False
    if S.strained_lately(uc) and not J.stop:
        J = replace(J, wrap=False)
        # 끝인사 차례면 사용자가 마무리할지에 답한 턴이다. 동의했으면 끝낸다.
        step_now = S.next_wrap_step()
        held = step_now == "마무리" or (step_now == "끝인사" and J.strained and J.end_ok != "예")
    if held:
        if step_now == "끝인사":
            S.strained_refusal = 1
        S.flow, S.wrap, S.wrap_idx, S.declined = FLOW_FREE, None, 0, True
    # 버티는 의미가 없다고 하면 마무리하던 때가 아니어도, 그만하자고 했어도 먼저 살고 싶지 않은지 묻는다.
    ask_living = J.hopeless and not S.unsettled
    ask_first = ask_living or ask_what
    if ask_first:
        J = replace(J, wrap=False, stop=False)
        S.wrap, S.wrap_idx = None, 0
        if ask_living:
            S.living_asked = uc
        else:
            S.what_asked = uc
        if S.flow == FLOW_OFFERED:
            S.flow = FLOW_FREE
    if S.had_risk:
        just_after = uc == S.risk_at + 1
        if failed and just_after:
            S.care_listens = 1
            return _safety_decision(S, S.urgent_goal(hotline=True) if S.urgent else SAFETY_AGAIN)  # 안전 안내에 뭐라고 답했는지 모르니 한 번 더 안내한다.
        if J.wrap and uc >= S.wrap_block_until and S.next_wrap_step() not in ("마무리", "끝인사"):
            S.flow = FLOW_FREE
            S.start_wrap(uc, deep=False)
        elif not S.wrap and S.unsettled and (safe or S.risk_at < uc <= S.risk_at + SAFETY_CARE_TURNS):
            return _safety_care(S, J, safe, failed, text, last_noah_text, uc)
        if safe:
            S.settle(uc)  # 마무리하면서 안전하다고 한 말도 남긴다.

    if S.what_asked >= 0 and not S.had_risk:
        # 사용자가 일 얘기로 답했는데 앞의 말을 다시 꺼내 캐묻지 않게 한다.
        heavy = {k: "" for k in ("read", "thread", "deeper", "insight", "ask") if _HEAVY_HINT_RE.search(getattr(J, k))}
        if heavy:
            J = replace(J, **heavy)
            S.dropped.append("앞의 버틴다는 말")
    read = J.read.strip()
    thread = J.thread.strip()
    if thread and _LINE_RE.search(thread):
        S.dropped.append("이어갈 거리")
        thread = ""
    deeper = J.deeper.strip()
    if deeper and _LINE_RE.search(deeper):
        S.dropped.append("더 들어가 볼 것")
        deeper = ""
    insight = J.insight.strip()
    if S.unsettled:
        deeper = insight = thread = ""  # 안전하다는 말을 듣기 전에는 원래 고민을 이어 묻지 않는다.

    # 짚기: 대화 중 한 번, 5번째 말부터, 직전 깊이/짚기와 한 턴 이상 띄워서.
    use_insight = bool(insight) and S.insight_used < 1 and uc >= 5 and uc - S.deeper_at >= 2
    # 깊이 들어가기: 대화당 2번, 연달아는 안 됨, 첫 두 턴은 제외.
    use_deeper = (
        not use_insight
        and bool(deeper)
        and S.deeper_used < 2
        and uc - S.deeper_at >= 2
        and uc >= 3
    )

    # 짧고 흐린 답이 이어지거나 질문이 연달아 세 번이면 캐묻기를 멈추고 문을 열어 둔다.
    vague_now = len(text) <= 12 and bool(_VAGUE_RE.search(text))
    S.vague = S.vague + 1 if (vague_now and uc >= 2) else 0
    short_now = len(text) < 15
    need_open = (
        uc >= 3
        and not S.unsettled
        and not J.offer
        and S.last_open_at != uc - 1
        and (S.vague >= 2 or (short_now and (J.open or S.q_streak >= 3)))
    )

    memo, step, note = "", "대화", ""

    cancelled = False
    # "마무리할까?"에 더 얘기하겠다고 했을 때만 대화로 돌아간다(끝인사 직전에서만 확인).
    if S.wrap and S.wrap_idx > 0 and S.next_wrap_step() == "끝인사" and J.end_ok == "아니오":
        cancelled = True
        S.end_refusals += 1
        S.wrap = None
        S.wrap_idx = 0
        S.flow = FLOW_FREE
        S.wrap_block_until = uc + 3
        S.declined = True

    just_switched = False
    if not S.wrap:
        if S.flow == FLOW_OFFERED:
            # 싫다고 하지 않았으면 정리로 들어간다(하던 얘기를 이어 가도 수락으로 본다). 판단기가
            # 실패해 답을 모를 때만 자유 대화로 돌아가고, 싫다고 하면 다시 제안하지 않는다.
            if J.want_deep or (not failed and J.accept != "아니오"):
                S.flow, S.deep_at, just_switched = FLOW_DEEP, uc, True
                note = "정리 시작"
            elif J.accept == "아니오":
                S.flow, S.declined = FLOW_FREE, True
                note = "제안 넘김"
            else:
                S.flow = FLOW_FREE
                note = "제안 답 없음"
        elif S.flow == FLOW_FREE and J.want_deep and not held and not ask_first:
            S.flow, S.deep_at, just_switched = FLOW_DEEP, uc, True
            note = "사용자가 먼저 정리 원함"

    # 마무리 밖에서 노아가 마무리를 물었고 사용자가 동의 → 종료 메모(노아가 토큰을 붙여야 끝난다).
    if not S.wrap and J.wants_close and not held and not ask_first:
        parts = [f"이번에 할 것: {_safe_goodbye(S)}", "이모지 없음"] if S.had_risk else []
        return FlowDecision(
            _wrap_memo([*parts, "대화 종료"]), S.to_state(), close_ordered=True, stage="종료 동의", note=note, gives_hotline=S.had_risk
        )

    if ask_living:
        memo, step = f"이번에 할 것: {ASK_LIVING}", "안전 확인"
    elif ask_what:
        memo, step = f"이번에 할 것: {ASK_WHAT_HAPPENED}", "상황 묻기"
    elif (
        uc == S.what_asked + 1
        and not (failed or S.had_risk or S.wrap or J.wrap or J.wants_close or J.strained)
        and S.flow == FLOW_FREE
    ):
        memo, step = _join(f"이번에 할 것: {HEAR_WHAT_HAPPENED}", _thread_memo(thread) if thread else ""), "상황 듣기"
    elif held and J.strained and not S.unsettled:
        memo, step = f"이번에 할 것: {HOLD_STRAINED}", "마무리 보류"
    elif not S.wrap and (S.flow == FLOW_FREE or S.unsettled):
        # 정리하던 중이었어도 안전하다는 말을 듣기 전에는 정리 질문으로 돌아가지 않는다.
        memo, step = _free_turn(
            S, J, text, uc, thread, deeper, insight, use_insight, use_deeper, need_open, cancelled, note
        )
        if S.wrap:
            S.flow = FLOW_FREE
        if cancelled:
            memo = _join("아직 끝내지 않기" if S.unsettled else f"이번에 할 것: {CANCEL_CLOSE}", memo)
            step = "마무리 취소"

    if not S.wrap and S.flow == FLOW_DEEP and not S.unsettled and step == "대화":
        memo, step = _deep_turn(S, J, uc, thread, deeper, insight, use_insight, use_deeper, just_switched)

    # 정리 중 짚기·바람 뒤에 사용자가 새 얘기를 길게 꺼내면, 다음 순서로 넘어가기 전에
    # 한 번 받아서 이어 간다(정리 전체에서 2번까지).
    prev = S.wrap[S.wrap_idx - 1] if S.wrap and S.wrap_idx > 0 else ""
    if (
        S.wrap
        and S.flow == FLOW_DEEP
        and prev in ("핵심", "바람")
        and len(text) >= 25
        and S.wrap_hold < 2
        and thread
    ):
        memo, step = _thread_memo(thread), "정리 중 이어가기"
        S.wrap_hold += 1
    elif S.wrap:
        w = S.next_wrap_step()
        step = w
        goal = WRAP_GOAL[w]
        if S.had_risk and w in ENDING_STEPS:
            goal = _safe_goodbye(S)
        elif w == "마무리" and S.flow != FLOW_DEEP:
            goal = WRAP_CLOSE_SAFE if S.had_risk else WRAP_CLOSE_LIGHT
            if S.urgent:
                goal = _join(WRAP_URGENT, WRAP_CLOSE_URGENT)
        memo = f"이번에 할 것: {goal}"
        if w == "핵심" and insight:
            memo += f" / 짚어 줄 것: {insight}"
        if w == "바람" and ask_wish and J.ask.strip():
            memo += f" / 이렇게 물어보기: {J.ask.strip()}"
        if w == "바람":
            S.asked.add("바람")
        S.wrap_idx += 1

    decision = _finish(S, memo, step, text, last_noah_text, J, uc, note, read=read)
    return replace(decision, safety_care=held or ask_first or (S.unsettled and not S.wrap))


def _safe_goodbye(S: _Flow) -> str:
    return _join(WRAP_URGENT if S.urgent else "", WRAP_END_SAFE, S.pro_care())


def _safety_decision(S: _Flow, goal: str, *, hotline: bool = True) -> FlowDecision:
    return FlowDecision(
        _wrap_memo([f"이번에 할 것: {goal}", "이모지 없음"]), S.to_state(), stage=STAGE_SAFETY, gives_hotline=hotline, safety_care=not hotline
    )


def _safety_care(S, J, safe, failed, text, last_noah_text, uc) -> FlowDecision:
    """안전 안내 뒤 살피는 턴. 정리 제안·질문은 하지 않고, 살필 것은 종류마다 한 번만 묻는다."""
    if safe:
        S.settle(uc)
        goal, stage = AFTER_SAFETY, STAGE_AFTER_SAFETY
    else:
        S.safety_asked |= set(J.safety_done)
        item = "" if failed or S.urgent else S.next_safety_item()
        if J.strained and item != "계획":
            item = ""  # 지금도 그 생각이 드는지부터 확인한다.
        stage = STAGE_SAFETY_CARE
        if item:
            goal = S.ask_safety(item)
        elif S.urgent:
            goal = S.urgent_goal()
        elif not S.care_stays and not J.strained and not S.told:
            goal = _join(SAFETY_CARE_STAY, S.pro_care())
            S.care_stays, S.care_listens = 1, 0
        else:
            goal = S.listen_or_check(SAFETY_CARE_FOLLOW, J.strained or not S.care_stays)
        goal = _not_nothing(S, J, goal)
    decision = _finish(S, f"이번에 할 것: {goal}", stage, text, last_noah_text, J, uc, "")
    return replace(decision, safety_care=stage == STAGE_SAFETY_CARE)


def _not_nothing(S: _Flow, J: JudgeResult, goal: str) -> str:
    """급한 위험에서는 119·안전 돕기가 먼저라 붙이지 않는다."""
    return _join(NOT_NOTHING, goal) if J.seeks_ok and not S.urgent else goal


def _free_turn(S, J, text, uc, thread, deeper, insight, use_insight, use_deeper, need_open, cancelled, note):
    max_t = max(1, FLOW_MAX_TURNS)
    memo, step = "", "대화"
    cap_ok = uc >= S.wrap_block_until and uc - S.risk_at > SAFETY_CARE_TURNS and not S.urgent and not S.strained_lately(uc)

    if (
        not cancelled
        and J.offer
        and not S.declined
        and not S.unsettled
        and S.offers < 1
        and uc >= FLOW_OFFER_MIN_USER_COUNT
    ):
        memo, step = f"이번에 할 것: {OFFER}", "정리 제안"
        S.flow = FLOW_OFFERED
        S.offers += 1
    elif J.wrap and uc >= 3 and uc >= S.wrap_block_until:
        S.start_wrap(uc, deep=False, stop=J.stop)
    # 상한은 두 단계. 상한(기본 14)엔 사용자가 짧게 답할 때만 마무리를 묻고,
    # 상한+8에서만 노아가 먼저 끝낸다.
    elif cap_ok and uc >= max_t + FORCE_END_EXTRA_TURNS:
        S.start_wrap(uc, deep=False, forced=True)
    elif cap_ok and uc >= max_t and len(text) < 15 and not J.offer:
        S.start_wrap(uc, deep=False)
    elif note == "제안 넘김":
        memo, step = f"이번에 할 것: {DECLINED}", "제안 넘김 후"
        S.q_streak = 0
    elif uc == 1:
        memo = f"이번에 할 것: {FIRST_HI if (_GREETING_RE.search(text) and len(text) <= 12) else FIRST_MOOD}"
        step = "첫 말"
    elif need_open and not cancelled:
        memo, step = f"이번에 할 것: {OPEN}", "문 열기"
        S.q_streak = 0
        S.vague = 0
        S.last_open_at = uc
    elif use_insight and S.signals >= 1 and not cancelled:
        memo, step = f"짚어 줄 것: {insight}", "핵심 짚기"
        S.insight_used += 1
        S.insight_at = uc
        S.deeper_at = uc
        S.q_streak = 0
    elif use_deeper and not cancelled:
        memo, step = f"더 들어가 볼 것: {deeper}", "깊이"
        S.deeper_used += 1
        S.deeper_at = uc
        S.q_streak += 1
    elif S.unsettled:
        goal = S.urgent_goal() if S.urgent else S.listen_or_check(SAFETY_CARE_NOW, J.strained)
        memo, step = f"이번에 할 것: {_not_nothing(S, J, goal)}", STAGE_SAFETY_NOW
        S.q_streak = 0
    else:
        memo = _thread_memo(thread) if thread else ""
        S.q_streak = S.q_streak + 1 if thread else 0
    return memo, step


def _deep_turn(S, J, uc, thread, deeper, insight, use_insight, use_deeper, just_switched):
    """정리 중 우선순위: 짚기(한 번) → 물어볼 것 → 더 들어가 볼 것 → 이어갈 거리."""
    remaining = [i for i in ORDER_DEEP if i not in S.covered and i not in S.asked]
    has_next = any(i not in S.covered and i not in S.asked for i in ORDER_AUTO)
    ask = J.ask.strip()
    ask_ok = bool(ask) and J.ask_item in remaining
    timed_out = S.deep_at >= 0 and uc - S.deep_at > FLOW_DEEP_MAX_TURNS

    if not has_next or timed_out:
        S.start_wrap(uc, deep=True)
        return "", "대화"
    if not just_switched and use_insight:
        S.insight_used += 1
        S.insight_at = uc
        S.deeper_at = uc
        return f"짚어 줄 것: {insight}", "핵심 짚기"
    if ask_ok:
        S.asked.add(J.ask_item)
        return f"물어볼 것: {ask} ({ASK_HINT})", f"단계: {J.ask_item}"
    if not just_switched and use_deeper:
        S.deeper_used += 1
        S.deeper_at = uc
        return f"더 들어가 볼 것: {deeper}", "깊이"
    if thread:
        return _thread_memo(thread), "이어가기"
    return "", "이어가기"


def _thread_memo(thread: str) -> str:
    return f"이어갈 거리: {thread} ({THREAD_NO_GUESS})"


def _finish(S, memo, step, text, last_noah_text, J, uc, note, *, read: str = "") -> FlowDecision:
    # 잘못 읽힐 수 있는 말이면 판단기가 읽은 뜻을 맨 앞에(끝인사 제외).
    if read and step not in ENDING_STEPS:
        memo = _join(f"읽기: {read}", memo)
    ending = step in ENDING_STEPS
    avoid = endings_in(last_noah_text) if uc > 1 else []
    if avoid:
        memo = _join(memo, f"이번엔 {', '.join(f'~{k}' for k in avoid)} 쓰지 않기")
    emoji_ok = not S.had_risk and (uc <= 2 or step in ("마무리", "끝인사", "먼저끝내기"))
    memo = _join(memo, "이모지 하나" if emoji_ok else "이모지 없음")
    if ending:
        memo = _join(memo, "대화 종료")
        S.flow = FLOW_DONE
        S.wrap, S.wrap_idx = None, 0
    return FlowDecision(
        memo=_wrap_memo([memo]) if memo else "",
        state=S.to_state(),
        close_ordered=ending,
        force_close=ending,
        stage=f"마무리:{step}" if step in _WRAP_STEPS else step,
        note=note,
        dropped=tuple(S.dropped),
        avoid_endings=tuple(avoid),
        gives_hotline=(ending and S.had_risk) or (step == "마무리" and bool(S.urgent)),
    )
