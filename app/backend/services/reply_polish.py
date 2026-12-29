"""노아 답 다듬기(데모 1.2 ⑤) — 노아 답을 다 받은 뒤 한 번에 적용한다.

앱은 message_delta를 화면에 바로 그리지 않고 message_end에서 모은 답을 한꺼번에 보여 주므로,
서버가 답을 모아 고친 뒤 보내도 화면은 같다. 늦어지는 건 고쳐 쓰기 호출이 붙는 턴뿐이다.

- rewrite_rules: LLM으로 다시 써야 할 문장(섞여 나온 외국어, 남의 곁을 지켜 달라는 말, 고쳐 말하기, 고르기 질문, 사용자가 쓰지 않은 감정 말,
  진행 메모가 이번에 쓰지 말라고 한 어미)을 찾아 고쳐 쓰기 지시를 만든다. 실제 호출은 WS 쪽에서 한다.
- tidy_reply: 규칙으로 정리한다(ㅠ, 마크다운 굵게(**), 뜻 없이 섞인 부호, 웃지 않았는데 붙은 ㅋㅋ, 쉼표, 목록 밖 이모지와 개수, 줄바꿈).
"""
from __future__ import annotations

import re
from typing import Iterable, NamedTuple

from app.backend.services.convo_flow import endings_in

# 노아가 쓸 수 있는 이모지(노아 프롬프트의 "이모지 하나" 목록과 같다).
ALLOWED_EMOJI = frozenset("🌊🐋🧚🍃💧🌙🌿☘")

# 사용자가 한 번도 쓰지 않았는데 노아 답에 나오면 고쳐 쓰는 감정 말(데모 1.2 목록).
EMOTION_WORDS: tuple[str, ...] = (
    "불안", "두려", "무섭", "무서", "서운", "외로", "허탈", "초조", "우울", "막막", "허무", "속상", "짜증",
    "억울", "부끄", "창피", "무기력", "걱정", "슬프", "슬퍼", "섭섭", "후회", "죄책", "좌절", "실망", "긴장",
    "조급",
)

# 이모지 본체 + 뒤따르는 변이 선택자/ZWJ 결합 시퀀스. 데모의 \p{Extended_Pictographic}에 맞춰
# 보조 평면 전체와 BMP의 그림 문자(©, ‼, ↔, ⌛, ⏰, ▶, 〰 등)를 잡는다(일반 화살표 →는 남긴다).
_PICTO = (
    "\U0001F000-\U0001FAFF☀-➿⬀-⯿㊗㊙"
    "©®‼⁉™ℹ↔-↙↩↪⌚⌛⌨⏏"
    "⏩-⏳⏸-⏺Ⓜ▪▫▶◀◻-◾〰〽"
)
_EMOJI_RE = re.compile(f"(?:[{_PICTO}]️?(?:‍[{_PICTO}]️?)*)")
_CORRECTING_RE = re.compile(r"(해서|여서|라서|어서|아서)가 아니라")
_CHOICE_QUESTION_RE = re.compile(r"아니면[^.?!]{1,40}\?")

# 한글·로마자가 아닌 글자(키릴, 아랍, 한자 등)나 이어진 영어 두 단어. 모델이 드물게 답에 섞는다.
_FOREIGN_RE = re.compile(r"[^\W\d_\u0000-\u024f가-힣ㄱ-ㆎ]|[a-zA-Z]{2}\W{0,5}\s\W{0,5}[a-zA-Z]{2}")
_HANGUL_RE = re.compile(r"[가-힣]")

# 도움이 필요한 사용자에게 거꾸로 남의 곁을 지켜 달라고 하는 말("엄마 곁에 있어 줘"). 따옴표 안(남에게 할 말)은 뺀다.
_BESIDE_RE = re.compile(
    r"(?<![가이] )(?:곁|옆)에서?\s*(?:(?:계속|같이|함께|꼭|그대로)\s*){0,3}(?:있어|머물러)\s*(?:줘(?!서|야|라|하고)|줄래)"
)
_QUOTED_RE = re.compile(r"[“\"‘'][^”\"’']*[”\"’']")

REWRITE_FOREIGN = (
    "답과 상관없이 섞여 들어간 외국어나 영어 혼잣말은 빼고, 문장에 필요한 말이면 한국어로 바꾼다"
    "(노래나 영화 제목 같은 이름과 119, 109 안내는 그대로 둔다)."
)
REWRITE_BESIDE = (
    "'엄마 곁에 있어 줘'처럼 사용자에게 남의 곁을 지켜 달라고 하는 말은 사용자가 도움을 받는 말로 바꾼다"
    "(가족이나 친구면 '엄마한테 옆에 있어 달라고 해 줘', 구급대원이나 의료진이면 '구급대원이 하자는 대로 따라가 줘')."
)
REWRITE_CORRECTING = (
    "'~해서가 아니라 ~야'처럼 사용자를 고쳐 말하거나 사용자가 하지 않은 자기 비난을 부정하는 문장은 "
    "빼거나, 고쳐 말하지 않는 말로 바꾼다."
)
REWRITE_CHOICE = "'A야 아니면 B야?'처럼 둘 중 하나를 고르게 하는 질문은, 선택지를 내밀지 않는 열린 질문 하나로 바꾼다."


class RewriteRule(NamedTuple):
    kind: str  # 로그용(foreign | beside | correcting | choice | emotion | ending)
    text: str  # 고쳐 쓰기 지시에 들어가는 문장


