"""대화 흐름 상태 기계(convo_flow) 단위 테스트 — 데모 1.2의 sendUser() 규칙."""
from __future__ import annotations

import copy

from app.backend.services.convo_flow import (
    FORCE_END_EXTRA_TURNS,
    ConvoFlow,
    format_memo,
)
from app.backend.services.judge_service import JudgeResult

LONG = "이건 열다섯 글자가 훌쩍 넘는 아주 긴 문장이야 정말로"  # 짧은 답이 아님


def play(flow: ConvoFlow, turns):
    """turns: [(text, JudgeResult|None), ...] → [FlowDecision, ...]"""
    return [flow.decide(j, text) for text, j in turns]


def filler(n: int, judge: JudgeResult | None = None):
    return [(LONG, judge if judge is not None else JudgeResult()) for _ in range(n)]


# ── 첫 말 / 이모지 ─────────────────────────────────────────────────


def test_first_turn_memo_depends_on_greeting_and_emoji_only_in_first_two_turns():
    d = ConvoFlow().decide(JudgeResult(), "안녕")
    assert d.step == "첫 말" and "인사에 반갑게" in d.memo and d.memo.endswith("이모지 하나")

    d = ConvoFlow().decide(JudgeResult(), "오늘 너무 속상했어")
    assert "방금 말한 기분을 다른 말로 바꿔 말하지 말고" in d.memo

    f = ConvoFlow()
    ds = play(f, filler(3))
    assert ds[1].memo.endswith("이모지 하나")
    assert ds[2].memo.endswith("이모지 없음")


def test_read_goes_first_and_judge_failure_still_gives_first_turn_memo():
    d = ConvoFlow().decide(JudgeResult(read="반어"), "아 진짜 좋네")
    assert d.memo.startswith("읽기: 반어 / 이번에 할 것:")

    d = ConvoFlow().decide(None, "안녕")
    assert d.step == "첫 말"


def test_recently_used_endings_are_called_out_after_first_turn():
    f = ConvoFlow()
    f.decide(JudgeResult(), "안녕")
    d = f.decide(JudgeResult(), LONG, last_noah_text="그랬겠다. 힘들었겠네!")
    assert "이번엔 ~겠다, ~겠네 쓰지 않기" in d.memo


# ── 짚기: 대화 중 한 번 ────────────────────────────────────────────


def test_insight_is_used_once_from_fifth_turn_and_needs_an_offer_signal():
    insight = JudgeResult(insight="미루는 건 잘하고 싶어서")
    sig = JudgeResult(offer=True)  # 정리 제안 신호(4번째 말 전엔 제안 메모가 안 나간다)
    f = ConvoFlow()
    ds = play(f, [(LONG, sig), (LONG, sig), (LONG, JudgeResult()), (LONG, insight)])
    assert not any("짚어 줄 것" in d.memo for d in ds)  # 4번째 말엔 아직 안 나감
    d5 = f.decide(insight, LONG)
    assert d5.step == "핵심 짚기" and "짚어 줄 것: 미루는 건 잘하고 싶어서" in d5.memo
    later = play(f, [(LONG, insight)] * 4)
    assert not any("짚어 줄 것" in d.memo for d in later)


def test_insight_not_used_without_any_offer_signal():
    f = ConvoFlow()
    ds = play(f, filler(4)) + [f.decide(JudgeResult(insight="x"), LONG)]
    assert not any("짚어 줄 것" in d.memo for d in ds)


# ── 더 들어가 볼 것: 2번까지 / 이어갈 거리는 따로 ───────────────────


