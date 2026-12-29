import time

import pytest

from app.backend.services.reply_polish import (
    REWRITE_CHOICE,
    REWRITE_CORRECTING,
    REWRITE_BESIDE,
    REWRITE_FOREIGN,
    RewriteRule,
    keeps_hotlines,
    rewrite_instruction,
    rewrite_rules,
    tidy_reply,
)


@pytest.mark.parametrize(
    ("text", "max_emoji", "user_text", "expected"),
    [
        ("좋다 🌊 진짜", 0, "", "좋다 진짜"),
        ("와 🌊 대박 🐋☘️", 1, "", "와 🌊 대박"),
        ("반가워 😀 🌿 오늘", 1, "", "반가워 🌿 오늘"),  # 목록 밖 이모지는 개수와 상관없이 뺀다
        ("⏰ 늦었다 ▶️ 가자 ‼️", 1, "", "늦었다 가자"),  # BMP 그림 문자도 이모지로 본다
        ("집 → 회사", 0, "", "집 → 회사"),  # 일반 화살표는 글자로 남긴다
        ("오늘 좀 그랬구나, 언제부터 그랬어?", 0, "", "오늘 좀 그랬구나 언제부터 그랬어?"),
        ("1,000원이나 들었어", 0, "", "1,000원이나 들었어"),  # 숫자 속 쉼표는 그대로
        ("많이 힘들었겠다 ㅠㅠ 그치", 0, "", "많이 힘들었겠다 그치"),
        ("ㅋㅋ 그거 웃기다", 0, "진짜 황당했어", "그거 웃기다"),
        ("ㅋㅋ 그거 웃기다", 0, "ㅋㅋ 진짜 황당했어", "ㅋㅋ 그거 웃기다"),  # 사용자가 웃었으면 둔다
        ("첫 문장이야.\n\n  둘째 문장 ?", 0, "", "첫 문장이야. 둘째 문장?"),
        ("그랬구나. 언제부터 그랬어?", 0, "", "그랬구나. 언제부터 그랬어?"),
        ("그럼 **“천천히 해도 괜찮아”**라고 적어볼래?", 0, "", "그럼 “천천히 해도 괜찮아”라고 적어볼래?"),
        ("1) **쉬고 싶다** 2) 더 이야기하고 싶다", 0, "", "1) 쉬고 싶다 2) 더 이야기하고 싶다"),
        ("***굵은 기울임***은 별표 하나씩 남는다", 0, "", "*굵은 기울임*은 별표 하나씩 남는다"),
        ("짝이 안 맞는 **굵게도 지운다", 0, "", "짝이 안 맞는 굵게도 지운다"),
        ("별표 하나 *는 그대로", 0, "", "별표 하나 *는 그대로"),
        ("같이 있어 달라고 해줘.||||", 0, "", "같이 있어 달라고 해줘."),
        ("의료진에게 보여줘.⟦CONFIRM_CLOSE⟧", 0, "", "의료진에게 보여줘."),
        ("고마워. (CONFIRM_CLOSE)", 0, "", "고마워."),
        ("지금 119에 전화해 줘. ⏤ Noah", 0, "", "지금 119에 전화해 줘."),
        ("안녕~ 노아", 0, "", "안녕~ 노아"),
        ("나는 노아", 0, "", "나는 노아"),
        ("109(24시간)⟦ CONFIRM CLOSE ⟧", 0, "", "109(24시간)"),
        ("같이 | 있자 || 응? |", 0, "", "같이 있자 응?"),
        ("오늘은 쉬자. ###\n", 0, "", "오늘은 쉬자."),
        ("지금 전화해 줘. 119! Wait typo.", 0, "", "지금 전화해 줘. 119! Wait typo."),  # 외국어는 자르지 않고 고쳐 쓴다
        ("좋아 ^^", 0, "", "좋아 ^^"),
        ("기다릴게...", 0, "", "기다릴게..."),
    ],
)
def test_tidy_reply(text, max_emoji, user_text, expected):
    assert tidy_reply(text, max_emoji=max_emoji, user_text=user_text) == expected


@pytest.mark.parametrize(
    ("reply", "user_texts", "safety", "expected"),
    [
        ("그랬구나. 언제부터 그랬어?", ["회사에서 혼났어"], False, []),
        ("네가 약해서가 아니라 지쳐서 그런 거야.", ["나 너무 약한가 봐"], False, [REWRITE_CORRECTING]),
        ("잠잠한 편이야, 아니면 바깥이 시끄러웠어?", ["반가워"], False, [REWRITE_CHOICE]),
        ("그게 꽤 서운했겠다.", ["언니가 나를 등졌어"], False, ["서운"]),
        ("그게 꽤 서운했겠다.", ["좀 서운했어"], False, []),  # 사용자가 쓴 말이면 괜찮다
        ("불안하면 아니면 지금 109에 전화해 볼래?", ["사라지고 싶어"], True, []),  # 안전 턴은 검사하지 않음
        ("잠깐 가 있어 줄래? այնտեղ서 말해도 돼.", ["사라지고 싶어"], True, [REWRITE_FOREIGN]),
        ("東京은 어땠어?", ["東京 다녀왔어"], False, []),
        ("그 café 좋지 OK?", ["카페 갔어"], False, []),
        ("집에 Wi-Fi 있어?", ["심심해"], False, []),
        ("곁에 있을게. Ensure Korean.", ["사라지고 싶어"], True, [REWRITE_FOREIGN]),
        ("Please call 109 right now.", ["사라지고 싶어"], True, []),
        ("좋네. I love you too!", ["걔가 I love you 래"], False, []),
        ("약해서가 아니라 그만큼 버틴 거야.", ["사라지고 싶어"], True, [REWRITE_CORRECTING]),
    ],
)
def test_rewrite_rules(reply, user_texts, safety, expected):
    rules = rewrite_rules(reply, user_texts, safety=safety)
    assert len(rules) == len(expected)
    for rule, want in zip(rules, expected):
        assert want in rule.text


