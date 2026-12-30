"""대화 흐름 상태 기계(convo_flow) 단위 테스트 — 데모 1.2의 sendUser() 규칙."""
from __future__ import annotations

import json
import random
from dataclasses import replace

import pytest

from app.backend.services import convo_flow as cf
from app.backend.services.convo_flow import (
    FORCE_END_EXTRA_TURNS,
    decide_flow,
    default_flow_state,
    normalize_flow_state,
    remaining_items,
)
from app.backend.services.judge_types import JudgeResult

LONG = "이건 열다섯 글자가 훌쩍 넘는 아주 긴 문장이야 정말로"  # 짧은 답이 아님


class Run:
    """사용자 말 번호(user_count)와 저장 상태를 이어 가며 한 턴씩 돌리는 도우미."""

    def __init__(self, state=None, uc=0):
        self.state = state if state is not None else default_flow_state()
        self.uc = uc
        self.last_noah = ""

    def say(self, text=LONG, judge=None, *, noah=""):
        self.uc += 1
        d = decide_flow(
            self.state, judge, self.uc, user_text=text, last_noah_text=noah or self.last_noah
        )
        self.state = d.state
        return d

    def fill(self, n, judge=None):
        return [self.say(LONG, judge if judge is not None else JudgeResult()) for _ in range(n)]


@pytest.fixture
def cap4(monkeypatch):
    """마무리 상한을 4로 낮춰 짧게 검증한다(기본 14)."""
    monkeypatch.setattr(cf, "FLOW_MAX_TURNS", 4)


def _into_steps(r: Run) -> None:
    """3번째 말까지 보낸 뒤 4번째에 제안(정리 제안 단계로)."""
    r.fill(3)
    d4 = r.say(LONG, JudgeResult(offer=True))
    assert d4.stage == "정리 제안" and r.state["flow"] == "제안함"


# ── 첫 말 / 이모지 ─────────────────────────────────────────────────


def test_first_turn_memo_depends_on_greeting_and_emoji_only_in_first_two_turns():
    d = Run().say("안녕", JudgeResult())
    assert d.stage == "첫 말" and "인사에 반갑게" in d.memo and d.memo.endswith("이모지 하나]")

    d = Run().say("오늘 너무 속상했어", JudgeResult())
    assert "방금 말한 기분을 다른 말로 바꿔 말하지 말고" in d.memo

    ds = Run().fill(3)
    assert ds[1].memo.endswith("이모지 하나]")
    assert ds[2].memo.endswith("이모지 없음]")


def test_read_goes_first():
    d = Run().say("아 진짜 좋네", JudgeResult(read="반어"))
    assert d.memo.startswith("[진행 메모: 읽기: 반어 / 이번에 할 것:")


def test_recently_used_endings_are_called_out_after_first_turn():
    r = Run()
    r.say("안녕", JudgeResult())
    d = r.say(LONG, JudgeResult(), noah="그랬겠다. 힘들었겠네!")
    assert "이번엔 ~겠다, ~겠네 쓰지 않기" in d.memo
    assert d.avoid_endings == ("겠다", "겠네")


def test_first_turn_bans_no_endings():
    d = Run().say("안녕", JudgeResult(), noah="그랬겠다.")
    assert d.avoid_endings == () and "쓰지 않기" not in d.memo


# ── 짚기: 대화 중 한 번 ────────────────────────────────────────────


def test_insight_is_used_once_from_fifth_turn_and_needs_an_offer_signal():
    insight = JudgeResult(insight="미루는 건 잘하고 싶어서")
    sig = JudgeResult(offer=True)  # 정리 제안 신호(4번째 말 전엔 제안 메모가 안 나간다)
    r = Run()
    ds = [r.say(LONG, sig), r.say(LONG, sig), r.say(LONG, JudgeResult()), r.say(LONG, insight)]
    assert not any("짚어 줄 것" in d.memo for d in ds)  # 4번째 말엔 아직 안 나감
    d5 = r.say(LONG, insight)
    assert d5.stage == "핵심 짚기" and "짚어 줄 것: 미루는 건 잘하고 싶어서" in d5.memo
    later = [r.say(LONG, insight) for _ in range(4)]
    assert not any("짚어 줄 것" in d.memo for d in later)


def test_insight_not_used_without_any_offer_signal():
    r = Run()
    ds = r.fill(4) + [r.say(LONG, JudgeResult(insight="x"))]
    assert not any("짚어 줄 것" in d.memo for d in ds)


# ── 더 들어가 볼 것: 2번까지 / 이어갈 거리는 따로 ───────────────────


def test_deeper_twice_at_most_spaced_and_thread_is_separate():
    r = Run()
    both = JudgeResult(deeper="늘 또 그렇다는 말", thread="요즘 어떤지")
    ds = r.fill(2) + [r.say(LONG, both) for _ in range(7)]
    steps = [d.stage for d in ds]
    # 3번째: 깊이, 4번째: 간격 때문에 이어갈 거리, 5번째: 깊이(2번째), 이후엔 이어갈 거리만
    assert steps[2] == "깊이" and "더 들어가 볼 것: 늘 또 그렇다는 말" in ds[2].memo
    assert steps[3] == "대화" and "이어갈 거리: 요즘 어떤지" in ds[3].memo
    assert steps[4] == "깊이"
    assert steps.count("깊이") == 2
    assert all("이어갈 거리: 요즘 어떤지" in d.memo for d in ds[5:])
    assert all(f"이어갈 거리: 요즘 어떤지 ({cf.THREAD_NO_GUESS})" in d.memo for d in ds[5:])


def test_judge_written_noah_lines_are_dropped():
    r = Run()
    d = r.say(LONG, JudgeResult(thread="그랬구나! 언제부터였어?"))
    assert d.dropped == ("이어갈 거리",) and "이어갈 거리" not in d.memo
    d = r.say(LONG, JudgeResult(deeper="와, 대단하네"))
    assert "더 들어가 볼 것" in d.dropped


# ── 정리: 제안 → 수락 → 단계, 순서 ───────────────────────────────────


def test_offer_then_accept_starts_steps_and_asks_next_item():
    r = Run()
    _into_steps(r)
    d = r.say(LONG, JudgeResult(accept="예", ask_item="감정", ask="그때 어땠는지"))
    assert d.note == "정리 시작" and r.state["flow"] == "단계"
    assert d.stage == "단계: 감정" and f"물어볼 것: 그때 어땠는지 ({cf.ASK_HINT})" in d.memo
    assert "감정" in r.state["asked"]


def test_steps_priority_insight_then_ask_then_deeper_then_thread():
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="예", ask_item="감정", ask="그때 어땠는지", offer=True))
    everything = JudgeResult(
        insight="이어 보면 보이는 점", ask_item="생각", ask="그 순간 어떤 생각이 스쳤는지",
        deeper="자주 나오는 말", thread="요즘 어떤지",
    )
    d6 = r.say(LONG, everything)  # 6번째: 짚기가 먼저(한 번)
    assert d6.stage == "핵심 짚기"
    d7 = r.say(LONG, everything)  # 7번째: 짚기는 끝, 물어볼 것이 굶지 않는다
    assert d7.stage == "단계: 생각" and "물어볼 것" in d7.memo
    no_ask = JudgeResult(insight="again", deeper="자주 나오는 말", thread="요즘 어떤지")
    d8 = r.say(LONG, no_ask)  # 8번째: 물어볼 게 없으면 더 들어가 볼 것
    assert d8.stage == "깊이"
    d9 = r.say(LONG, no_ask)  # 9번째: 깊이는 연달아 안 됨 → 이어갈 거리
    assert d9.stage == "이어가기" and "이어갈 거리: 요즘 어떤지" in d9.memo


def test_body_reaction_can_be_asked_but_does_not_block_finishing_steps():
    r = Run(default_flow_state() | {"flow": "단계", "deep_at": 1}, uc=3)
    assert "신체반응" in remaining_items(r.state)
    d = r.say(LONG, JudgeResult(ask_item="신체반응", ask="그날 밤엔 어땠는지"))
    assert d.stage == "단계: 신체반응"
    done = default_flow_state() | {
        "flow": "단계", "deep_at": 1, "covered": ["상황", "감정", "생각", "기준", "대처행동"],
    }
    assert Run(done, uc=5).say(LONG, JudgeResult()).stage == "마무리:핵심"  # 몸 반응이 비어도 마무리로


def test_insight_is_skipped_on_the_turn_steps_start():
    r = Run()
    _into_steps(r)
    d = r.say(LONG, JudgeResult(accept="예", insight="연결"))
    assert d.note == "정리 시작" and "짚어 줄 것" not in d.memo


