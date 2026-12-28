from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, ContextManager, Dict, List
from uuid import UUID

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlmodel import Session

from app.core.llm import LLMJsonSchema, LLMMessage
from app.desire.core.needs_definitions import NEEDS_METADATA, NeedCode
from app.desire.crud.need_card import get_recent_user_need_selections, save_need_card_result
from app.desire.models.need_card import UserNeedSelection
from app.desire.schemas.need_card import NeedCardResponse, NeedScore
from app.desire.services.llm_client import get_llm_provider
from app.desire.services.reflection_writer import generate_reflection_messages

logger = logging.getLogger(__name__)

DEFAULT_NEED_SCORE = 50
NEED_CODES = [code.value for code in NeedCode]

SYSTEM_PROMPT = """\
You are a psychologist who extracts motivational needs from a conversation.
Rate all 8 needs and rank them from strongest (1) to weakest (8) with no ties.
Definitions:
- Choice: autonomy, agency, preference, ability to decide and set direction.
- Safe: stability, predictability, protection, freedom from risk or harm.
- Together: belonging, connection, collaborating, feeling included.
- Fun: playfulness, joy, novelty, lightness.
- Meaning: purpose, contribution, impact that matters.
- True: honesty, authenticity, directness, facts as they are.
- Peace: calm, balance, rest, absence of conflict.
- Grow: learning, challenge, improvement, stretching limits.
Score each need on a 0-100 scale, not 0-10 (100 = dominant throughout the conversation, 0 = no sign of it).
Scores should align with ranks (higher rank => higher score) and reflect only the provided conversation."""

USER_PROMPT_TEMPLATE = """\
Analyze the following conversation and return structured JSON only.
Conversation:
---
{conversation_text}
---
{personalization_section}Rules:
- Include exactly one entry for every need code: Choice, Safe, Together, Fun, Meaning, True, Peace, Grow.
- Rank 1 means the most dominant need in this conversation context, 8 the least."""

RESPONSE_JSON_SCHEMA = LLMJsonSchema(
    name="need_analysis",
    schema={
        "type": "object",
        "properties": {
            "needs": {
                "type": "array",
                "minItems": 8,
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["code", "score", "rank"],
                    "properties": {
                        "code": {"type": "string", "enum": NEED_CODES},
                        "score": {"type": "integer", "minimum": 0, "maximum": 100},
                        "rank": {"type": "integer", "minimum": 1, "maximum": 8},
                    },
                },
            }
        },
        "required": ["needs"],
        "additionalProperties": False,
    },
)


class LLMNeedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: NeedCode
    score: int = Field(ge=0, le=100)
    rank: int = Field(ge=1, le=8)

    @model_validator(mode="after")
    def clamp_values(self) -> "LLMNeedItem":
        clamped_score = max(0, min(100, int(self.score)))
        clamped_rank = max(1, min(8, int(self.rank)))
        return self.model_copy(update={"score": clamped_score, "rank": clamped_rank})


class LLMNeedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    needs: List[LLMNeedItem]

    @model_validator(mode="after")
    def ensure_need_completeness(self) -> "LLMNeedResponse":
        if len(self.needs) < 8:
            raise ValueError("LLM returned fewer than 8 needs.")
        return self


def _build_need_scores(items: List[LLMNeedItem]) -> List[NeedScore]:
    best_by_code: Dict[NeedCode, LLMNeedItem] = {}
    for item in items:
        current = best_by_code.get(item.code)
        if current is None:
            best_by_code[item.code] = item
            continue
        if item.rank < current.rank or (item.rank == current.rank and item.score > current.score):
            best_by_code[item.code] = item

    ranked = sorted(best_by_code.values(), key=lambda item: (item.rank, -item.score, item.code.value))
    # LLM이 아래 순위에 더 높은 점수를 줄 때가 있다. 순위를 기준으로 삼고 점수만 큰 순서로 다시 나눈다.
    scores = sorted((item.score for item in ranked), reverse=True)
    ordered = [(item.code, score) for item, score in zip(ranked, scores)]
    # LLM이 코드를 겹쳐 주면 빠진 욕구가 생긴다. LLMNeedItem은 rank 1~8만 받으므로 검증 모델을
    # 거치지 않고 맨 뒤에 붙인다(최종 rank는 아래에서 다시 매긴다).
    missing = [code for code in NeedCode if code not in best_by_code]
    if missing:
        logger.warning("LLM omitted needs, filled with default score: %s", ", ".join(c.value for c in missing))
    filler = min([DEFAULT_NEED_SCORE, *scores[-1:]])
    ordered += [(code, filler) for code in missing]

    needs: List[NeedScore] = []
    for idx, (code, score) in enumerate(ordered, start=1):
        meta = NEEDS_METADATA[code]
        needs.append(
            NeedScore(
                code=code,
                label_ko=meta["label_ko"],
                label_en=meta["label_en"],
                score=score,
                rank=idx,
            )
        )

    return needs


MIN_FREQUENT_SELECTION_COUNT = 2


