"""판단기(judge) — 노아 응답 전에 대화 전체를 보고 '진행 메모'를 만든다.

노아는 최근 몇 턴만 보지만 판단기는 대화 전체를 본다. 판단기 프롬프트
(resources/judge_prompt.txt, /prompts/judge로 테스트 서버에서 튜닝)가 JSON만 내면,
여기서 파싱해 노아 프롬프트가 정의한 [진행 메모: ...] 한 줄로 바꿔 사용자 메시지 끝에 붙인다.

판단기는 보조 장치라 어떤 실패(타임아웃, 잘못된 JSON, 프롬프트 없음)에서도 예외를
밖으로 내지 않고 None/빈 메모를 돌려줘 채팅이 항상 정상 동작하게 한다.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import replace
from typing import Any, Iterable, Optional

from app.core.llm import LLMMessage, LLMRequestOptions
from app.core.llm.providers import get_judge_provider
from app.backend.services.convo_flow import (  # noqa: F401  (ws/테스트가 여기서 가져다 쓴다)
    STAGE_SAFETY,
    FLOW_DEEP,
    FLOW_DEEP_MAX_TURNS,
    FLOW_DONE,
    FLOW_FREE,
    FLOW_OFFER_MIN_USER_COUNT,
    FLOW_OFFERED,
    REQUIRED_ITEMS,
    FlowDecision,
    decide_flow,
    default_flow_state,
    in_guided_flow,
    normalize_flow_state,
    remaining_items,
)
from app.backend.services.judge_types import CARD_ITEMS, SAFETY_ITEMS, JudgeResult

logger = logging.getLogger(__name__)

# 판단기는 매 턴 노아 응답 앞에서 동기로 돈다. 추론 모델은 보이지 않는 추론 토큰도 출력 토큰
# 상한을 함께 쓰므로, JSON이 중간에 잘려 파싱에 실패하지 않도록 넉넉하게 둔다.
JUDGE_TIMEOUT_SEC = float(os.getenv("JUDGE_TIMEOUT_SEC", "20"))
JUDGE_MAX_TOKENS = int(os.getenv("JUDGE_MAX_TOKENS", "3000"))
# 판단기 호출에만 쓰는 reasoning effort(비우면 LLM_REASONING_EFFORT). 데모는 low.
JUDGE_REASONING_EFFORT = (os.getenv("JUDGE_REASONING_EFFORT") or "").strip().lower() or None
# 입력 길이 상한(최근 N개 발화). 대화 전체를 보되 비용 폭주만 막는다.
JUDGE_MAX_MESSAGES = int(os.getenv("JUDGE_MAX_MESSAGES", "80"))

def judge_model() -> Optional[str]:
    """JUDGE_MODEL이 있으면 채팅 모델(LLM_MODEL) 대신 쓴다."""
    return (os.getenv("JUDGE_MODEL") or "").strip() or None


def _s(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _b(value: Any) -> bool:
    return value is True


def _picked(value: Any, allowed: tuple[str, ...]) -> tuple[str, ...]:
    """목록에서 정해 둔 이름만 남긴다."""
    return tuple(v for v in (value if isinstance(value, list) else []) if isinstance(v, str) and v in allowed)


def parse_judge_output(text: str) -> Optional[JudgeResult]:
    """모델 출력에서 JSON 객체를 꺼내 JudgeResult로 정규화한다. 실패 시 None."""
    if not text:
        return None
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return JudgeResult(
        read=_s(data.get("read")),
        context=_s(data.get("context")),
        thread=_s(data.get("thread")),
        deeper=_s(data.get("deeper")),
        open=_b(data.get("open")),
        insight=_s(data.get("insight")),
        offer=_b(data.get("offer")),
        want_deep=_b(data.get("want_deep")),
        accept=_s(data.get("accept")),
        end_ok=_s(data.get("end_ok")),
        ask_item=_s(data.get("ask_item")),
        ask=_s(data.get("ask")),
        covered=_picked(data.get("covered"), CARD_ITEMS),
        wrap=_b(data.get("wrap")),
        stop=_b(data.get("stop")),
        risk=_b(data.get("risk")) or _b(data.get("urgent")),
        urgent=_b(data.get("urgent")),
        harmed=_b(data.get("harmed")),
        strained=_b(data.get("strained")) or _b(data.get("hopeless")),
        hopeless=_b(data.get("hopeless")),
        seeks_ok=_b(data.get("seeks_ok")),
        safety_done=_picked(data.get("safety_done"), SAFETY_ITEMS),
        secured=_b(data.get("secured")),
        safety_ok=_b(data.get("safety_ok")),
    )


def build_judge_input(
    conversation: list[tuple[str, str]],
    covered: Iterable[str] = frozenset(),
    asked: Iterable[str] = frozenset(),
    remaining: Iterable[str] = (),
) -> str:
    """판단기 입력: [카드 항목] (+[남은 항목]) + [대화](마지막 줄이 사용자가 방금 한 말).

    항목 상태는 판단기 프롬프트 정의대로 나옴 / 물어봤지만 답 없음 / 아직.
    [남은 항목]은 같이 정리하는 중이거나 정리를 제안했을 때만 넣는다.
    """
    covered_set, asked_set = set(covered), set(asked)

    def _status(name: str) -> str:
        if name in covered_set:
            return "나옴"
        if name in asked_set:
            return "물어봤지만 답 없음"
        return "아직"

    items = ", ".join(f"{name}({_status(name)})" for name in CARD_ITEMS)
    head = f"[카드 항목]\n{items}\n\n"
    remaining_list = [r for r in remaining if r]
    if remaining_list:
        head += f"[남은 항목]\n{', '.join(remaining_list)}\n\n"
    recent = conversation[-JUDGE_MAX_MESSAGES:]
    lines = [
        f"{'사용자' if role == 'user' else '노아'}: {text}" for role, text in recent if text
    ]
    return head + "[대화]\n" + "\n".join(lines)


def run_judge(
    judge_prompt: str,
    conversation: list[tuple[str, str]],
    covered: Iterable[str] = frozenset(),
    asked: Iterable[str] = frozenset(),
    remaining: Iterable[str] = (),
) -> Optional[JudgeResult]:
    """판단기를 1회 호출한다(동기, 블로킹 — 호출 측에서 스레드/타임아웃 처리). 실패 시 None."""
    if not judge_prompt or not conversation:
        return None
    try:
        provider = get_judge_provider()
        text = provider.generate_text(
            messages=[
                LLMMessage(role="system", content=judge_prompt),
                LLMMessage(
                    role="user",
                    content=build_judge_input(conversation, covered, asked, remaining),
                ),
            ],
            options=LLMRequestOptions(
                model=judge_model(),
                temperature=0.0,
                max_tokens=JUDGE_MAX_TOKENS,
                timeout_sec=JUDGE_TIMEOUT_SEC,
                reasoning_effort=JUDGE_REASONING_EFFORT,
            ),
        )
    except Exception:
        logger.exception("[Judge] call failed")
        return None
    result = parse_judge_output(text)
    if result is None:
        logger.warning("[Judge] unparsable output | len=%s", len(text or ""))
    return result


def _base_parts(result: JudgeResult) -> list[str]:
    """자유 대화용 기본 메모 조각(읽기 + 짚어 줄 것/더 들어가 볼 것)."""
    parts: list[str] = []
    if result.read:
        parts.append(f"읽기: {result.read}")
    if not result.open:
        if result.insight:
            parts.append(f"짚어 줄 것: {result.insight}")
        else:
            probe = result.deeper or result.thread
            if probe:
                parts.append(f"더 들어가 볼 것: {probe}")
    return parts


def _wrap_memo(parts: list[str]) -> str:
    return f"[진행 메모: {' / '.join(parts)}]" if parts else ""


def build_progress_memo(result: Optional[JudgeResult], *, add_emoji: bool = False) -> str:
    """JudgeResult → 노아 프롬프트의 [진행 메모: ...] 한 줄. 전할 게 없으면 빈 문자열.

    노아 프롬프트가 정의한 메모 종류(읽기/더 들어가 볼 것/짚어 줄 것/이모지/대화 종료)만 쓴다.
    - risk: 메모 없음(노아의 안전 규칙이 메모보다 우선한다).
    - 마무리 동의(end_ok=예): 대화 종료 메모만.
    - open: 캐묻지 않으므로 읽기만 전한다.
    - 짚어 줄 것은 확인 질문("맞아?")을 포함하므로 같은 턴에 더 들어가 볼 것과 같이 내지 않는다.
    """
    if result is None or result.risk:
        return ""
    if result.wants_close:
        return "[진행 메모: 대화 종료]"
    parts = _base_parts(result)
    if add_emoji:
        parts.append("이모지 하나")
    return _wrap_memo(parts)


# ──────────────────────────────────────────────────────────────────────────────
# 데모 1.2 대화 흐름: 상태 기계는 convo_flow, 여기서는 노아가 못 보는 앞 이야기(context)만 얹는다.


def count_user_messages(conversation: list[tuple[str, str]]) -> int:
    return sum(1 for role, text in conversation if role == "user" and text)


# 노아 프롬프트에 없는 조각이라 문구만으로 뜻이 통하게 쓴다.
CONTEXT_LABEL = "기억할 앞 이야기(다시 말하지 않기)"


def _add_context(memo: str, context: str) -> str:
    """판단기의 context를 진행 메모 맨 앞에 넣는다(메모가 없으면 새로 만든다)."""
    parts = [f"{CONTEXT_LABEL}: {context}"]
    if memo:
        parts.append(memo.removeprefix("[진행 메모: ").removesuffix("]"))
    return _wrap_memo(parts)


def build_flow_memo(
    state: Any,
    result: Optional[JudgeResult],
    user_count: int,
    *,
    user_text: str = "",
    last_noah_text: str = "",
    include_context: bool = False,
) -> FlowDecision:
    """상태 + 판단 결과 → (진행 메모, 새 상태). 순수 함수(DB·LLM 없음).

    include_context: 노아가 받는 이력이 잘려 앞부분을 못 볼 때 True. 판단기의 context를
    메모에 넣는다. 대화를 끝내는 턴과 risk에는 넣지 않는다.
    """
    decision = decide_flow(
        state, result, user_count, user_text=user_text, last_noah_text=last_noah_text
    )
    if not include_context or result is None or decision.stage == STAGE_SAFETY or decision.close_ordered:
        return decision
    if not result.context:
        return decision
    return replace(decision, memo=_add_context(decision.memo, result.context))


def attach_memo(conversation: list[tuple[str, str]], memo: str) -> list[tuple[str, str]]:
    """마지막 사용자 메시지 끝에 메모를 붙인 새 대화 목록을 돌려준다(DB에는 저장하지 않는다)."""
    if not memo or not conversation or conversation[-1][0] != "user":
        return conversation
    role, text = conversation[-1]
    return [*conversation[:-1], (role, f"{text}\n\n{memo}")]