def _endings_label(endings: Iterable[str]) -> str:
    return ", ".join(f"~{k}" for k in endings)


def rewrite_rules(
    reply: str,
    user_texts: Iterable[str],
    *,
    safety: bool = False,
    had_risk: bool = False,
    avoid_endings: Iterable[str] = (),
) -> list[RewriteRule]:
    """노아 답에서 고쳐 써야 할 점을 찾아 지시 목록으로 돌려준다(없으면 빈 목록).

    safety(안전 안내·살피기 턴)에는 고르기 질문·감정 말 검사를 하지 않는다(데모와 같다).
    had_risk: 사용자가 위험한 말을 한 대화. 다른 사람을 돕는 얘기에서는 "친구 곁에 있어 줘"가 맞는 말이라 이때만 고친다.
    avoid_endings: 진행 메모가 이번 답에 쓰지 말라고 한 어미. 답에 남아 있으면 고쳐 쓴다.
    """
    rules: list[RewriteRule] = []
    said = " ".join(user_texts)
    # 사용자가 외국어를 썼거나 답 전체가 외국어면 일부러 쓴 말이다.
    if _FOREIGN_RE.search(reply) and _HANGUL_RE.search(reply) and not _FOREIGN_RE.search(said):
        rules.append(RewriteRule("foreign", REWRITE_FOREIGN))
    if had_risk and _BESIDE_RE.search(_QUOTED_RE.sub("", reply)):
        rules.append(RewriteRule("beside", REWRITE_BESIDE))
    if _CORRECTING_RE.search(reply):
        rules.append(RewriteRule("correcting", REWRITE_CORRECTING))
    if safety:
        return rules
    if _CHOICE_QUESTION_RE.search(reply):
        rules.append(RewriteRule("choice", REWRITE_CHOICE))
    unsaid = [w for w in EMOTION_WORDS if w in reply and w not in said]
    if unsaid:
        rules.append(RewriteRule(
            "emotion",
            f"사용자가 쓰지 않은 감정 말({', '.join(unsaid)})은 빼고, 사용자가 쓴 말로 바꾸거나 그 부분을 지운다.",
        ))
    avoid = set(avoid_endings)
    used = [k for k in endings_in(reply) if k in avoid]
    if used:
        rules.append(RewriteRule(
            "ending",
            f"{_endings_label(used)}로 끝나는 말은 쓰지 않는다. 그런 문장은 뜻은 그대로 두고 다른 어미로 바꾼다.",
        ))
    return rules


def rewrite_instruction(rules: Iterable[RewriteRule], *, avoid_endings: Iterable[str] = ()) -> str:
    """고쳐 쓰기 LLM 호출의 시스템 지시. avoid_endings는 고쳐 쓴 답에 새로 들어가지 않게 함께 알린다."""
    text = "아래 초안을 고쳐 다시 써라. " + " ".join(r.text for r in rules)
    avoid = list(avoid_endings)
    if avoid:
        text += f" 다시 쓴 답에도 {_endings_label(avoid)}로 끝나는 말은 쓰지 않는다."
    return text + " 나머지 내용, 말투, 이모지는 그대로 둔다. 다시 쓴 답만 출력한다."


def keeps_hotlines(before: str, after: str) -> bool:
    """고쳐 쓴 답에 초안의 119·109 안내가 남아 있는지."""
    return all(n in after for n in ("119", "109") if n in before)


def tidy_reply(text: str, *, max_emoji: int = 0, user_text: str = "") -> str:
    """규칙 정리. max_emoji: 남길 이모지 수(목록 안의 것만, 앞에서부터)."""
    out = re.sub(r"\s*[ㅠㅜ]+", "", text)
    # 앱은 마크다운을 그리지 않아 굵게 표시(**)가 글자 그대로 보인다.
    out = out.replace("**", "")
    # 종료 토큰은 스트림에서 걸러지지만 괄호 모양을 바꿔 쓰면(⟦CONFIRM_CLOSE⟧) 남는다.
    out = re.sub(r"[\[⟦〚【「({<]*\s*CONFIRM[_ ]CLOSE\s*[\]⟧〛】」)}>]*", "", out)
    # 모델이 드물게 뜻 없는 부호를 섞는다(답 끝의 '||||' 등).
    out = re.sub(r"\|+|[#*_=`\\/]{2,}\s*$", " ", out)
    # 편지처럼 끝에 붙인 서명("⏤ Noah").
    out = re.sub(r"\s*[-—–―⏤]+\s*(?:Noah?|노아)\s*[.!]?\s*$", "", out, flags=re.IGNORECASE)
    # 쉼표는 띄어쓰기로(뒤에 공백이 없는 숫자 속 쉼표는 그대로).
    out = re.sub(r",\s+", " ", out)

    kept = 0

    def _emoji(match: re.Match[str]) -> str:
        nonlocal kept
        if match.group(0).replace("️", "") not in ALLOWED_EMOJI or kept >= max_emoji:
            return ""
        kept += 1
        return match.group(0)

    out = _EMOJI_RE.sub(_emoji, out)
    if "ㅋ" not in user_text:
        out = re.sub(r"\s*ㅋ{2,}", "", out)
    out = re.sub(r"[ \t]*\n+[ \t]*", " ", out)
    out = re.sub(r" {2,}", " ", out)
    out = re.sub(r"\s+([?.!,])", r"\1", out)
    return out.strip()