def test_deeper_twice_at_most_spaced_and_thread_is_separate():
    f = ConvoFlow()
    both = JudgeResult(deeper="늘 또 그렇다는 말", thread="요즘 어떤지")
    ds = play(f, filler(2)) + play(f, [(LONG, both)] * 7)
    steps = [d.step for d in ds]
    # 3번째: 깊이, 4번째: 간격 때문에 이어갈 거리, 5번째: 깊이(2번째), 이후엔 이어갈 거리만
    assert steps[2] == "깊이" and "더 들어가 볼 것: 늘 또 그렇다는 말" in ds[2].memo
    assert steps[3] == "대화" and "이어갈 거리: 요즘 어떤지" in ds[3].memo
    assert steps[4] == "깊이"
    assert steps.count("깊이") == 2
    assert all("이어갈 거리: 요즘 어떤지" in d.memo for d in ds[5:])


def test_judge_written_noah_lines_are_dropped():
    f = ConvoFlow()
    d = f.decide(JudgeResult(thread="그랬구나! 언제부터였어?"), LONG)
    assert d.dropped == ("이어갈 거리",) and "이어갈 거리" not in d.memo
    d = f.decide(JudgeResult(deeper="와, 대단하네"), LONG)
    assert "더 들어가 볼 것" in d.dropped


def test_context_is_added_only_after_eight_user_turns():
    f = ConvoFlow()
    ds = play(f, [(LONG, JudgeResult(context="동생과 다툼", thread="요즘 어떤지"))] * 9)
    assert "맥락" not in ds[7].memo
    assert "맥락: 동생과 다툼" in ds[8].memo


# ── 정리: 제안 → 수락 → 단계, 순서 ───────────────────────────────────


def _into_steps(f: ConvoFlow) -> None:
    """3번째 말까지 보낸 뒤 4번째에 제안, 5번째에 수락(정리 시작)."""
    play(f, filler(3))
    d4 = f.decide(JudgeResult(offer=True), LONG)
    assert d4.step == "정리 제안" and f.flow == "제안함"


def test_offer_then_accept_starts_steps_and_asks_next_item():
    f = ConvoFlow()
    _into_steps(f)
    d = f.decide(JudgeResult(accept="예", ask_item="감정", ask="그때 어땠는지"), LONG)
    assert d.note == "정리 시작" and f.flow == "단계"
    assert d.step == "단계: 감정" and "물어볼 것: 그때 어땠는지" in d.memo
    assert "감정" in f.asked


def test_steps_priority_insight_then_ask_then_deeper_then_thread():
    f = ConvoFlow()
    _into_steps(f)
    f.decide(JudgeResult(accept="예", ask_item="감정", ask="그때 어땠는지", offer=True), LONG)
    everything = JudgeResult(
        insight="이어 보면 보이는 점", ask_item="생각", ask="그 순간 어떤 생각이 스쳤는지",
        deeper="자주 나오는 말", thread="요즘 어떤지",
    )
    d6 = f.decide(everything, LONG)  # 6번째: 짚기가 먼저(한 번)
    assert d6.step == "핵심 짚기"
    d7 = f.decide(everything, LONG)  # 7번째: 짚기는 끝, 물어볼 것
    assert d7.step == "단계: 생각" and "물어볼 것" in d7.memo
    no_ask = JudgeResult(insight="again", deeper="자주 나오는 말", thread="요즘 어떤지")
    d8 = f.decide(no_ask, LONG)  # 8번째: 물어볼 게 없으면 더 들어가 볼 것
    assert d8.step == "깊이"
    d9 = f.decide(no_ask, LONG)  # 9번째: 깊이는 연달아 안 됨 → 이어갈 거리
    assert d9.step == "이어가기" and "이어갈 거리: 요즘 어떤지" in d9.memo


def test_insight_is_skipped_on_the_turn_steps_start():
    f = ConvoFlow()
    play(f, filler(3))
    f.decide(JudgeResult(offer=True), LONG)
    d = f.decide(JudgeResult(accept="예", insight="연결"), LONG)
    assert d.note == "정리 시작" and "짚어 줄 것" not in d.memo


