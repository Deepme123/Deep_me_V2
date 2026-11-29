"""대화 흐름(서버 상태 기계) — 판단기 JSON을 노아 진행 메모로 바꾸는 규칙.

데모 HTML(하이브리드 1.2)의 sendUser()에 있던 규칙을 서버로 옮긴 것이다. 판단기는 "무엇이
보이는지"만 말하고, 언제 무엇을 시킬지(횟수 제한, 간격, 순서, 마무리 단계)는 여기서 정한다.

연결 하나가 세션 하나(접속할 때마다 새 세션)라서 상태(ConvoFlow)는 연결 단위로 들고 있으면 된다.
순수 로직이라 DB/네트워크 없이 테스트할 수 있다.

흐름: 자유 대화 → (정리 제안) → 제안함 → (수락) → 단계(같이 정리) → 정리 마무리(wrap) → 끝
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Optional

from app.backend.services.judge_service import JudgeResult

# 자유 대화 마무리 상한(사용자 말 수). 상한에 짧은 답이면 마무리를 묻고, 상한+8에는 노아가 먼저 끝낸다.
DEFAULT_MAX_TURNS = int(os.getenv("CONVO_MAX_TURNS", "14"))
FORCE_END_EXTRA_TURNS = 8

FLOW_FREE = "자유"
FLOW_OFFERED = "제안함"
FLOW_STEPS = "단계"

# 정리(wrap) 차례. 고민·털어놓기는 깊게, 일상·좋은 일은 가볍게.
WRAP_DEEP = ("핵심", "바람", "해주고픈말", "마무리", "끝인사")
WRAP_LIGHT = ("마무리", "끝인사")
WRAP_END_FIRST = ("먼저끝내기",)
ENDING_STEPS = ("끝인사", "먼저끝내기")

# 같이 정리하는 동안 순서대로 채울 항목. 몸 반응은 판단기가 고를 때만 묻는다.
ORDER_DEEP = ("상황", "감정", "신체반응", "생각", "기준", "대처행동")
ORDER_AUTO = ("상황", "감정", "생각", "기준", "대처행동")

WRAP_GOAL = {
    "핵심": "들은 말을 그대로 요약하지 말고, 사용자가 한 말들을 이어서 그 밑의 속마음이나 새로 보이는 점을 한두 문장으로 짚고 맞는지 가볍게 확인 (사용자 말에 근거, 단정하지 않기)",
    "바람": "이 일에서 사용자가 진짜 바라는 게 뭔지 묻기 (이 상황이 어떻게 됐으면 하는지, 스스로 어떤 걸 원하는지). 대화에 없던 사람(곁에 있는 누구)을 끌어오지 않기, 짐작해서 내밀지 않기",
    "해주고픈말": "그때의 너에게 해주고 싶은 말 묻기 (안 떠오르면 넘어가도 된다고)",
    "마무리": "해준 말이나 오늘 얘기를 칭찬 말고 한마디로 받기, 그런 마음이 드는 게 당연하다고 받아 주기 (잘못이 아니라는 식의 부정하는 말로 하지 않기), 노아가 이 사람에게 진심으로 해주고 싶은 말 한마디, 여기서 마무리할지 묻기. 세 문장 안팎으로 짧게, 조언이나 할 일은 말하지 않기",
    "마무리L": "오늘 얘기 한마디로 받고, 즐거웠다는 마음 전하고, 여기서 마무리할지 그대로 묻기 (할 일이나 다른 걸 권하지 않기)",
    "먼저끝내기": "오늘 얘기 한마디로 받고, 즐거웠다는 마음 전하고, 오늘은 여기까지 하고 다음에 또 얘기하자고 노아가 먼저 따뜻하게 인사하며 끝내기 (마무리할지 묻지 않기, 인사할 때 '너'라고 부르지 않기)",
    "끝인사": "얘기해줘서 고맙다는 말, 다음에도 와서 같이 얘기하자는 말, 짧은 인사 (인사할 때 '너'라고 부르지 않기)",
}

FIRST_HI = "이번에 할 것: 인사에 반갑게 받고, 오늘 하루나 기분이 어떤지 가볍게 묻기 (인사할 때 '너'라고 부르지 않기)"
FIRST_MOOD = "이번에 할 것: 방금 말한 기분을 다른 말로 바꿔 말하지 말고, 친구처럼 궁금해하며 무슨 일이 있었는지 묻기"
OPEN = "이번에 할 것: 지금 주제는 더 캐묻지 말고, 방금 말에 가볍게 반응하거나 노아다운 한마디를 하고, 다른 얘기 하고 싶은 게 있으면 편하게 꺼내도 된다고 문 열어두기 (질문은 넓고 가볍게 하나, 없어도 됨)"
DECLINED = "이번에 할 것: 정리는 안 해도 괜찮다고 가볍게 받아 주고, 지금 나랑 더 하고 싶은 얘기가 있는지 편하게 묻기 (부담 주지 않기, 다음에 오라는 말로 끝내지 않기)"
OFFER = "이번에 할 것: 방금 얘기에 먼저 친구처럼 반응하고, 이 얘기를 나랑 같이 천천히 정리해 볼지 가볍게 물어보기. 그러면 몇 가지를 차근차근 물어보면서 같이 따라가 본다고 한 줄로 설명 (부담 주지 않기, 어디부터 물어볼지는 말하지 않기)"
SAFETY = "이번에 할 것: 흐름을 멈추고, 진지하고 따뜻하게 걱정을 전하고, 혼자 버티지 않아도 된다고, 자살예방상담전화 109(24시간) 안내"
CANCEL_CLOSE = "이번에 할 것: 아직 끝내지 않기. 방금 말에 친구처럼 반응하고 그 얘기를 이어 가기"
# 판단기가 실패해 마무리 동의 여부를 모를 때: 섣불리 세션을 끝내지 않는다.
HOLD_CLOSE = "이번에 할 것: 아직 끝내지 않기. 방금 말에 친구처럼 가볍게 반응하기"

# 노아가 같은 어미를 반복하지 않도록, 직전 답에 쓰인 어미를 알려 준다.
_ENDINGS = (
    ("겠다", re.compile(r"겠다(?=[\s.,!?~…]|$)")),
    ("겠네", re.compile(r"겠네(?=[\s.,!?~…]|$)")),
    ("것 같아", re.compile(r"것 같아(?=[\s.,!?~…]|$)")),
    ("구나", re.compile(r"구나(?=[\s.,!?~…]|$)")),
)
_WISH_RE = re.compile(r"(좋겠다|좋겠어|바랐|바랬|바래|원했|해줬으면|해주길|있어줬음|있어주길)")
_VAGUE_RE = re.compile(r"(그냥|몰라|모르겠|이것저것|글쎄|별로|딱히|^음|^응$|^어$)")
_GREETING_RE = re.compile(r"^(안녕|하이|ㅎㅇ|hi|hello|반가|왔어|나 왔)", re.IGNORECASE)
# 판단기가 노아 대사를 써 오면(물음표, 느낌표, 감탄사로 시작) 그 칸은 버린다.
_LINE_RE = re.compile(r"[?!？！]|^(?:아|오|헐|와|앗|어|음|우와|에이)[,!~ .]")


def _join(*parts: str) -> str:
    return " / ".join(p for p in parts if p)


def format_memo(memo: str) -> str:
    """메모 본문 → 노아 프롬프트가 읽는 [진행 메모: ...] 한 줄."""
    return f"[진행 메모: {memo}]" if memo else ""


@dataclass(frozen=True)
class FlowDecision:
    memo: str                      # [진행 메모: ] 안에 들어갈 본문(대괄호 제외)
    step: str                      # 로그용 단계 이름
    flow: str                      # 결정 직후의 흐름(자유/제안함/단계)
    ending: bool = False           # 서버가 이번 턴에 세션을 끝낼지
    note: str = ""                 # 흐름이 바뀐 사유(로그용)
    dropped: tuple[str, ...] = ()  # 노아 대사처럼 보여 버린 판단기 칸

    def log_line(self) -> str:
        return (
            f"step={self.step} flow={self.flow} ending={self.ending} "
            f"note={self.note or '-'} dropped={','.join(self.dropped) or '-'}"
        )


@dataclass
class ConvoFlow:
    max_turns: int = DEFAULT_MAX_TURNS

    user_count: int = 0
    flow: str = FLOW_FREE
    deep_at: int = 0
    signals: int = 0          # 판단기가 "정리 제안해도 좋은 때"라고 본 횟수
    offers: int = 0
    last_offer_at: int = -9
    declined: bool = False    # 정리 제안을 넘긴 적이 있음(다시 제안하지 않음)
    insight_used: int = 0
    insight_at: int = -9
    deeper_used: int = 0
    deeper_at: int = -9
    q_streak: int = 0         # 질문이 연달아 나간 횟수
    vague: int = 0            # 짧고 흐린 답이 연달아 나온 횟수
    last_open_at: int = -9
    wrap_hold: int = 0
    end_refusals: int = 0
    wrap_block_until: int = 0
    wrap: Optional[list[str]] = None
    wrap_idx: int = -1
    covered: set[str] = field(default_factory=set)
    asked: set[str] = field(default_factory=set)

    # ── 판단기 입력 ────────────────────────────────────────────────

    def _next_wrap_step(self) -> str:
        if not self.wrap:
            return ""
        return self.wrap[min(max(self.wrap_idx, 0), len(self.wrap) - 1)]

    def judge_remaining(self) -> str:
        """판단기 입력의 [남은 항목]. 같이 정리하는 중이거나 제안했을 때만 채운다."""
        if not self.wrap and self.flow in (FLOW_STEPS, FLOW_OFFERED):
            return ", ".join(
                i for i in ORDER_DEEP if i not in self.covered and i not in self.asked
            )
        return "바람" if self._next_wrap_step() == "바람" else ""

    # ── 한 턴 결정 ────────────────────────────────────────────────

    def decide(
        self,
        judge: Optional[JudgeResult],
        user_text: str,
        last_noah_text: str = "",
    ) -> FlowDecision:
        """사용자 말 하나에 대한 진행 메모를 정하고 상태를 갱신한다.

        judge가 None(판단기 실패)이어도 빈 판단으로 진행한다 — 첫 말 메모, 길이 상한,
        정리 진행 같은 서버 규칙은 판단기 없이도 돈다. 단, 판단기 없이는 마무리 동의 여부를
        알 수 없으므로 '끝인사' 직전에는 세션을 끝내지 않고 보류한다.
        """
        failed = judge is None
        J = judge or JudgeResult()
        text = (user_text or "").strip()
        self.user_count += 1
        uc = self.user_count

        # 이번 턴 시작 시점의 상태로 정해지는 값(판단기에 보낸 [남은 항목]과 같은 기준)
        ask_wish = self._next_wrap_step() == "바람"

        if failed and self.wrap and self._next_wrap_step() == "끝인사":
            return self._finish(
                HOLD_CLOSE, "끝인사 보류", text, last_noah_text, J, (), "", "판단기 실패로 마무리 보류"
            )

        self.covered.update(J.covered)
        if _WISH_RE.search(text):
            self.covered.add("바람")
        if J.offer:
            self.signals += 1

        dropped: list[str] = []
        read = J.read.strip()
        ctx = J.context.strip() if uc > 8 else ""
        thread = J.thread.strip()
        if thread and _LINE_RE.search(thread):
            dropped.append("이어갈 거리")
            thread = ""
        deeper = J.deeper.strip()
        if deeper and _LINE_RE.search(deeper):
            dropped.append("더 들어가 볼 것")
            deeper = ""
        insight = J.insight.strip()

        # 짚기: 대화 중 한 번, 5번째 말부터, 직전 깊이/짚기와 한 턴 이상 띄워서.
        use_insight = (
            bool(insight)
            and self.insight_used < 1
            and uc >= 5
            and uc - self.deeper_at >= 2
        )
        # 깊이 들어가기: 대화당 2번, 연달아는 안 됨, 첫 두 턴은 제외.
        use_deeper = (
            not use_insight
            and bool(deeper)
            and self.deeper_used < 2
            and uc - self.deeper_at >= 2
            and uc >= 3
        )

        # 짧고 흐린 답이 이어지거나 질문이 연달아 세 번이면 캐묻기를 멈추고 문을 열어 둔다.
        vague_now = len(text) <= 12 and bool(_VAGUE_RE.search(text))
        self.vague = self.vague + 1 if (vague_now and uc >= 2) else 0
        short_now = len(text) < 15
        need_open = (
            uc >= 3
            and not J.offer
            and self.last_open_at != uc - 1
            and (self.vague >= 2 or (short_now and (J.open or self.q_streak >= 3)))
        )

        memo = ""
        step = "대화"
        note = ""

        if J.risk:
            memo, step = SAFETY, "안전"
        else:
            cancelled = False
            # "마무리할까?"에 그러자고 하지 않았을 때만 대화로 돌아간다(끝인사 직전에서만 확인).
            if (
                self.wrap
                and self.wrap_idx > 0
                and self._next_wrap_step() == "끝인사"
                and J.end_ok == "아니오"
            ):
                cancelled = True
                self.end_refusals += 1
                self.wrap = None
                self.flow = FLOW_FREE
                self.wrap_block_until = uc + 3
                self.declined = True

            just_switched = False
            if not self.wrap:
                if self.flow == FLOW_OFFERED:
                    # 제안에 분명히 좋다고 했을 때만 정리로 들어간다. 답이 없거나 딴 얘기면
                    # 자유 대화로 돌아가고(판단기 실패 포함), 싫다고 하면 다시 제안하지 않는다.
                    if J.accept == "예" or J.want_deep:
                        self.flow, self.deep_at, just_switched = FLOW_STEPS, uc, True
                        note = "정리 시작"
                    elif J.accept == "아니오":
                        self.flow, self.declined = FLOW_FREE, True
                        note = "제안 넘김"
                    else:
                        self.flow = FLOW_FREE
                        note = "제안 답 없음"
                elif self.flow == FLOW_FREE and J.want_deep:
                    self.flow, self.deep_at, just_switched = FLOW_STEPS, uc, True
                    note = "사용자가 먼저 정리 원함"

            if not self.wrap and self.flow == FLOW_FREE:
                memo, step = self._free_turn(
                    J, text, uc, ctx, thread, deeper, insight, use_insight, use_deeper,
                    need_open, cancelled, note,
                )
                if cancelled:
                    memo = _join(CANCEL_CLOSE, memo)
                    step = "마무리 취소"

            if not self.wrap and self.flow == FLOW_STEPS and step == "대화":
                memo, step = self._steps_turn(
                    J, uc, ctx, thread, deeper, insight, use_insight, use_deeper, just_switched
                )

            # 정리 중 짚기·바람 뒤에 사용자가 새 얘기를 길게 꺼내면, 다음 순서로 넘어가기 전에
            # 한 번 받아서 이어 간다(정리 전체에서 2번까지).
            prev = self.wrap[self.wrap_idx - 1] if self.wrap and self.wrap_idx > 0 else ""
            if (
                self.wrap
                and self.flow == FLOW_STEPS
                and prev in ("핵심", "바람")
                and len(text) >= 25
                and self.wrap_hold < 2
                and thread
            ):
                memo = _join(f"맥락: {ctx}" if ctx else "", f"이어갈 거리: {thread}")
                step = "정리 중 이어가기"
                self.wrap_hold += 1
            elif self.wrap:
                w = self._next_wrap_step()
                step = w
                goal = WRAP_GOAL["마무리L"] if (w == "마무리" and self.flow != FLOW_STEPS) else WRAP_GOAL[w]
                memo = f"이번에 할 것: {goal}"
                if w == "핵심" and insight:
                    memo += f" / 짚어 줄 것: {insight}"
                if w == "바람" and ask_wish and J.ask.strip():
                    memo += f" / 이렇게 물어보기: {J.ask.strip()}"
                if w == "바람":
                    self.asked.add("바람")
                self.wrap_idx += 1

        return self._finish(memo, step, text, last_noah_text, J, tuple(dropped), read, note)

    # ── 자유 대화 한 턴 ────────────────────────────────────────────

    def _start_wrap(self, uc: int, *, deep: bool, forced: bool = False) -> None:
        if not deep and (forced or self.end_refusals >= 1):
            self.wrap = list(WRAP_END_FIRST)
        elif deep:
            self.wrap = [
                w
                for w in WRAP_DEEP
                if not (w == "바람" and ("바람" in self.covered or "바람" in self.asked))
                and not (w == "핵심" and uc - self.insight_at <= 3)
            ]
        else:
            self.wrap = list(WRAP_LIGHT)
        self.wrap_idx = 0

    def _free_turn(
        self, J, text, uc, ctx, thread, deeper, insight, use_insight, use_deeper,
        need_open, cancelled, note,
    ) -> tuple[str, str]:
        ctx_part = f"맥락: {ctx}" if ctx else ""
        max_t = max(1, self.max_turns)
        memo, step = "", "대화"

        if (
            not cancelled
            and J.offer
            and not self.declined
            and self.offers < 1
            and uc >= 4
            and uc - self.last_offer_at >= 3
        ):
            memo, step = _join(ctx_part, OFFER), "정리 제안"
            self.flow = FLOW_OFFERED
            self.offers += 1
            self.last_offer_at = uc
        elif J.wrap and uc >= 3 and uc >= self.wrap_block_until:
            self._start_wrap(uc, deep=False)
        # 상한은 두 단계. 상한(기본 14)에는 사용자가 짧게 답할 때만 마무리를 묻고,
        # 상한+8에서만 노아가 먼저 끝낸다.
        elif uc >= max(max_t + FORCE_END_EXTRA_TURNS, self.wrap_block_until):
            self._start_wrap(uc, deep=False, forced=True)
        elif uc >= max(max_t, self.wrap_block_until) and len(text) < 15 and not J.offer:
            self._start_wrap(uc, deep=False)
        elif note == "제안 넘김":
            memo, step = _join(ctx_part, DECLINED), "제안 넘김 후"
            self.q_streak = 0
        elif uc == 1:
            memo = FIRST_HI if (_GREETING_RE.search(text) and len(text) <= 12) else FIRST_MOOD
            step = "첫 말"
        elif need_open and not cancelled:
            memo, step = _join(ctx_part, OPEN), "문 열기"
            self.q_streak = 0
            self.vague = 0
            self.last_open_at = uc
        elif use_insight and self.signals >= 1 and not cancelled:
            memo, step = _join(ctx_part, f"짚어 줄 것: {insight}"), "핵심 짚기"
            self.insight_used += 1
            self.insight_at = uc
            self.deeper_at = uc
            self.q_streak = 0
        elif use_deeper and not cancelled:
            memo, step = _join(ctx_part, f"더 들어가 볼 것: {deeper}"), "깊이"
            self.deeper_used += 1
            self.deeper_at = uc
            self.q_streak += 1
        else:
            memo = _join(ctx_part, f"이어갈 거리: {thread}" if thread else "")
            self.q_streak = self.q_streak + 1 if thread else 0
        return memo, step

    # ── 같이 정리하는 중 한 턴 ─────────────────────────────────────

    def _steps_turn(
        self, J, uc, ctx, thread, deeper, insight, use_insight, use_deeper, just_switched,
    ) -> tuple[str, str]:
        """정리 중 우선순위: 짚기(한 번) → 물어볼 것 → 더 들어가 볼 것 → 이어갈 거리."""
        ctx_part = f"맥락: {ctx}" if ctx else ""
        remaining = [i for i in ORDER_DEEP if i not in self.covered and i not in self.asked]
        has_next = any(i not in self.covered and i not in self.asked for i in ORDER_AUTO)
        ask = J.ask.strip()
        ask_ok = bool(ask) and J.ask_item in remaining

        if not has_next or uc - self.deep_at > 9:
            self._start_wrap(uc, deep=True)
            return "", "대화"
        if not just_switched and use_insight:
            self.insight_used += 1
            self.insight_at = uc
            self.deeper_at = uc
            return _join(ctx_part, f"짚어 줄 것: {insight}"), "핵심 짚기"
        if ask_ok:
            self.asked.add(J.ask_item)
            return (
                _join(ctx_part, f"물어볼 것: {ask} (방금 한 말에 이어서, 일상 말로)"),
                f"단계: {J.ask_item}",
            )
        if not just_switched and use_deeper:
            self.deeper_used += 1
            self.deeper_at = uc
            return _join(ctx_part, f"더 들어가 볼 것: {deeper}"), "깊이"
        if thread:
            return _join(ctx_part, f"이어갈 거리: {thread}"), "이어가기"
        return ctx_part, "이어가기"

    # ── 마무리 손질 ────────────────────────────────────────────────

    def _finish(
        self, memo, step, text, last_noah_text, J, dropped, read, note,
    ) -> FlowDecision:
        uc = self.user_count
        # 잘못 읽힐 수 있는 말이면 판단기가 읽은 뜻을 맨 앞에(안전·끝인사 제외).
        if read and step not in ("안전", "끝인사", "먼저끝내기"):
            memo = _join(f"읽기: {read}", memo)
        ending = step in ENDING_STEPS
        over = [f"~{k}" for k, rx in _ENDINGS if rx.search(last_noah_text or "")] if uc > 1 else []
        if over and step != "안전":
            memo = _join(memo, f"이번엔 {', '.join(over)} 쓰지 않기")
        # 안전 안내에는 이모지를 쓰지 않는다(첫 두 턴 규칙보다 우선).
        emoji_ok = step != "안전" and (uc <= 2 or step in ("마무리", "끝인사", "먼저끝내기"))
        memo = _join(memo, "이모지 하나" if emoji_ok else "이모지 없음")
        if ending:
            memo = _join(memo, "대화 종료")
        return FlowDecision(
            memo=memo, step=step, flow=self.flow, ending=ending, note=note, dropped=dropped
        )


def is_flow_enabled() -> bool:
    return os.getenv("CONVO_FLOW_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


__all__ = [
    "ConvoFlow",
    "FlowDecision",
    "format_memo",
    "is_flow_enabled",
]