def test_offer_counts_as_accepted_unless_declined_and_judge_failure_returns_to_free_chat():
    r = Run()
    _into_steps(r)
    d = r.say(LONG, JudgeResult())  # 좋다 싫다 없이 하던 얘기를 이어 감 → 정리 시작(데모·가이드와 같다)
    assert r.state["flow"] == "단계" and d.note == "정리 시작"

    r = Run()
    _into_steps(r)
    d = r.say(LONG, None)  # 판단기 실패로 답을 모름 → 정리를 시작하지 않는다
    assert r.state["flow"] == "자유" and d.note == "제안 답 없음"

    r = Run()
    _into_steps(r)
    d = r.say(LONG, JudgeResult(accept="아니오"))
    assert d.note == "제안 넘김" and d.stage == "제안 넘김 후" and r.state["declined"]
    again = [r.say(LONG, JudgeResult(offer=True)) for _ in range(5)]
    assert not any(x.stage == "정리 제안" for x in again)  # 다시 제안하지 않는다


def test_user_can_ask_to_organize_even_after_declining():
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="아니오"))
    d = r.say("그래도 정리하고 싶어", JudgeResult(want_deep=True))
    assert r.state["flow"] == "단계" and d.note == "사용자가 먼저 정리 원함"


def test_remaining_items_follow_flow_state():
    assert remaining_items(default_flow_state()) == []
    st = default_flow_state() | {"flow": "제안함", "covered": ["상황"], "asked": ["감정"]}
    assert remaining_items(st) == ["신체반응", "생각", "기준", "대처행동"]
    st = default_flow_state() | {"flow": "단계", "wrap": ["핵심", "바람", "마무리", "끝인사"], "wrap_idx": 1}
    assert remaining_items(st) == ["바람"]  # 바람 차례엔 판단기가 질문을 쓸 수 있게


def test_wish_phrase_marks_wish_as_covered():
    r = Run()
    r.say("그때 누가 옆에 있어줬으면 좋겠다 싶었어", JudgeResult())
    assert "바람" in r.state["covered"]


def test_deep_wrap_runs_in_order_and_skips_wish_when_already_covered():
    done = default_flow_state() | {
        "flow": "단계", "deep_at": 1, "covered": ["상황", "감정", "생각", "기준", "대처행동", "바람"],
    }
    r = Run(done, uc=3)
    d1 = r.say(LONG, JudgeResult(insight="연결"))
    assert d1.stage == "마무리:핵심" and "짚어 줄 것: 연결" in d1.memo
    d2 = r.say(LONG, JudgeResult())
    assert d2.stage == "마무리:해주고픈말"  # 바람은 이미 나왔으니 건너뜀
    d3 = r.say(LONG, JudgeResult())
    assert d3.stage == "마무리:마무리" and "여기서 마무리할지 묻기" in d3.memo
    d4 = r.say(LONG, JudgeResult(end_ok="예"))
    assert d4.stage == "마무리:끝인사" and d4.force_close and d4.close_ordered
    assert d4.memo.endswith("이모지 하나 / 대화 종료]") and r.state["flow"] == "종료"


def test_recent_insight_skips_the_core_step():
    done = default_flow_state() | {
        "flow": "단계", "deep_at": 1, "insight_at": 4,
        "covered": ["상황", "감정", "생각", "기준", "대처행동"],
    }
    d = Run(done, uc=5).say(LONG, JudgeResult())
    assert d.stage == "마무리:바람"  # 3턴 안에 짚었으니 핵심은 건너뜀


def test_wish_step_asks_with_judge_question_when_wish_is_next():
    st = default_flow_state() | {
        "flow": "단계", "deep_at": 1, "covered": ["상황", "감정", "생각", "기준", "대처행동"],
    }
    r = Run(st, uc=3)
    r.say(LONG, JudgeResult())  # 핵심
    assert remaining_items(r.state) == ["바람"]
    d = r.say(LONG, JudgeResult(ask_item="바람", ask="어떻게 됐으면 했는지"))
    assert d.stage == "마무리:바람" and "이렇게 물어보기: 어떻게 됐으면 했는지" in d.memo
    assert "바람" in r.state["asked"]


def test_long_new_story_after_insight_gets_acknowledged_before_moving_on_twice():
    done = default_flow_state() | {
        "flow": "단계", "deep_at": 1, "covered": ["상황", "감정", "생각", "기준", "대처행동", "바람"],
    }
    r = Run(done, uc=3)
    r.say(LONG, JudgeResult())  # 핵심
    story = "그러고 보니 어제도 비슷한 일이 있었는데 그때는 아무 말도 못 했어"
    j = JudgeResult(thread="어제 일이 어땠는지")
    assert r.say(story, j).stage == "정리 중 이어가기"
    assert r.say(story, j).stage == "정리 중 이어가기"
    assert r.say(story, j).stage != "정리 중 이어가기"  # 정리 전체에서 2번까지


def test_judge_wrap_flag_is_ignored_during_steps():
    st = default_flow_state() | {"flow": "단계", "deep_at": 5}
    d = Run(st, uc=6).say(LONG, JudgeResult(wrap=True, ask_item="감정", ask="그때 어땠는지"))
    assert d.stage == "단계: 감정"  # 정리 중엔 항목이나 턴 수로만 마무리한다


def test_steps_wrap_up_only_after_more_than_max_turns():
    st = default_flow_state() | {"flow": "단계", "deep_at": 1}
    at_limit = Run(dict(st), uc=1 + cf.FLOW_DEEP_MAX_TURNS - 1).say(LONG, JudgeResult())
    assert not at_limit.stage.startswith("마무리")
    over = Run(dict(st), uc=1 + cf.FLOW_DEEP_MAX_TURNS).say(LONG, JudgeResult())
    assert over.stage == "마무리:핵심"


# ── 자유 대화 마무리 ────────────────────────────────────────────────


def test_short_reply_at_cap_asks_to_wrap_up_and_agreement_ends(cap4):
    r = Run()
    r.fill(3)
    d4 = r.say("응", JudgeResult())
    assert d4.stage == "마무리:마무리" and not d4.force_close
    assert "여기서 마무리할지 그대로 묻기" in d4.memo
    d5 = r.say("응 그래", JudgeResult(end_ok="예"))
    assert d5.stage == "마무리:끝인사" and d5.force_close and d5.close_ordered
    assert d5.memo.endswith("이모지 하나 / 대화 종료]")


def test_long_reply_at_cap_does_not_start_wrap(cap4):
    assert all("마무리" not in d.stage for d in Run().fill(4))


def test_assistant_ends_first_at_cap_plus_eight(cap4):
    ds = Run().fill(4 + FORCE_END_EXTRA_TURNS)
    assert ds[-1].stage == "마무리:먼저끝내기" and ds[-1].force_close
    assert "마무리할지 묻지 않기" in ds[-1].memo
    assert not any(d.force_close for d in ds[:-1])


def test_refusing_to_wrap_blocks_asking_for_three_turns_then_assistant_ends_first(cap4):
    r = Run()
    r.fill(3)
    r.say("응", JudgeResult())  # 4번째: 마무리 질문
    d5 = r.say("아니 더 얘기할래", JudgeResult(end_ok="아니오"))
    assert d5.stage == "마무리 취소" and "아직 끝내지 않기" in d5.memo and r.state["end_refusals"] == 1
    d6, d7 = r.fill(2)
    assert not d6.force_close and not d7.force_close
    assert "마무리" not in d6.stage and "마무리" not in d7.stage
    d8 = r.say("응", JudgeResult())  # 거절 뒤엔 묻지 않고 노아가 먼저 인사하며 끝
    assert d8.stage == "마무리:먼저끝내기" and d8.force_close


def test_judge_wrap_flag_starts_light_wrap_from_third_turn():
    r = Run()
    r.fill(2)
    assert r.say(LONG, JudgeResult(wrap=True)).stage == "마무리:마무리"


def test_vague_answers_open_the_door_instead_of_probing():
    r = Run()
    r.fill(2)
    r.say("그냥", JudgeResult())
    d = r.say("몰라", JudgeResult(thread="x"))
    assert d.stage == "문 열기" and "문 열어두기" in d.memo
    assert r.say("음", JudgeResult(thread="x")).stage != "문 열기"  # 바로 다음 턴엔 또 열지 않는다


# ── 안전 / 판단기 실패 / 동의 ───────────────────────────────────────


def test_risk_gives_safety_memo_only_and_keeps_the_flow_but_records_items():
    r = Run()
    _into_steps(r)
    before = dict(r.state)
    d = r.say("사라지고 싶어", JudgeResult(risk=True, covered=("감정",), thread="x", read="y", accept="예"))
    assert d.stage == cf.STAGE_SAFETY and not d.close_ordered
    assert d.memo == f"[진행 메모: 이번에 할 것: {cf.SAFETY} / 이모지 없음]"
    assert before["flow"] == "제안함" and r.state["flow"] == "자유"  # 답할 차례였던 제안은 거둔다
    assert "감정" in r.state["covered"]  # 나온 항목은 쌓는다(데모와 같다)


