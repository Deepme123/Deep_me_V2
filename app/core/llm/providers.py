from __future__ import annotations

from functools import lru_cache

from app.core.llm import LLMProvider, create_llm_provider
from app.core.llm_settings import DEFAULT_LLM_MODEL, get_fallback_target, get_llm_settings


# 기능별 설정. 프로바이더와 시작 로그(effective_llm_models)가 같은 값을 쓴다.
_CHAT = dict(model_default=DEFAULT_LLM_MODEL, timeout_default=60.0)

# 노아가 쓰는 답(답변·고쳐 쓰기)의 폴백 모델. 없으면 LLM_FALLBACK_MODEL을 쓴다.
_CHAT_FALLBACK_MODEL_NAMES = ("LLM_FALLBACK_CHAT_MODEL",)

# gpt-5.x reasoning 모델은 보이지 않는 추론 토큰도 max_output_tokens 예산을
# 함께 소비한다. 분석카드 스키마(situation_steps/behavior_patterns/thoughts 등
# 다수의 필수 필드)를 끝까지 채우기엔 1500이 너무 낮아 응답이 잘려 JSON 파싱이
# 실패하고 빈 fallback 카드로 떨어지는 경우가 있었다.
# CARD_MAX_TOKENS가 설정되어 있으면 공통 LLM_MAX_TOKENS보다 우선 적용된다 —
# LLM_MAX_TOKENS는 채팅/욕구분석과 공유되는 값이라 그대로 두고
# 분석카드만 별도로 늘릴 수 있어야 한다.
_CARD = dict(
    model_default=DEFAULT_LLM_MODEL,
    max_tokens_default=4000,
    max_tokens_override_names=("CARD_MAX_TOKENS",),
    timeout_default=60.0,
)

# 욕구 점수와 상위 4개 욕구의 한마디(reflection_message, 각 2단락) 호출이 함께 쓴다.
# reasoning 모델은 보이지 않는 추론 토큰도 max_output_tokens 예산을 함께 소비해,
# 공통 기본값 800으로는 응답이 중간에 잘려 JSON 파싱이 실패할 수 있다
# (get_card_provider와 동일한 문제).
# NEED_CARD_MAX_TOKENS가 설정되어 있으면 공통 LLM_MAX_TOKENS보다 우선 적용된다.
_DESIRE = dict(
    model_default=DEFAULT_LLM_MODEL,
    model_legacy_names=("NEED_CARD_MODEL",),
    max_tokens_default=3000,
    max_tokens_override_names=("NEED_CARD_MAX_TOKENS",),
    timeout_default=15.0,
)


@lru_cache(maxsize=1)
def get_backend_provider() -> LLMProvider:
    return create_llm_provider(**_CHAT, fallback_model_names=_CHAT_FALLBACK_MODEL_NAMES)


@lru_cache(maxsize=1)
def get_judge_provider() -> LLMProvider:
    """감정대화와 설정이 같고 폴백 모델만 다르다."""
    return create_llm_provider(**_CHAT)


@lru_cache(maxsize=1)
def get_card_provider() -> LLMProvider:
    return create_llm_provider(**_CARD)


@lru_cache(maxsize=1)
def get_desire_provider() -> LLMProvider:
    return create_llm_provider(**_DESIRE)


def effective_llm_models() -> dict[str, str]:
    """기능별로 실제 쓰는 모델. 환경변수만 읽고 클라이언트는 만들지 않는다(시작 로그용)."""
    # judge_service가 이 모듈을 import하므로 순환을 피해 호출 시점에 가져온다.
    from app.backend.services.judge_service import judge_model

    chat = get_llm_settings(**_CHAT).model
    return {
        "chat": chat,
        "card": get_llm_settings(**_CARD).model,
        "desire": get_llm_settings(**_DESIRE).model,
        # 판단기는 JUDGE_MODEL이 없으면 감정대화 모델로 호출된다.
        "judge": judge_model() or chat,
    }


def llm_models_summary() -> str:
    """시작 로그 한 줄. 환경변수를 빠뜨려 기본 모델로 돌아도 바로 보이게 한다. 키 등 비밀값은 싣지 않는다."""
    models = " ".join(f"{name}={model}" for name, model in effective_llm_models().items())
    target = get_fallback_target()
    chat_target = get_fallback_target(model_names=_CHAT_FALLBACK_MODEL_NAMES)
    fallback = f"{target.provider}/{target.model}" if target else "off"
    chat_fallback = f"{chat_target.provider}/{chat_target.model}" if chat_target else "off"
    return f"LLM models | provider={get_llm_settings(**_CHAT).provider} {models} fallback={fallback} chat_fallback={chat_fallback}"
