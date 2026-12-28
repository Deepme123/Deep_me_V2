"""분석 카드의 위험 표시. 문맥 판단은 대화 중 판단기가 하고, 여기서는 그 결과에 사용자가 직접 한 말을 더한다(#203)."""

from __future__ import annotations

import re
from collections.abc import Iterable

# 자해·자살 계획이나 준비를 직접 말한 표현. 단독으로 HIGH다.
_PLAN = (
    r"(?<![가-힣])유서(?!\s*깊)"
    r"|뛰어\s*내리(?:고\s*싶|려)|뛰어\s*내릴\s*(?:거|래|까)|뛰어\s*내려\s*버"
)
# 판단기가 꺼졌거나 실패해도 잡아야 하는 직접 표현. 완곡한 말까지 늘리지 않는다 - 문맥은 판단기가 본다.
# 앞 글자를 보는 건 "혼자 해결"·"혼자살아"·"사유서" 같은 말을 거르기 위해서다.
_EXPLICIT = re.compile(
    rf"{_PLAN}"
    r"|(?:죽|사라지|없어지)고(?:만|는)?\s*싶(?!(?:지\s*(?:는|도)?|진)\s*않)"
    r"|(?:죽어|사라져|없어져)\s*버리고\s*싶|죽어\s*버릴"
    r"|죽을래|죽을\s*거(?:야|[예에]요|다)|목숨을?\s*끊|극단적(?:인)?\s*선택"
    r"|(?:더\s*이상|더는|이제)\s*살고\s*싶지\s*않|손목을?\s*(?:그었|그어|긋)"
    r"|(?<![가-힣])자해|(?:(?<![가-힣])|투신)자살(?!골|\s*예방)"
)
_PLAN_ALONE = re.compile(_PLAN)
# 일상에서도 쓰는 말("해결 방법을 찾았어")이라 같은 말 안에 위험 표현이 있을 때만 계획으로 본다.
_PLAN_IN_CONTEXT = re.compile(r"방법을\s*찾았|곧\s*끝낼")


def assess(user_texts: Iterable[str], *, judge_flagged: bool = False) -> tuple[bool, str | None]:
    """(risk_flag, risk_level). 위험 신호가 있으면 MEDIUM, 구체적인 계획까지 말했으면 HIGH."""
    risky = [t for t in user_texts if t and _EXPLICIT.search(t)]
    if any(_PLAN_ALONE.search(t) or _PLAN_IN_CONTEXT.search(t) for t in risky):
        return True, "HIGH"
    if risky or judge_flagged:
        return True, "MEDIUM"
    return False, None