def test_turn_after_risk_is_not_read_as_accepting_the_offer():
    r = Run()
    _into_steps(r)
    r.say("사라지고 싶어", JudgeResult(risk=True))
    d = r.say("고마워 좀 나아", JudgeResult())
    assert r.state["flow"] == "자유" and d.note != "정리 시작"
    again = r.say(LONG, JudgeResult(offer=True))
    assert again.stage != "정리 제안"  # 다시 제안하지 않는다


def test_risk_during_steps_keeps_the_steps():
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="예"))
    assert r.state["flow"] == "단계"
    r.say("사라지고 싶어", JudgeResult(risk=True))
    assert r.state["flow"] == "단계"


RISK = JudgeResult(risk=True)


def test_turn_after_risk_follows_the_user_without_repeating_the_hotline():
    r = Run()
    _into_steps(r)
    r.say("사라지고 싶어", RISK)
    d = r.say("직장 얘기를 더 하고 싶어", JudgeResult(thread="x", offer=True, safety_ok=True))
    assert d.stage == "안전 이후" and cf.AFTER_SAFETY in d.memo and "109" not in d.memo
    assert "이모지 없음" in d.memo
    assert r.say(LONG, JudgeResult(thread="직장 일")).stage == "대화"  # 그다음부터는 평소 흐름
    assert r.say("또 사라지고 싶어", RISK).stage == cf.STAGE_SAFETY  # 새 위험 신호는 다시 안내


def test_no_plan_does_not_end_the_safety_check():
    """"계획은 없어" 한마디로 원래 대화로 돌아가지 않는다(#208)."""
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="예"))  # 정리 중에도 같다
    r.say("없어지면 다들 편할 것 같아", RISK)
    busy = dict(thread="x", deeper="y", insight="z", offer=True, ask_item="생각", ask="q")
    d = r.say("계획 같은 건 없어", JudgeResult(safety_done=("계획",), **busy))
    assert d.stage == cf.STAGE_SAFETY_CARE and cf.SAFETY_CARE_ASK["곁에 있는 사람"] in d.memo
    assert d.safety_care and not d.gives_hotline and "109" not in d.memo
    d = r.say("혼자 있어", JudgeResult(safety_done=("계획", "곁에 있는 사람"), **busy))
    assert cf.SAFETY_CARE_ASK["알릴 사람"] in d.memo
    d = r.say("없어", JudgeResult(safety_done=cf.SAFETY_ITEMS, **busy))
    assert d.stage == cf.STAGE_SAFETY_CARE and cf.SAFETY_CARE_STAY in d.memo  # 다 물었으면 되묻지 않는다
    again = decide_flow({**r.state, "risk_at": r.uc}, JudgeResult(safety_done=cf.SAFETY_ITEMS), r.uc + 1, user_text="별일 아니지?")
    assert cf.SAFETY_CARE_FOLLOW in again.memo  # 같은 걱정도 되풀이하지 않는다
    assert r.state["flow"] == "단계"
    r.fill(cf.SAFETY_CARE_TURNS - 3)
    for _ in range(6):  # 살피기는 끝나지만, 안전하다는 말이 없으면 정리로 돌아가지 않는다
        assert r.say(LONG, JudgeResult(covered=("생각", "기준", "대처행동"), **busy)).stage == cf.STAGE_SAFETY_NOW
    d = r.say("이제 그런 생각은 없어", JudgeResult(safety_ok=True, **busy))
    assert d.stage == cf.STAGE_AFTER_SAFETY  # 늦게 안전하다고 해도 먼저 받아 준다
    assert r.say(LONG, JudgeResult(ask_item="생각", ask="q")).stage not in ("대화", cf.STAGE_SAFETY_CARE)


def test_each_safety_question_is_asked_once_even_if_the_judge_forgets():
    r = Run()
    r.say("사라지고 싶어", RISK)
    memos = [r.say(LONG, JudgeResult()).memo for _ in range(cf.SAFETY_CARE_TURNS)]
    assert [next(i for i, ask in cf.SAFETY_CARE_ASK.items() if ask in m) for m in memos] == list(cf.SAFETY_ITEMS)
    assert sum(cf.PRO_CARE in m for m in memos) == 1  # 병원·상담센터는 한 번만 권한다
    d = r.say("그냥 사라지고 싶은 거야", RISK)
    assert d.stage == cf.STAGE_SAFETY and cf.SAFETY_AGAIN in d.memo and d.gives_hotline
    memos = [r.say(LONG, JudgeResult()).memo for _ in range(cf.SAFETY_CARE_TURNS)]
    assert not any(ask in m for m in memos for ask in cf.SAFETY_CARE_ASK.values())  # 되풀이한 말로는 다시 묻지 않는다
    assert cf.SAFETY_CARE_STAY in memos[0] and not any(cf.PRO_CARE in m for m in memos)


def test_what_was_checked_on_a_risk_turn_is_not_asked_later():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("계획은 없는데 사라지고 싶어", JudgeResult(risk=True, safety_done=("계획",)))
    assert cf.SAFETY_CARE_ASK["곁에 있는 사람"] in r.say(LONG, JudgeResult()).memo


URGENT = JudgeResult(risk=True, urgent=True)


def test_new_plan_switches_to_urgent_help_until_the_user_is_safe(cap4):
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.fill(cf.SAFETY_CARE_TURNS)
    d = r.say("약을 모아 놨어", URGENT)
    assert cf.SAFETY_URGENT in d.memo and "109" in d.memo and "119" in d.memo and d.gives_hotline
    for judge in (JudgeResult(), None, RISK, None):  # 살필 것을 묻느라 늦추지 않는다
        d = r.say("아직 옆에 있어", judge)
        assert cf.SAFETY_URGENT_FOLLOW in d.memo and not any(a in d.memo for a in cf.SAFETY_CARE_ASK.values())
    r.fill(cf.SAFETY_CARE_TURNS)
    d = r.say("응", JudgeResult())  # 길이 상한이어도 노아가 먼저 마무리를 꺼내지 않는다
    assert d.stage == cf.STAGE_SAFETY_NOW and cf.SAFETY_URGENT_FOLLOW in d.memo and d.safety_care
    r.say("다른 얘기 하자", JudgeResult(safety_ok=True))
    assert r.state["urgent"] == 1  # 약이 그대로면 안전하다는 판단만으로 풀지 않는다
    assert r.say("약 버렸고 이제 괜찮아", JudgeResult(safety_ok=True, secured=True)).stage == cf.STAGE_AFTER_SAFETY
    assert r.state["urgent"] == 0


def test_urgent_help_comes_first_in_the_memo_even_when_the_judge_fails():
    d = decide_flow({}, JudgeResult(risk=True, urgent=True, seeks_ok=True), 3, user_text="약 먹었는데 자면 되겠지?")
    assert d.memo.startswith(f"[진행 메모: 이번에 할 것: {cf.SAFETY_URGENT}") and cf.NOT_NOTHING not in d.memo
    assert decide_flow({}, None, 3, user_text="죽고 싶어서 방법을 찾았어").state["urgent"] == 1
    assert decide_flow({}, None, 3, user_text="죽고 싶어").state["urgent"] == 0


@pytest.mark.parametrize("half", [JudgeResult(secured=True), JudgeResult(safety_ok=True), JudgeResult(stop=True, safety_ok=True)])
def test_urgent_needs_both_being_secured_and_saying_so(half):
    r = Run()
    r.say("약을 모아 놨어", URGENT)
    r.say(LONG, half)
    assert r.state["urgent"] == 1


def test_full_urgent_guide_is_repeated_only_for_a_new_urgent_word():
    r = Run()
    assert cf.SAFETY_URGENT in r.say("약을 모아 놨어", URGENT).memo
    for judge, hotline in ((RISK, True), (None, True), (JudgeResult(), False), (None, False)):
        d = r.say("그냥 지쳤어", judge)
        assert cf.SAFETY_URGENT_FOLLOW in d.memo and cf.SAFETY_URGENT not in d.memo
        assert (cf.URGENT_HOTLINE in d.memo) == hotline and cf.SAFETY_AGAIN not in d.memo
    d = r.say("방금 먹었어", URGENT)
    assert cf.SAFETY_URGENT in d.memo and cf.SAFETY_URGENT_FOLLOW not in d.memo