def test_accept_without_clear_yes_returns_to_free_chat_and_no_declines_for_good():
    f = ConvoFlow()
    _into_steps(f)
    d = f.decide(JudgeResult(), LONG)  # 답 없음/판단기 실패 → 정리를 시작하지 않는다
    assert f.flow == "자유" and d.note == "제안 답 없음"

    f = ConvoFlow()
    _into_steps(f)
    d = f.decide(JudgeResult(accept="아니오"), LONG)
    assert d.note == "제안 넘김" and d.step == "제안 넘김 후" and f.declined
    again = play(f, [(LONG, JudgeResult(offer=True))] * 5)
    assert not any(x.step == "정리 제안" for x in again)  # 다시 제안하지 않는다


def test_user_can_ask_to_organize_first():
    f = ConvoFlow()
    d = f.decide(JudgeResult(want_deep=True, ask_item="상황", ask="무슨 일이 있었는지"), "정리하고 싶어")
    assert f.flow == "단계" and d.note == "사용자가 먼저 정리 원함"


def test_judge_remaining_items_follow_flow_state():
    f = ConvoFlow()
    assert f.judge_remaining() == ""
    _into_steps(f)
    assert f.judge_remaining() == "상황, 감정, 신체반응, 생각, 기준, 대처행동"
    f.covered.add("상황")
    f.asked.add("감정")
    assert f.judge_remaining() == "신체반응, 생각, 기준, 대처행동"


def test_wish_phrase_marks_wish_as_covered():
    f = ConvoFlow()
    f.decide(JudgeResult(), "그때 누가 옆에 있어줬으면 좋겠다 싶었어")
    assert "바람" in f.covered


def test_deep_wrap_runs_in_order_and_skips_wish_when_already_covered():
    f = ConvoFlow()
    f.flow, f.deep_at, f.user_count = "단계", 1, 3
    f.covered.update({"상황", "감정", "생각", "기준", "대처행동", "바람"})  # 더 물을 게 없다
    d1 = f.decide(JudgeResult(insight="연결"), LONG)
    assert d1.step == "핵심" and "짚어 줄 것: 연결" in d1.memo
    d2 = f.decide(JudgeResult(), LONG)
    assert d2.step == "해주고픈말"  # 바람은 이미 나왔으니 건너뜀
    d3 = f.decide(JudgeResult(), LONG)
    assert d3.step == "마무리" and "여기서 마무리할지 묻기" in d3.memo
    d4 = f.decide(JudgeResult(end_ok="예"), LONG)
    assert d4.step == "끝인사" and d4.ending and d4.memo.endswith("대화 종료")


def test_wish_step_asks_with_judge_question_when_wish_is_next():
    f = ConvoFlow()
    f.flow, f.deep_at, f.user_count = "단계", 1, 3
    f.covered.update({"상황", "감정", "생각", "기준", "대처행동"})
    f.decide(JudgeResult(insight="연결"), LONG)  # 핵심
    assert f.judge_remaining() == "바람"
    d = f.decide(JudgeResult(ask_item="바람", ask="어떻게 됐으면 했는지"), LONG)
    assert d.step == "바람" and "이렇게 물어보기: 어떻게 됐으면 했는지" in d.memo
    assert "바람" in f.asked


def test_long_new_story_after_insight_gets_acknowledged_before_moving_on_twice():
    f = ConvoFlow()
    f.flow, f.deep_at, f.user_count = "단계", 1, 3
    f.covered.update({"상황", "감정", "생각", "기준", "대처행동", "바람"})
    f.decide(JudgeResult(), LONG)  # 핵심
    long_story = "그러고 보니 어제도 비슷한 일이 있었는데 그때는 아무 말도 못 했어"
    j = JudgeResult(thread="어제 일이 어땠는지")
    d1 = f.decide(j, long_story)
    d2 = f.decide(j, long_story)
    assert d1.step == d2.step == "정리 중 이어가기"
    d3 = f.decide(j, long_story)  # 정리 전체에서 2번까지
    assert d3.step != "정리 중 이어가기"


# ── 자유 대화 마무리 ────────────────────────────────────────────────