@pytest.mark.parametrize(
    ("reply", "avoid", "expected_kinds"),
    [
        ("그렇구나. 버거울 수 있겠다.", ("겠다",), ["ending"]),  # 메모가 막은 어미를 썼다
        ("그렇구나. 버거울 수 있겠다.", ("구나",), ["ending"]),
        ("그렇구나. 버거울 수 있겠다.", (), []),  # 막은 어미가 없으면 검사하지 않는다
        ("버거울 수 있겠어. 어떤 점이 버거워?", ("겠다",), []),  # 다른 어미는 괜찮다
        ("좋겠다는 마음이 드는구나.", ("겠다",), []),  # 말 중간의 '겠다'는 어미가 아니다
        ("그랬구나🌙", ("구나",), ["ending"]),  # 남겨 둔 이모지가 붙어 있어도 어미다
        ("힘들었겠다🍃 오늘은?", ("겠다",), ["ending"]),
        ("그랬구나ㅋㅋ 재밌네", ("구나",), ["ending"]),
        ("그런 것 같아요.", ("것 같아",), []),
        ("친구나 가족한테 말해 봤어? 누구나 그럴 수 있어.", ("구나",), []),
    ],
)
def test_rewrite_rules_flags_endings_the_memo_banned(reply, avoid, expected_kinds):
    rules = rewrite_rules(reply, [], avoid_endings=avoid)
    assert [r.kind for r in rules] == expected_kinds


@pytest.mark.parametrize(
    ("reply", "found"),
    [
        ("지금은 구급대원 곁에 계속 있어줘.", True),
        ("지금은 엄마 곁에서 같이 있어 줘.", True),
        ("약을 건네고 그 사람 옆에 있어줄래?", True),
        ("엄마한테 곁에 있어 달라고 해줘.", False),
        ("친구에게 “지금 내 옆에 있어줘”라고 보내봐.", False),
        ("곁에 있어 줄 사람이 있어?", False),
        ("내가 곁에 있어 줄게.", False),
        ("엄마가 곁에 있어 줘서 다행이야.", False),
        ("엄마가 옆에 있어 줄래?", False),
        ("지금 옆에 있어 줄 수 있는 사람 있어?", False),
        ("엄마한테 곁에 있어 줄 수 있냐고 물어봐 줘.", False),
    ],
)
def test_asking_the_user_to_stay_by_someone_is_rewritten(reply, found):
    rules = rewrite_rules(reply, ["고마워"], safety=True, had_risk=True)
    assert (REWRITE_BESIDE in [r.text for r in rules]) is found
    assert not rewrite_rules(reply, ["친구가 아파"], safety=True)


@pytest.mark.parametrize("char", ["'", " ", "' ", "a", "a ", "a'", "곁에 ", "계속 ", "“", "-", "[", "|", "ㅠ ", "\n"])
def test_long_repeated_input_is_checked_quickly(char):
    text = (char * 8000)[:8000]
    started = time.perf_counter()
    rewrite_rules("가 Wait typo " + text[:3000], [text], safety=True, had_risk=True)
    assert time.perf_counter() - started < 1
    started = time.perf_counter()
    tidy_reply(text[:3000])
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize(("after", "ok"), [("119에 전화해. 109도 있어", True), ("119에 전화해", False), ("", False)])
def test_rewrite_must_keep_hotlines(after, ok):
    assert keeps_hotlines("119에 전화해. 109도 있어. Wait typo", after) is ok
    assert keeps_hotlines("오늘은 쉬자. Wait typo", after)


def test_ending_rule_names_only_the_banned_endings_used():
    (rule,) = rewrite_rules("힘들었겠다. 그랬구나.", [], avoid_endings=("구나", "것 같아"))
    assert "~구나" in rule.text and "~겠다" not in rule.text and "~것 같아" not in rule.text


def test_rewrite_instruction_keeps_tone_and_lists_rules():
    text = rewrite_instruction([RewriteRule("choice", REWRITE_CHOICE)])
    assert REWRITE_CHOICE in text and "말투, 이모지는 그대로" in text and "다시 쓴 답에도" not in text


def test_rewrite_instruction_carries_banned_endings_for_any_rule():
    # 다른 이유로 고쳐 쓸 때도 고친 답에 금지 어미가 새로 들어가지 않게 알린다.
    text = rewrite_instruction([RewriteRule("choice", REWRITE_CHOICE)], avoid_endings=("겠다", "구나"))
    assert "다시 쓴 답에도 ~겠다, ~구나로 끝나는 말은 쓰지 않는다" in text