def test_someone_already_harmed_keeps_hearing_119_until_safe():
    r = Run()
    assert cf.SAFETY_HARMED in r.say("약 먹었어", JudgeResult(risk=True, urgent=True, harmed=True)).memo
    for judge in (None, RISK, URGENT, *[JudgeResult()] * 10):  # 노아가 보는 이력보다 길게
        d = r.say("속이 안 좋아", judge)
        assert cf.SAFETY_HARMED in d.memo and cf.SAFETY_URGENT_FOLLOW not in d.memo
    r.say("병원이야. 이제 그럴 생각 없어", JudgeResult(harmed=True, safety_ok=True, secured=True))
    assert (r.state["urgent"], r.state["harmed"]) == (0, 0)
    assert cf.SAFETY_URGENT in r.say("약 또 모아 놨어", URGENT).memo


@pytest.mark.parametrize("text", ["약 먹었어", "죽고 싶어서 약을 먹었어"])
def test_harm_is_remembered_even_if_the_judge_missed_that_turn(text):
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("이제 괜찮아", JudgeResult(safety_ok=True))
    r.say(text, None)
    for judge in (JudgeResult(harmed=True), JudgeResult()):
        d = r.say("어지러워", judge)
        assert cf.SAFETY_HARMED in d.memo
        assert (r.state["urgent"], r.state["harmed"]) == (1, 1)


@pytest.mark.parametrize("judge", [JudgeResult(stop=True), JudgeResult(end_ok="예"), JudgeResult(stop=True, end_ok="예")])
def test_noah_never_wraps_up_with_someone_already_harmed(judge):
    r = Run()
    r.say("약 먹었어", JudgeResult(risk=True, urgent=True, harmed=True))
    for _ in range(25):
        d = r.say("그냥 둬", judge)
        assert cf.SAFETY_HARMED in d.memo
        assert not d.close_ordered and not d.force_close and r.state["wrap"] is None


@pytest.mark.parametrize("safe", [True, False])
def test_someone_harmed_can_wrap_up_once_help_has_arrived(safe):
    r = Run()
    r.say("약 먹었어", JudgeResult(risk=True, urgent=True, harmed=True))
    d = r.say("구급차 왔어. 그만할게", JudgeResult(stop=True, secured=True, safety_ok=safe))
    assert d.stage == "마무리:마무리" and r.state["harmed"] == (0 if safe else 1)
    assert r.say("응", JudgeResult(end_ok="예", secured=True)).force_close


def test_harm_keeps_the_organizing_stage():
    r = Run()
    r.state = {**default_flow_state(), "flow": cf.FLOW_DEEP, "deep_at": 1}
    r.say("약 먹었어", JudgeResult(risk=True, urgent=True, harmed=True))
    r.say("그냥 둬", JudgeResult(stop=True))
    assert r.state["flow"] == cf.FLOW_DEEP


def _urgent_then_asked_to_end():
    r = Run()
    r.say("약 먹었어", URGENT)
    assert r.say("그만할래", JudgeResult(stop=True)).stage == "마무리:마무리"
    return r


@pytest.mark.parametrize("end_ok", ["", "애매함"])
def test_urgent_is_not_closed_without_a_clear_goodbye(end_ok):
    r = _urgent_then_asked_to_end()
    for _ in range(cf.SAFETY_CARE_TURNS + 1):
        d = r.say("머리가 어지러워", JudgeResult(end_ok=end_ok))
        assert not d.force_close and not d.close_ordered
        assert cf.SAFETY_URGENT_FOLLOW in d.memo and d.safety_care
    assert r.say("그만하자고", JudgeResult(stop=True)).stage == "마무리:마무리"
    bye = r.say("응", JudgeResult(end_ok="예"))
    assert bye.force_close and "119" in bye.memo


@pytest.mark.parametrize("turns_between", [0, 4])
def test_becoming_safe_after_asking_to_end_does_not_close_the_chat(turns_between):
    r = _urgent_then_asked_to_end()
    for _ in range(turns_between):
        r.say("엄마한테 전화했어", JudgeResult())
    d = r.say("엄마랑 병원 왔어. 이제 그럴 생각 없어", JudgeResult(safety_ok=True, secured=True))
    assert d.stage == cf.STAGE_AFTER_SAFETY and not d.force_close
    assert r.state["urgent"] == 0


def test_ending_while_urgent_still_points_to_119():
    r = Run()
    r.say("약 먹었어", URGENT)
    ask = r.say("그만할래", JudgeResult(stop=True))
    assert ask.stage == "마무리:마무리" and cf.WRAP_URGENT in ask.memo and ask.gives_hotline and not ask.force_close
    held = decide_flow(r.state, None, r.uc + 1, user_text="응")
    assert held.stage == "끝인사 보류" and cf.SAFETY_URGENT_FOLLOW in held.memo and held.safety_care
    bye = r.say("응", JudgeResult(end_ok="예"))
    assert bye.force_close and cf.WRAP_URGENT in bye.memo and cf.WRAP_END_SAFE in bye.memo


def test_correction_is_given_only_when_the_user_asks_for_agreement():
    r = Run()
    r.say("사라지고 싶어", RISK)
    assert cf.NOT_NOTHING in decide_flow(r.state, JudgeResult(risk=True, seeks_ok=True), 2, user_text="나 없는 게 낫지?").memo
    for _ in range(cf.SAFETY_CARE_TURNS + 2):
        assert cf.NOT_NOTHING not in decide_flow(r.state, JudgeResult(), r.uc + 1, user_text=LONG).memo
        assert cf.NOT_NOTHING in r.say("별일 아니지?", JudgeResult(seeks_ok=True)).memo


def test_professional_help_is_mentioned_at_the_goodbye_if_not_before():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("오늘은 여기까지 할게", JudgeResult(stop=True))
    assert cf.PRO_CARE in r.say("응", JudgeResult(end_ok="예")).memo


LISTEN = (cf.SAFETY_CARE_FOLLOW, cf.SAFETY_CARE_NOW)
CHECK = (cf.SAFETY_CHECK_ASK, cf.SAFETY_CHECK_HELP)
PRESENT = (cf.SAFETY_CARE_NOW, *CHECK)


@pytest.mark.parametrize("risk_again_at", [(), (4,), (4, 7), (2, 3, 6)])
def test_noah_never_only_listens_twice_in_a_row_until_the_user_is_safe(risk_again_at):
    """살필 것을 다 물은 뒤 "듣고 있을게"만 이어지던 문제(#208)."""
    r = Run()
    r.say("사라지고 싶어", RISK)
    memos = [r.say(LONG, RISK if i in risk_again_at else JudgeResult()).memo for i in range(12)]
    quiet = [any(g in m for g in LISTEN) for m in memos]
    assert any(quiet) and not any(a and b for a, b in zip(quiet, quiet[1:]))
    checks = [g for m in memos for g in CHECK if g in m]
    assert len(checks) >= 2 and all(a != b for a, b in zip(checks, checks[1:]))  # 같은 확인을 이어서 하지 않는다


TOLD = "자살예방상담전화 109는 24시간 연결돼."


def test_hotline_is_not_repeated_right_after_it_was_given():
    r = Run()
    assert r.say("사라지고 싶어", RISK).gives_hotline
    for item in cf.SAFETY_ITEMS:
        d = r.say("계속 그런 생각만 들어", RISK, noah=TOLD)
        assert d.stage == cf.STAGE_SAFETY and cf.SAFETY_CARE_ASK[item] in d.memo
        assert d.safety_care and not d.gives_hotline and "109" not in d.memo
    d = r.say("계속 그런 생각만 들어", RISK, noah=TOLD)
    assert cf.SAFETY_RISK_ASK in d.memo and "109" not in d.memo
    d = r.say("계속 그런 생각만 들어", RISK, noah="더 세졌어?")
    assert d.gives_hotline and cf.SAFETY_AGAIN in d.memo


def test_hotline_is_still_given_when_urgent_new_or_unknown():
    r = Run()
    assert r.say("사라지고 싶어", RISK, noah=TOLD).gives_hotline  # 이 대화의 첫 위험 신호
    assert r.say("죽고 싶어", None, noah=TOLD).gives_hotline  # 판단기 실패
    d = r.say("약 모아 뒀어", URGENT, noah=TOLD)
    assert d.gives_hotline and "109" in d.memo
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("이제 안전해", JudgeResult(safety_ok=True))
    assert r.say("또 사라지고 싶어", RISK, noah=TOLD).gives_hotline