def _build_personalization_hint(selections: List[UserNeedSelection]) -> str:
    """과거 유저 선택 이력을 빈도 집계해 참고용 힌트 문장을 만든다.

    2회 이상 선택된 욕구가 없으면(전부 1회씩 동률 등) "자주 선택했다"고
    부를 근거가 없으므로 힌트를 만들지 않는다.
    """
    counts: Dict[str, int] = {}
    for selection in selections:
        for code in selection.selected_codes:
            counts[code] = counts.get(code, 0) + 1

    frequent = {code: count for code, count in counts.items() if count >= MIN_FREQUENT_SELECTION_COUNT}
    if not frequent:
        return ""

    top_codes = sorted(frequent.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
    labels = [NEEDS_METADATA[NeedCode(code)]["label_ko"] for code, _ in top_codes]
    return f"이 사용자가 과거 세션에서 자주 선택한 욕구: {', '.join(labels)}."


def _resolve_personalization_hint(db: Session, session_id: UUID) -> str:
    from app.core.models.emotion import EmotionSession

    try:
        session_row = db.get(EmotionSession, session_id)
        if session_row is None or session_row.user_id is None:
            return ""
        selections = get_recent_user_need_selections(db, session_row.user_id)
        return _build_personalization_hint(selections)
    except Exception as exc:
        logger.warning("Failed to resolve personalization hint: %s", exc)
        db.rollback()
        return ""


def _call_llm(conversation_text: str, personalization_hint: str = "") -> List[NeedScore]:
    try:
        provider = get_llm_provider()
        personalization_section = (
            f"참고용 사용자 성향 힌트(참고만 할 것 — 이번 대화 내용이 항상 최우선 근거임): "
            f"{personalization_hint}\n"
            if personalization_hint
            else ""
        )
        payload = provider.generate_json(
            messages=[
                LLMMessage(role="system", content=SYSTEM_PROMPT),
                LLMMessage(
                    role="user",
                    content=USER_PROMPT_TEMPLATE.format(
                        conversation_text=conversation_text,
                        personalization_section=personalization_section,
                    ),
                ),
            ],
            schema=RESPONSE_JSON_SCHEMA,
        )
        structured = LLMNeedResponse.model_validate(payload)
        return _build_need_scores(structured.needs)
    except (RuntimeError, ValidationError, ValueError, TypeError) as exc:
        logger.warning("LLM need analysis failed, will fall back to defaults: %s", exc)
        raise


def _fallback_need_scores() -> List[NeedScore]:
    fallback_items: List[NeedScore] = []
    for idx, code in enumerate(NeedCode, start=1):
        meta = NEEDS_METADATA[code]
        fallback_items.append(
            NeedScore(
                code=code,
                label_ko=meta["label_ko"],
                label_en=meta["label_en"],
                score=DEFAULT_NEED_SCORE,
                rank=idx,
            )
        )
    return fallback_items


@dataclass
class ScoredNeeds:
    """욕구 점수 LLM의 결과. 한마디·저장 전 단계다."""

    needs: List[NeedScore]
    fallback: bool
    score_ms: int


def score_needs(conversation_text: str, personalization_hint: str = "") -> ScoredNeeds:
    """대화만 보고 욕구 점수를 매긴다(LLM, 실패 시 기본 점수). DB를 쓰지 않는다."""
    started = time.monotonic()
    fallback = False
    try:
        need_scores = _call_llm(conversation_text, personalization_hint)
    except Exception:
        logger.exception("Using fallback need scores because analysis failed")
        need_scores = _fallback_need_scores()
        fallback = True
    return ScoredNeeds(needs=need_scores, fallback=fallback, score_ms=_ms_since(started))


def score_needs_for_session(
    conversation_text: str,
    session_id: UUID,
    open_db: Callable[[], ContextManager[Session]],
) -> ScoredNeeds:
    """개인화 힌트만 읽고 DB 연결을 돌려준 뒤 점수 LLM을 부른다 — LLM을 기다리는 동안 연결을 잡지 않는다."""
    with open_db() as db:
        personalization_hint = _resolve_personalization_hint(db, session_id)
    return score_needs(conversation_text, personalization_hint)


def finish_need_card(
    db: Session,
    session_id: UUID,
    scored: ScoredNeeds,
    *,
    card_wait_ms: int = 0,
) -> NeedCardResponse:
    """상위 4개 욕구의 한마디(LLM, 분석카드를 읽음)를 붙여 저장하고 단계별 시간을 남긴다(#146).

    한마디 LLM과 저장은 한 스레드 호출 안에서 이어서 해야 한다 — 사이에 await 경계를 두면
    타임아웃 취소가 "LLM은 끝났지만 저장 전"인 틈에 끼어 결과가 유실될 수 있다. 대화 내용은 남기지 않는다.
    """
    need_scores = scored.needs
    top4 = need_scores[:4]
    started = time.monotonic()
    reflections = generate_reflection_messages(db, session_id, [item.label_ko for item in top4])
    for item in top4:
        if item.label_ko in reflections:
            item.reflection_message = reflections[item.label_ko]
    reflected = time.monotonic()

    save_need_card_result(db, session_id, need_scores)
    logger.info(
        "need card timing | session_id=%s score_ms=%d card_wait_ms=%d reflection_ms=%d save_ms=%d "
        "fallback=%s reflections=%d",
        session_id,
        scored.score_ms,
        card_wait_ms,
        round((reflected - started) * 1000),
        _ms_since(reflected),
        str(scored.fallback).lower(),
        len(reflections),
    )

    return NeedCardResponse(needs=need_scores, top4=top4)


def analyze_needs_sync(
    conversation_text: str,
    session_id: UUID,
    db: Session,
) -> NeedCardResponse:
    """개인화 힌트 조회 → LLM 채점(실패 시 폴백) → 한마디 → 저장을 단일 스레드 호출로 수행한다(REST).

    WS 종료 후처리는 점수를 분석카드와 동시에 매기려고 [score_needs_for_session]과 [finish_need_card]를
    따로 부른다(ws_post_actions.generate_need_card_async). 그 사이 유실은 작업을 취소되지 않게 두어 막는다.
    """
    personalization_hint = _resolve_personalization_hint(db, session_id)
    return finish_need_card(db, session_id, score_needs(conversation_text, personalization_hint))


def _ms_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


async def analyze_needs(
    conversation_text: str,
    session_id: UUID,
    db: Session,
) -> NeedCardResponse:
    return await run_in_threadpool(analyze_needs_sync, conversation_text, session_id, db)