def test_short_reply_at_cap_asks_to_wrap_up_and_agreement_ends():
    f = ConvoFlow(max_turns=4)
    play(f, filler(3))
    d4 = f.decide(JudgeResult(), "응")
    assert d4.step == "마무리" and not d4.ending and "여기서 마무리할지 그대로 묻기" in d4.memo
    d5 = f.decide(JudgeResult(end_ok="예"), "응 그래")
    assert d5.step == "끝인사" and d5.ending and d5.memo.endswith("이모지 하나 / 대화 종료")


def test_long_reply_at_cap_does_not_start_wrap():
    f = ConvoFlow(max_turns=4)
    ds = play(f, filler(4))
    assert all(d.step != "마무리" for d in ds)


def test_assistant_ends_first_at_cap_plus_eight():
    f = ConvoFlow(max_turns=4)
    ds = play(f, filler(4 + FORCE_END_EXTRA_TURNS))
    assert ds[-1].step == "먼저끝내기" and ds[-1].ending
    assert "마무리할지 묻지 않기" in ds[-1].memo
    assert not any(d.ending for d in ds[:-1])


def test_refusing_to_wrap_blocks_asking_for_three_turns_then_assistant_ends_first():
    f = ConvoFlow(max_turns=4)
    play(f, filler(3))
    f.decide(JudgeResult(), "응")  # 4번째: 마무리 질문
    d5 = f.decide(JudgeResult(end_ok="아니오"), "아니 더 얘기할래")
    assert d5.step == "마무리 취소" and "아직 끝내지 않기" in d5.memo and f.end_refusals == 1
    d6, d7 = play(f, filler(2))
    assert not d6.ending and not d7.ending and d6.step != "마무리" and d7.step != "마무리"
    d8 = f.decide(JudgeResult(), "응")  # 거절 뒤엔 묻지 않고 노아가 먼저 인사하며 끝
    assert d8.step == "먼저끝내기" and d8.ending


def test_judge_wrap_flag_starts_light_wrap_from_third_turn():
    f = ConvoFlow()
    play(f, filler(2))
    d = f.decide(JudgeResult(wrap=True), LONG)
    assert d.step == "마무리"


def test_vague_answers_open_the_door_instead_of_probing():
    f = ConvoFlow()
    play(f, filler(2))
    f.decide(JudgeResult(), "그냥")
    d = f.decide(JudgeResult(thread="x"), "몰라")
    assert d.step == "문 열기" and "문 열어두기" in d.memo
    d = f.decide(JudgeResult(thread="x"), "음")  # 바로 다음 턴엔 또 열지 않는다
    assert d.step != "문 열기"


# ── 안전 / 판단기 실패 ──────────────────────────────────────────────


def test_risk_gives_safety_memo_without_emoji_even_in_first_turns():
    d = ConvoFlow().decide(JudgeResult(risk=True, read="무시됨"), "사라지고 싶어")
    assert d.step == "안전" and "109" in d.memo
    assert "읽기" not in d.memo and "이모지 하나" not in d.memo and d.memo.endswith("이모지 없음")


def test_judge_failure_at_goodbye_step_holds_instead_of_ending():
    f = ConvoFlow(max_turns=4)
    play(f, filler(3))
    f.decide(JudgeResult(), "응")  # 마무리 질문
    held = f.decide(None, "응 그래")
    assert held.step == "끝인사 보류" and not held.ending
    d = f.decide(JudgeResult(end_ok="예"), "응 그래")
    assert d.step == "끝인사" and d.ending


def test_state_can_be_snapshotted_and_restored():
    f = ConvoFlow()
    f.decide(JudgeResult(covered=("상황",)), "속상해")
    backup = copy.deepcopy(f)
    f.decide(JudgeResult(covered=("감정",)), LONG)
    assert f.user_count == 2 and "감정" in f.covered
    assert backup.user_count == 1 and backup.covered == {"상황"}


def test_format_memo_wraps_or_returns_empty():
    assert format_memo("") == ""
    assert format_memo("읽기: x") == "[진행 메모: 읽기: x]"