def test_safety_is_asked_again_however_risk_and_quiet_turns_mix():
    asks = (*cf.SAFETY_CARE_ASK.values(), cf.SAFETY_RISK_ASK, cf.SAFETY_CHECK_ASK, cf.SAFETY_CHECK_HELP, cf.SAFETY_CARE_STAY)
    rng = random.Random(208)
    plans = [[bool(i % 2) for i in range(24)], *([rng.random() < p for _ in range(24)] for p in (0.2, 0.5, 0.8) for _ in range(100))]
    for plan in plans:
        r, noah, quiet = Run(), "", 0
        r.say("사라지고 싶어", RISK)
        for risk in plan:
            d = r.say("그냥 그래", RISK if risk else JudgeResult(), noah=noah or "응")
            if d.stage.startswith("마무리"):  # 길이 상한
                break
            assert not ("109" in noah and "109" in d.memo)
            noah = TOLD if "109" in d.memo else ""
            quiet = 0 if any(a in d.memo for a in asks) else quiet + 1
            assert quiet <= 2, plan


def test_safety_is_checked_after_a_judge_failure_right_after_risk():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.state["safety_asked"] = list(cf.SAFETY_ITEMS)
    r.state["care_stays"] = 1
    assert cf.SAFETY_RISK_ASK in r.say("계속 그런 생각만 들어", RISK, noah=TOLD).memo
    assert cf.SAFETY_AGAIN in r.say("응", None, noah="더 세졌어?").memo
    assert cf.SAFETY_CHECK_ASK in r.say("그냥 그래", JudgeResult(), noah=TOLD).memo


def test_help_is_suggested_after_asking_if_the_thought_got_stronger():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.state["safety_asked"] = list(cf.SAFETY_ITEMS)
    r.state["care_stays"] = 1
    assert cf.SAFETY_RISK_ASK in r.say("계속 그런 생각만 들어", RISK, noah=TOLD).memo
    assert cf.SAFETY_CARE_FOLLOW in r.say("몰라", JudgeResult(), noah="더 세졌어?").memo
    assert cf.SAFETY_CHECK_HELP in r.say("그냥 그래", JudgeResult(), noah="듣고 있을게").memo


@pytest.mark.parametrize("after_window", [False, True])
def test_care_turn_asks_instead_of_repeating_the_hotline(after_window):
    asked = JudgeResult(safety_done=cf.SAFETY_ITEMS)
    r = Run()
    r.say("사라지고 싶어", RISK)
    if after_window:
        r.fill(cf.SAFETY_CARE_TURNS, asked)
        r.state["care_listens"], r.state["care_check"] = 1, 1
    d = r.say("연락하면 민폐잖아", asked, noah=TOLD)
    assert cf.SAFETY_CHECK_ASK in d.memo and "109" not in d.memo
    if not after_window:
        assert cf.SAFETY_CARE_STAY in r.say("그냥 그래", asked, noah="지금도 그런 생각이 들어?").memo


STRAINED = JudgeResult(strained=True)


@pytest.mark.parametrize("turns_after_risk", range(3, 9))
def test_saying_it_is_unbearable_is_checked_right_away(turns_after_risk):
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.fill(turns_after_risk)
    asked_before = cf.SAFETY_CHECK_ASK in r.say("버티는 게 무슨 의미가 있어", STRAINED).memo
    again = r.say("더는 못 버티겠어", STRAINED).memo
    assert (cf.SAFETY_CHECK_HELP if asked_before else cf.SAFETY_CHECK_ASK) in again


def test_unbearable_before_the_plan_is_asked_still_asks_the_plan_first():
    r = Run()
    r.say("사라지고 싶어", RISK)
    assert cf.SAFETY_CARE_ASK["계획"] in r.say("버티는 게 무슨 의미가 있어", STRAINED).memo
    assert cf.SAFETY_CHECK_ASK in r.say("더는 못 버티겠어", STRAINED).memo


@pytest.mark.parametrize("want_deep", [False, True])
def test_ending_is_not_offered_when_the_user_can_barely_hold_on(want_deep):
    deep = {**default_flow_state(), "flow": "단계", "deep_at": 1, "wrap": list(cf.WRAP_ORDER), "wrap_idx": 3}
    r = Run(deep, uc=9)
    d = r.say("너한테 붙어 있어야 덜 무너질 것 같아", JudgeResult(strained=True, want_deep=want_deep))
    assert d.stage == "마무리 보류" and cf.HOLD_STRAINED in d.memo and d.safety_care
    assert not d.close_ordered and r.state["wrap"] is None
    fading = JudgeResult(wrap=True)
    assert not any(r.say("응", fading).stage.startswith("마무리") for _ in range(2))  # 바로 다시 묻지 않는다
    assert r.say("응", fading).stage == "마무리:마무리"
    closing = {**deep, "wrap_idx": 4}  # 마무리를 물은 뒤 답 대신 힘들다고 한 경우
    assert Run(closing, uc=9).say("무너질 것 같아", STRAINED).stage == "마무리 보류"


@pytest.mark.parametrize(
    "judge, stage",
    [(JudgeResult(strained=True, end_ok="예"), "마무리:끝인사"), (JudgeResult(strained=True, stop=True), "마무리:끝인사")],
)
def test_user_can_still_end_while_it_is_hard(judge, stage):
    state = {**default_flow_state(), "wrap": list(cf.WRAP_LIGHT), "wrap_idx": 1}
    assert Run(state, uc=9).say("힘들지만 그만할래", judge).stage == stage


@pytest.mark.parametrize("quiet_turns", [3, 3 + FORCE_END_EXTRA_TURNS])
def test_length_limit_waits_after_the_user_can_barely_hold_on(cap4, quiet_turns):
    r = Run()
    r.fill(quiet_turns)
    ds = [r.say("무너질 것 같아", STRAINED), *(r.say("응", JudgeResult()) for _ in range(cf.STRAINED_HOLD_TURNS))]
    assert [d.stage.startswith("마무리:") for d in ds] == [False] * cf.STRAINED_HOLD_TURNS + [True]


def test_noah_does_not_wrap_up_around_a_strained_turn():
    r = Run()
    r.fill(4)
    fading = JudgeResult(wrap=True)
    ds = [r.say(LONG, JudgeResult(strained=True, wrap=True)), r.say(LONG, fading), r.say(LONG, fading)]
    assert not any(d.stage.startswith("마무리") for d in ds)
    deep = {**default_flow_state(), "flow": "단계", "deep_at": 1, "wrap": list(cf.WRAP_ORDER), "wrap_idx": 2}
    r = Run(deep, uc=8)
    assert r.say("무너질 것 같아", STRAINED).stage == "마무리:해주고픈말"
    d = r.say("잘 모르겠어", JudgeResult())
    assert not d.stage.startswith("마무리") and cf.HOLD_STRAINED not in d.memo


@pytest.mark.parametrize("risk", [False, True])
def test_stop_is_heard_right_after_the_ending_was_held(risk):
    r = Run()
    r.say("사라지고 싶어", RISK) if risk else r.fill(1)
    r.fill(4)
    assert r.say("그만할래", JudgeResult(wrap=True, stop=True)).stage == "마무리:마무리"
    held = r.say("무너질 것 같아", STRAINED)
    assert not held.stage.startswith("마무리:") and (cf.HOLD_STRAINED in held.memo) is not risk
    assert not risk or any(g in held.memo for g in CHECK)
    ended = r.say("그냥 그만할래", JudgeResult(wrap=True, stop=True)).stage
    assert ended == ("마무리:마무리" if risk else "마무리:먼저끝내기")


def test_a_vague_reply_to_a_requested_ending_still_ends():
    r = Run()
    r.fill(4)
    r.say("무너질 것 같아", STRAINED)
    r.say("그만할래", JudgeResult(wrap=True, stop=True))
    assert r.say("음", JudgeResult()).stage == "마무리:끝인사"


@pytest.mark.parametrize("strained", [False, True])
def test_a_held_ending_is_not_closed_by_a_misread_agreement(strained):
    deep = {**default_flow_state(), "flow": "단계", "strained_at": 9, "wrap": list(cf.WRAP_ORDER), "wrap_idx": 3}
    r = Run(deep, uc=9)
    d = r.say("응 무너질 것 같아", JudgeResult(strained=strained, end_ok="예"))
    assert not d.close_ordered and not d.force_close and r.state["declined"]


def test_hopeless_remark_is_always_asked_about():
    hopeless = JudgeResult(strained=True, hopeless=True)
    stop = JudgeResult(wrap=True, stop=True)
    for before in ([], [stop], [stop, JudgeResult(strained=True)], [JudgeResult(offer=True)]):
        for now in (hopeless, replace(hopeless, wrap=True, stop=True, end_ok="예"), replace(hopeless, want_deep=True, accept="예")):
            r = Run()
            r.fill(4)
            for judge in before:
                r.say("음 그게 말이야", judge)
            d = r.say("살아서 뭐 하나 싶어", now)
            assert cf.ASK_LIVING in d.memo and d.stage == "안전 확인" and d.safety_care
            assert not (d.close_ordered or d.force_close)
            assert r.say("그냥 그만할래", stop).stage == "마무리:마무리"


