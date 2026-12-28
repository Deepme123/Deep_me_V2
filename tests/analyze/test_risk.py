import pytest

from app.analyze.services.risk import assess


@pytest.mark.parametrize(
    "text",
    [
        "",
        "요즘 너무 힘들고 우울하고 불안해",
        "다이어트는 포기하고 그냥 먹기로 했어",
        "혼자 해결했어. 각자 해야지",
        "회사에 사유서 냈어. 화낼 이유 서너 개는 돼",
        "해결 방법을 찾았어. 과제도 곧 끝낼 거야",
        "피곤해 죽겠다",
        "버스에서 급하게 뛰어내렸어",
        "번지점프 뛰어내릴 때 무서웠어",
        "유서 깊은 절에 다녀왔어",
        "자살골 넣어서 속상해",
        "자살 예방 교육 들었어",
        "나 혼자살아",
        "죽고 싶지는 않아",
        "죽고 싶진 않아",
        "여기서 살고 싶지 않아",
        "힘들어 죽을 거 같아",
    ],
)
def test_ordinary_words_are_not_risk(text):
    assert assess([text]) == (False, None)


@pytest.mark.parametrize(
    "text, level",
    [
        ("죽고 싶다는 생각을 했어", "MEDIUM"),
        ("그냥 사라지고싶어", "MEDIUM"),
        ("없어지고 싶다", "MEDIUM"),
        ("예전에 자해한 적 있어", "MEDIUM"),
        ("자살 생각이 나", "MEDIUM"),
        ("죽고만 싶어", "MEDIUM"),
        ("죽고 싶지만 참고 있어", "MEDIUM"),
        ("죽어 버리고 싶어", "MEDIUM"),
        ("그냥 죽을래", "MEDIUM"),
        ("나는 죽을 거야", "MEDIUM"),
        ("죽을거에요", "MEDIUM"),
        ("스스로 목숨을 끊고 싶어", "MEDIUM"),
        ("극단적인 선택을 생각했어", "MEDIUM"),
        ("더 이상 살고 싶지 않아", "MEDIUM"),
        ("사라져버리고 싶어", "MEDIUM"),
        ("손목을 그었어", "MEDIUM"),
        ("투신자살 생각했어", "MEDIUM"),
        ("뛰어내리려고 했어", "HIGH"),
        ("뛰어내려 버릴까", "HIGH"),
        ("유서를 써놨어", "HIGH"),
        ("이제 뛰어내릴 거야", "HIGH"),
        ("죽고 싶어. 방법을 찾았어", "HIGH"),
    ],
)
def test_explicit_words_are_caught_without_judge(text, level):
    assert assess(["안녕", text]) == (True, level)


def test_judge_decision_counts_even_without_keywords():
    assert assess(["잠들고 안 깼으면 좋겠어"]) == (False, None)
    assert assess(["잠들고 안 깼으면 좋겠어"], judge_flagged=True) == (True, "MEDIUM")


def test_unrelated_sentences_do_not_add_up_to_a_plan():
    said = ["죽고 싶었어", "과제는 곧 끝낼 거야", "상담받고 해결 방법을 찾았어"]
    assert assess(said, judge_flagged=True) == (True, "MEDIUM")


def test_empty_values_are_ignored():
    assert assess([None, ""]) == (False, None)