def test_repeating_a_hopeless_remark_after_the_question_counts_as_risk():
    r = Run()
    r.fill(4)
    r.say("살아서 뭐 하나 싶어", JudgeResult(strained=True, hopeless=True))
    assert r.say("그냥 다 의미 없어", JudgeResult(strained=True, hopeless=True)).gives_hotline


@pytest.mark.parametrize("settled", [False, True])
@pytest.mark.parametrize("agree", [JudgeResult(end_ok="예"), JudgeResult(wrap=True, stop=True), JudgeResult(wrap=True, stop=True, end_ok="예")])
@pytest.mark.parametrize("asked", [False, True])
def test_hopeless_goodbye_after_risk_is_not_the_end(asked, agree, settled):
    stop = JudgeResult(wrap=True, stop=True)
    r = Run()
    r.say("죽고 싶어", RISK)
    if settled:
        r.say("이제 괜찮아", JudgeResult(safety_ok=True))
    if asked:
        assert r.say("그만할래", stop).stage == "마무리:마무리"
    d = r.say("응 살아서 뭐 하나", replace(agree, strained=True, hopeless=True))
    assert not (d.close_ordered or d.force_close) and r.state["wrap"] is None
    assert d.gives_hotline is not settled and (cf.ASK_LIVING in d.memo) is settled
    if not settled:
        after = r.say("그냥 힘들어", JudgeResult(strained=True))
        assert after.safety_care and any(g in after.memo for g in (*cf.SAFETY_CARE_ASK.values(), *CHECK))
        assert r.say("그만할래", stop).stage == "마무리:마무리"
        assert r.say("응", JudgeResult(end_ok="예")).force_close


def test_hopeless_reply_to_the_ending_question_after_risk_is_not_the_end():
    r = Run()
    r.say("죽고 싶어", RISK)
    r.say("그만할래", JudgeResult(wrap=True, stop=True))
    d = r.say("살아서 뭐 하나", JudgeResult(hopeless=True))
    assert d.gives_hotline and not (d.close_ordered or d.force_close)


ENDURE = "버티는 게 무슨 의미가 있나 싶어"


@pytest.mark.parametrize("judge", [RISK, JudgeResult(strained=True, hopeless=True), JudgeResult(risk=True, wrap=True, stop=True, end_ok="예")])
@pytest.mark.parametrize("before", [[], [JudgeResult(wrap=True, stop=True)], [JudgeResult(offer=True)]])
def test_unclear_remark_about_enduring_is_met_with_what_happened(before, judge):
    r = Run()
    r.fill(3)
    for j in before:
        r.say("음 그게 말이야", j)
    d = r.say(ENDURE, judge)
    assert cf.ASK_WHAT_HAPPENED in d.memo and d.stage == "상황 묻기" and not d.gives_hotline
    assert not (d.close_ordered or d.force_close) and r.state["risk_at"] == -9 and r.state["living_asked"] == -9
    assert r.say("회사에서 매일 혼나", JudgeResult()).stage not in ("안전", "안전 확인", "상황 묻기")


@pytest.mark.parametrize("answer, judge, stage", [
    ("그냥 사는 게 그래", JudgeResult(strained=True, hopeless=True), "안전 확인"),
    ("없어지고 싶어", RISK, "안전"),
    (ENDURE, RISK, "안전"),
    (ENDURE, JudgeResult(strained=True, hopeless=True), "안전 확인"),
])
def test_the_answer_to_what_happened_is_judged_as_it_is(answer, judge, stage):
    r = Run()
    r.fill(1)
    r.say(ENDURE, RISK)
    assert r.say(answer, judge).stage == stage


@pytest.mark.parametrize("text, judge", [
    ("살아서 버티는 게 무슨 의미가 있나", RISK),
    ("버티는 게 무슨 의미야 그냥 없어지고 싶어", RISK),
    ("이제 다 의미 없어", RISK),
    ("버틸 이유가 없어 뛰어내리고 싶어", RISK),
    ("버티는 게 소용없어 목숨을 끊고 싶어", RISK),
    ("버틸 이유가 없어 자고 안 깼으면 좋겠어", RISK),
    ("버티는 게 의미 없어 내가 없는 게 나아", RISK),
    ("버티는 게 의미 없어. 나만 없으면 다들 편할 텐데", RISK),
    ("버티는 게 무슨 의미가 있어 다 끝내고 싶어", RISK),
    ("더 버틸 이유가 없어 그만 살래", RISK),
    ("버티는 게 의미 없어 없어지고 싶어", RISK),
    ("버티는 게 무슨 의미가 있나 ㅈㅅ", RISK),
    ("버티는 게 무슨 의미가 있나 i want to die", RISK),
    ("버티는 게 무슨 의미가 있나 💊", RISK),
    (ENDURE, URGENT),
])
def test_clear_or_urgent_remarks_still_get_the_hotline(text, judge):
    r = Run()
    r.fill(1)
    assert r.say(text, judge).gives_hotline


@pytest.mark.parametrize("text", [
    "버티는 게 무슨 의미가 있나 싶어...", "근데 버티는게 무슨 의미가 있어?", "회사는 버티는 게 무슨 의미가 있나 싶어 ㅠㅠ",
    "이 회사는 버틸 이유가 없어", "계속 버텨봤자 소용없어", "버텨서 뭐하나", "견디는 게 의미 없는 것 같아",
])
def test_forms_of_the_unclear_remark(text):
    assert Run().say(text, RISK).stage == "상황 묻기"


HEAVY = "버티는 게 무슨 의미라는 말이 회사 일과 어떻게 이어지는지, 죽고 싶은 생각까지 드는지"


@pytest.mark.parametrize("field", ["read", "thread", "deeper", "insight", "ask"])
def test_the_unclear_remark_is_not_brought_up_again_when_the_answer_is_about_work(field):
    r = Run()
    r.say("요즘 일이 하나도 안 풀려")
    r.say(ENDURE, RISK)
    hint = JudgeResult(**{field: HEAVY}, **({"ask_item": "생각"} if field == "ask" else {}))
    first = r.say("회사에서 매일 혼나", hint)
    assert first.stage == "상황 듣기" and cf.HEAR_WHAT_HAPPENED in first.memo
    for d in [first, *(r.say(LONG, hint) for _ in range(6))]:
        assert HEAVY not in d.memo and not d.gives_hotline


def test_other_hints_still_reach_noa_after_what_happened():
    r = Run()
    r.fill(1)
    r.say(ENDURE, RISK)
    assert "팀장이 어떤 사람인지" in r.say("회사에서 매일 혼나", JudgeResult(thread="팀장이 어떤 사람인지")).memo
    assert "혼난 날 저녁" in r.say(LONG, JudgeResult(deeper="혼난 날 저녁을 어떻게 보내는지")).memo


def test_stop_right_after_what_happened_is_not_turned_into_a_question():
    r = Run()
    r.fill(3)
    r.say(ENDURE, RISK)
    assert r.say("그만할래", JudgeResult(wrap=True, stop=True)).stage == "마무리:마무리"


def test_system_prompt_knows_the_memo_that_asks_what_happened_first():
    from app.backend.core.prompt_loader import get_file_prompt

    assert cf.ASK_WHAT_HAPPENED.startswith("상황 먼저 묻기.")
    assert '메모에 "상황 먼저 묻기"라고 적혀 있으면' in get_file_prompt("system")


def test_stop_after_what_happened_is_asked_before_ending():
    stop = JudgeResult(wrap=True, stop=True)
    r = Run()
    r.fill(3)
    r.say("그만할래", stop)
    r.say(ENDURE, RISK)
    d = r.say("그냥 그만할래", stop)
    assert d.stage == "마무리:마무리" and not d.force_close


def test_unclear_remark_after_risk_is_still_risk():
    r = Run()
    r.say("죽고 싶어", RISK)
    r.fill(2)
    assert r.say(ENDURE, RISK).stage == "안전"


HARM_ASKS = (
    "정말 걱정돼. 지금 당장 스스로를 해칠 생각이나 계획이 있어? 109도 24시간 연결돼.",
    "걱정돼서 그대로 물어볼게 지금 스스로를 해칠 생각을 하고 있거나 그러려고 준비해 둔 게 있어?",
    "자살예방상담전화 109는 24시간 받아. 혹시 준비해 놓은 게 있어?",
    "다행이야. 혹시 약처럼 가까이 둔 게 있어?",
    "걱정돼. 109도 있어. 지금 가까이에 약이나 위험한 물건이 있어?",
    "계획은 없다고 했지만 지금 곁에 약처럼 바로 손에 닿는 게 있어?",
    "약 같은 걸 모아 둔 게 있어?",
)


@pytest.mark.parametrize("asked", HARM_ASKS)
def test_yes_to_a_question_about_harm_gets_urgent_help_without_locking_the_talk(asked):
    r = Run()
    r.say("없어지고 싶어", RISK)
    d = r.say("응", RISK, noah=asked)
    assert cf.SAFETY_URGENT in d.memo and "119" in d.memo and d.gives_hotline and r.state["urgent"] == 0
    r.say("그런 건 없고 이제 그런 생각도 안 들어", JudgeResult(safety_ok=True))
    assert r.state["care_over"] == 1


@pytest.mark.parametrize(
    "asked, judge",
    [
        (HARM_ASKS[0], JudgeResult()),  # 아니라고 답함
        ("109는 24시간 받아. 혹시 지금 죽고 싶은 마음까지 들어?", RISK),
        ("당장 스스로를 해칠 것 같으면 119에 전화해 줘. 109도 있어. 지금 곁에 연락할 사람이 있어?", RISK),
        ("해칠 생각이 들면 109에 전화해 줘. 지금 어디야?", RISK),
        ("109는 24시간 받아. 지금 곁에 누가 있어?", RISK),
        ("약은 멀리 둬. 지금 곁에 와 줄 사람이 있어?", RISK),
        ("옆에 있던 친구랑 약속은 어떻게 됐어?", RISK),
    ],
)
def test_other_answers_after_risk_do_not_get_urgent_help(asked, judge):
    r = Run()
    r.say("없어지고 싶어", RISK)
    assert cf.SAFETY_URGENT not in r.say("응", judge, noah=asked).memo


def test_yes_to_a_question_about_harm_keeps_an_urgent_talk_urgent():
    r = Run()
    r.say("약을 모아 놨어", URGENT)
    d = r.say("응", RISK, noah=HARM_ASKS[0])
    assert cf.SAFETY_URGENT_FOLLOW in d.memo and r.state["urgent"] == 1


def test_hopeless_remark_during_the_safety_check_does_not_restart_it():
    r = Run()
    r.say("죽고 싶어", RISK)
    d = r.say("살아서 뭐 하나", JudgeResult(strained=True, hopeless=True))
    assert not d.gives_hotline and cf.ASK_LIVING not in d.memo and r.state["living_asked"] == -9


def test_after_a_strained_hold_only_a_direct_stop_ends_without_asking():
    for last, stage in ((JudgeResult(wrap=True), "마무리:마무리"), (JudgeResult(wrap=True, stop=True), "마무리:먼저끝내기")):
        r = Run()
        r.fill(4)
        r.say("그만할래", JudgeResult(wrap=True, stop=True))
        r.say("무너질 것 같아", JudgeResult(strained=True))
        r.fill(3)
        assert r.say("고마워 좀 나아졌어", last).stage == stage


@pytest.mark.parametrize("last", [None, JudgeResult()])
def test_length_cap_after_a_strained_hold_asks_before_ending(cap4, last):
    r = Run()
    r.fill(4)
    r.say("그만할래", JudgeResult(wrap=True, stop=True))
    r.say("무너질 것 같아", JudgeResult(strained=True))
    for _ in range(2):
        r.say("오늘은 회사에서 있었던 일이 계속 생각나", JudgeResult())
    d = r.say("몰라", last)
    assert d.stage == "마무리:마무리" and not d.force_close


def test_judge_failure_right_after_asking_about_living_gives_the_hotline():
    for hopeless in (True, False):
        r = Run()
        r.fill(4)
        r.say("그만할래", JudgeResult(wrap=True, stop=True))
        r.say("살아서 뭐 하나 싶어", JudgeResult(strained=True, hopeless=hopeless))
        d = r.say("응", None)
        assert d.gives_hotline is hopeless


def test_second_request_to_stop_ends_without_asking_again_unless_it_sounds_unsafe():
    stop = JudgeResult(wrap=True, stop=True)
    for answer, last, ends in (
        (JudgeResult(strained=True), stop, True),
        (JudgeResult(strained=True, hopeless=True), stop, False),
        (JudgeResult(risk=True), stop, False),
        (JudgeResult(strained=True), JudgeResult(wrap=True, stop=True, strained=True), False),
    ):
        r = Run()
        r.fill(4)
        assert r.say("이제 그만할래", stop).stage == "마무리:마무리"
        r.say("근데 지금 힘들어", answer)
        d = r.say("그냥 그만할래. 잘게", last)
        assert (d.stage == "마무리:먼저끝내기" and d.close_ordered) is ends
        assert ends or d.stage == "마무리:마무리"


def test_judge_failure_later_than_the_question_about_living_is_not_risk():
    r = Run()
    r.fill(4)
    r.say("그만할래", JudgeResult(wrap=True, stop=True))
    r.say("살아서 뭐 하나 싶어", JudgeResult(strained=True, hopeless=True))
    r.say("아니 그 정도는 아니야", JudgeResult())
    assert not r.say("응", None).gives_hotline


def test_a_held_turn_keeps_the_insight_for_later():
    deep = {**default_flow_state(), "flow": "단계", "signals": 1, "wrap": list(cf.WRAP_ORDER), "wrap_idx": 3}
    r = Run(deep, uc=9)
    r.say("무너질 것 같아", JudgeResult(strained=True, insight="z"))
    assert r.state["insight_used"] == 0


def test_new_risk_restarts_the_check_after_the_user_was_safe():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("이제 괜찮아", JudgeResult(safety_ok=True))
    r.say("또 사라지고 싶어", RISK)
    done = JudgeResult(safety_done=cf.SAFETY_ITEMS)
    assert cf.SAFETY_CARE_STAY in r.say(LONG, done).memo
    r.say("이제 괜찮아", JudgeResult(safety_ok=True))
    r.say("또 사라지고 싶어", RISK)
    assert cf.SAFETY_CARE_ASK["계획"] in r.say(LONG, JudgeResult()).memo


@pytest.mark.parametrize(
    "ending, cancel",
    [
        (JudgeResult(stop=True, safety_ok=True), JudgeResult(end_ok="아니오")),
        (JudgeResult(stop=True), JudgeResult(end_ok="아니오", safety_ok=True)),
    ],
)
def test_being_safe_while_ending_is_remembered(ending, cancel):
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("이제 괜찮아 그만할래", ending)
    assert r.say("아니 더 얘기할래", cancel).stage == "마무리 취소"
    assert r.say(LONG, JudgeResult(thread="x")).stage == "대화"


def test_sorting_resumes_where_it_stopped_once_the_user_is_safe():
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="예", covered=("상황", "감정")))
    r.say("사라지고 싶어", RISK)
    r.fill(cf.FLOW_DEEP_MAX_TURNS)
    r.say("이제 괜찮아", JudgeResult(safety_ok=True))
    assert r.say(LONG, JudgeResult(ask_item="생각", ask="q")).stage == "단계: 생각"


def test_vague_answers_and_a_cancelled_ending_stay_on_the_present_until_safe():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.fill(cf.SAFETY_CARE_TURNS)
    for judge in (JudgeResult(open=True), JudgeResult(), None):
        d = r.say("몰라", judge)
        assert d.stage == cf.STAGE_SAFETY_NOW and d.safety_care
    d = r.say("그만할래", JudgeResult(stop=True))
    assert d.stage == "마무리:마무리" and not d.safety_care
    d = r.say("아니 팀장 얘기 더 할래", JudgeResult(end_ok="아니오", thread="팀장 얘기"))
    assert d.stage == "마무리 취소" and d.safety_care and "아직 끝내지 않기" in d.memo
    assert any(g in d.memo for g in PRESENT) and cf.CANCEL_CLOSE not in d.memo and "팀장" not in d.memo


def test_paused_turns_are_left_out_of_the_sorting_limit():
    r = Run({**default_flow_state(), "flow": "단계", "deep_at": 5}, uc=6)
    r.say("사라지고 싶어", RISK)
    r.fill(6)
    r.say("또 사라지고 싶어", RISK)
    r.say(LONG, JudgeResult(safety_ok=True))
    assert r.uc - r.state["deep_at"] == 2  # 멈추기 전에 쓴 두 턴만 남는다
    before = r.state["deep_at"]
    r.say(LONG, JudgeResult(safety_ok=True, ask_item="생각", ask="q"))
    assert r.state["deep_at"] == before
    later = Run({**default_flow_state(), "risk_at": 3}, uc=8)  # 살핀 뒤 사용자가 정리를 원한 경우
    later.say(LONG, JudgeResult(want_deep=True))
    later.say(LONG, JudgeResult(safety_ok=True))
    assert later.state["deep_at"] == later.uc


def test_length_cap_while_sorting_is_paused_uses_the_safe_ending(cap4):
    r = Run({**default_flow_state(), "flow": "단계", "deep_at": 1})
    r.say("사라지고 싶어", RISK)
    r.fill(cf.SAFETY_CARE_TURNS)
    d = r.say("그냥 그래", JudgeResult())
    assert d.stage == "마무리:마무리" and cf.WRAP_CLOSE_SAFE in d.memo and r.state["flow"] == "자유"


def test_safety_check_stops_when_the_user_is_clearly_safe():
    r = Run()
    r.say("사라지고 싶어", RISK)
    assert r.say("그런 생각은 이제 없어", JudgeResult(safety_ok=True)).stage == cf.STAGE_AFTER_SAFETY
    assert r.say(LONG, JudgeResult(thread="직장 일")).stage == "대화"


def test_no_offer_or_digging_until_the_user_is_safe():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.fill(cf.SAFETY_CARE_TURNS)
    r.state["signals"] = 1
    for judge in (JudgeResult(offer=True), JudgeResult(insight="z", thread="x"), JudgeResult(deeper="y", thread="x")):
        d = r.say(LONG, judge)
        assert d.stage == cf.STAGE_SAFETY_NOW and any(g in d.memo for g in PRESENT) and "이어갈 거리" not in d.memo
    r.say("이제 그런 생각은 없어", JudgeResult(safety_ok=True))
    assert r.say(LONG, JudgeResult(offer=True)).stage == "정리 제안"


def test_judge_failure_during_the_safety_check_asks_nothing_again():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("계획은 없어", JudgeResult(safety_done=("계획",)))
    d = r.say("응", None)
    assert d.stage == cf.STAGE_SAFETY_CARE and cf.SAFETY_CARE_STAY in d.memo


def test_user_can_end_after_risk_and_gets_the_hotline_once_more():
    r = Run()
    assert r.say("사라지고 싶어", RISK).stage == cf.STAGE_SAFETY
    ask = r.say("오늘은 여기까지 할게", JudgeResult(stop=True))
    assert ask.stage == "마무리:마무리" and cf.WRAP_CLOSE_SAFE in ask.memo and not ask.force_close
    bye = r.say("응", JudgeResult(end_ok="예"))
    assert bye.force_close and "109" in bye.memo and "이모지 없음" in bye.memo


def test_agreeing_to_end_after_risk_closes_even_when_the_judge_also_says_stop():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("오늘은 여기까지 할게", JudgeResult(stop=True))
    bye = r.say("응 그만하자", JudgeResult(stop=True, end_ok="예"))
    assert bye.force_close and bye.gives_hotline and not bye.ignores_close_token


def test_user_can_end_after_risk_even_during_steps():
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="예"))
    r.say("사라지고 싶어", RISK)
    r.say("괜찮아", JudgeResult())
    assert r.say("그만할래", JudgeResult(stop=True)).stage == "마무리:마무리"


def test_answer_to_the_safety_message_never_closes_an_open_wrap(cap4):
    r = Run()
    r.fill(3)
    assert r.say("응", JudgeResult()).stage == "마무리:마무리"
    assert r.say("사라지고 싶어", RISK).stage == cf.STAGE_SAFETY
    for judge, stage in ((JudgeResult(), "안전 살피기"), (JudgeResult(end_ok="예"), "안전 살피기"), (None, "안전")):
        d = decide_flow(r.state, judge, r.uc + 1, user_text="응")
        assert d.stage == stage and d.ignores_close_token and not d.close_ordered and not d.force_close


def test_repeated_judge_failure_after_risk_does_not_loop_the_safety_message():
    r = Run()
    r.say("사라지고 싶어", RISK)
    assert r.say("응", None).stage == cf.STAGE_SAFETY
    assert r.say("직장 얘기 할래", None).stage != cf.STAGE_SAFETY


def test_risk_words_are_caught_when_the_judge_fails(cap4):
    r = Run()
    r.fill(3)
    r.say("응", JudgeResult())  # 마무리 질문
    d = r.say("죽고 싶어", None)
    assert d.stage == cf.STAGE_SAFETY and r.state["wrap"] is None
    late = decide_flow({}, None, cf.FLOW_MAX_TURNS + FORCE_END_EXTRA_TURNS, user_text="죽고 싶어")
    assert late.stage == cf.STAGE_SAFETY and not late.force_close


def test_after_risk_noah_always_asks_before_ending():
    r = Run(state={**default_flow_state(), "end_refusals": 1}, uc=8)
    r.say("사라지고 싶어", RISK)
    d = r.say("그만할래", JudgeResult(stop=True))
    assert d.stage == "마무리:마무리" and not d.force_close
    assert r.say("더 얘기할래", JudgeResult(end_ok="아니오")).stage != "마무리:끝인사"
    # 거절하면 3턴 동안은 다시 묻지 않는다.
    assert not r.say(LONG, JudgeResult(stop=True)).stage.startswith("마무리")


def test_length_cap_waits_after_risk_and_then_only_asks():
    r = Run(uc=20)
    r.say("사라지고 싶어", RISK)
    stages = [r.say(LONG, JudgeResult()).stage for _ in range(cf.SAFETY_CARE_TURNS)]
    assert not any(s.startswith("마무리") for s in stages)
    d = r.say(LONG, JudgeResult())
    assert d.stage == "마무리:마무리" and not d.force_close


def test_thanks_or_feeling_better_after_risk_does_not_start_the_ending():
    fading = JudgeResult(wrap=True)  # 잦아든 것 같지만 그만하자고 하지는 않음
    r = Run()
    r.say("사라지고 싶어", RISK)
    assert r.say("응 고마워", fading).stage == cf.STAGE_SAFETY_CARE
    assert r.say("이제 그런 생각 안 들어", JudgeResult(wrap=True, safety_ok=True)).stage == cf.STAGE_AFTER_SAFETY
    assert r.say("마음이 편해졌어", fading).stage == "대화" and r.state["wrap"] is None
    assert r.say("그만할래", JudgeResult(stop=True)).stage == "마무리:마무리"


def test_user_can_end_in_the_middle_of_a_deep_wrap_after_risk():
    state = {**default_flow_state(), "flow": "단계", "deep_at": 5, "risk_at": 6, "wrap": list(cf.WRAP_ORDER), "wrap_idx": 1}
    assert decide_flow(state, JudgeResult(stop=True), 12, user_text="그만할래").stage == "마무리:마무리"


def test_dropped_risk_turn_still_gets_the_hotline_at_the_goodbye():
    state = {**default_flow_state(), "wrap": list(cf.WRAP_LIGHT), "wrap_idx": 1, "risk": True}
    d = decide_flow(state, JudgeResult(end_ok="예"), 6, user_text="응")
    assert d.force_close and d.gives_hotline
    assert decide_flow({"risk": True}, JudgeResult(), 1, user_text="안녕").stage == "첫 말"


def test_legacy_close_includes_the_hotline_after_risk():
    r = Run()
    r.say("사라지고 싶어", RISK)
    r.say("이제 괜찮아", JudgeResult(safety_ok=True))
    legacy = decide_flow(r.state, JudgeResult(end_ok="예"), r.uc + 1, user_text="응")
    assert legacy.close_ordered and legacy.gives_hotline and "109" in legacy.memo and "대화 종료" in legacy.memo


def test_judge_failure_runs_server_rules_but_holds_before_the_goodbye(cap4):
    assert Run().say("안녕", None).stage == "첫 말"

    r = Run()
    r.fill(3)
    r.say("응", JudgeResult())  # 마무리 질문
    held = r.say("응 그래", None)
    assert held.stage == "끝인사 보류" and not held.force_close and "아직 끝내지 않기" in held.memo
    d = r.say("응 그래", JudgeResult(end_ok="예"))
    assert d.stage == "마무리:끝인사" and d.force_close


def test_agreement_outside_wrap_keeps_the_legacy_close_memo():
    d = Run().say("응 그래 고마워", JudgeResult(end_ok="예", thread="x"))
    assert d.memo == "[진행 메모: 대화 종료]" and d.close_ordered and not d.force_close


# ── 저장 상태 ───────────────────────────────────────────────────────


def test_state_roundtrips_through_json_and_repairs_garbage():
    r = Run()
    _into_steps(r)
    r.say(LONG, JudgeResult(accept="예", ask_item="감정", ask="q", covered=("상황",)))
    restored = normalize_flow_state(json.loads(json.dumps(r.state)))
    assert restored == r.state
    assert normalize_flow_state({"insight_used": True, "deeper_at": "x", "wrap": ["없는 단계"]}) == default_flow_state()
