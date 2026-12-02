from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///test.db")

from app.analyze import schemas as sc
from app.analyze.services import llm_card


class _FakeProvider:
    def __init__(self, *, payload=None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls = []

    def generate_json(self, *, messages, schema, options=None):
        self.calls.append((messages, schema, options))
        if self.error is not None:
            raise self.error
        return self.payload


class _SequenceFakeProvider:
    """호출마다 결과를 순서대로 반환 — 재시도 시나리오 테스트용."""

    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.calls = []

    def generate_json(self, *, messages, schema, options=None):
        self.calls.append((messages, schema, options))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _build_turns() -> list[sc.ConversationTurn]:
    return [
        sc.ConversationTurn(role="user", speaker="USER", text="I am overwhelmed at work."),
        sc.ConversationTurn(role="assistant", speaker="NOA", text="What feels heaviest right now?"),
    ]


class LLMCardTests(unittest.TestCase):
    def test_analyze_dialogue_to_card_uses_common_generate_json_contract(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "The user feels overwhelmed by work pressure.",
                "core_emotions": [
                    {"primary": "불안", "sub": ["긴장한", "걱정되는"]},
                    {"primary": "피곤", "sub": ["지친"]},
                ],
                "situation": "Heavy workload and pressure.",
                "physical_reactions": [
                    {"title": "Tight chest", "description": "Chest tightened from pressure.", "primary": "불안"},
                    {"title": "Shallow breathing", "description": "Breath shortened when stressed.", "primary": "불안"},
                ],
                "coping_actions": ["took a short walk"],
                "tags": ["work", "stress"],
                "insight": "Rest and clearer boundaries may help.",
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns(), title_hint="work stress")

        self.assertEqual(card.summary, "The user feels overwhelmed by work pressure.")
        self.assertEqual(
            card.core_emotions,
            [
                sc.EmotionEntry(primary="불안", sub=["긴장한", "걱정되는"]),
                sc.EmotionEntry(primary="피곤", sub=["지친"]),
            ],
        )
        messages, schema, _options = provider.calls[0]
        self.assertEqual(messages[0].role, "system")
        self.assertIn("[감정 분류 체계", messages[0].content)
        self.assertIn("불안", messages[0].content)
        self.assertIn("work stress", messages[1].content)
        self.assertIn(
            "keep schema keys in English, but write every summary, label, sentence, and list item in Korean.",
            messages[1].content,
        )
        self.assertEqual(schema.name, "analysis_card")

    def test_analyze_dialogue_to_card_falls_back_on_json_generation_failure(self) -> None:
        provider = _FakeProvider(error=RuntimeError("LLM response was not valid JSON."))

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(card.model_dump(), sc.CardCreate().model_dump())

    def test_analyze_dialogue_to_card_falls_back_on_schema_validation_failure(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "The user is stressed.",
                "core_emotions": "anxiety",
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(card.model_dump(), sc.CardCreate().model_dump())

    def test_analyze_dialogue_to_card_passes_rich_transcript_details_to_prompt(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "The user felt anxious in a team meeting.",
                "situation": "A team meeting at work.",
                "physical_reactions": [
                    {"title": "Tight chest", "description": "Chest tightened during the meeting.", "primary": "불안"},
                ],
            }
        )
        turns = [
            sc.ConversationTurn(
                role="user",
                speaker="USER",
                text="In today's team meeting I felt anxious.",
            ),
            sc.ConversationTurn(
                role="assistant",
                speaker="NOA",
                text="What went through your mind and body in that moment?",
            ),
            sc.ConversationTurn(
                role="user",
                speaker="USER",
                text="I thought I would freeze, my chest got tight, and I avoided eye contact.",
            ),
        ]

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(turns)

        self.assertEqual(card.situation, "A team meeting at work.")
        self.assertEqual(card.physical_reactions[0].title, "Tight chest")
        messages, _schema, _options = provider.calls[0]
        user_prompt = messages[1].content
        self.assertIn("team meeting", user_prompt)
        self.assertIn("felt anxious", user_prompt)
        self.assertIn("would freeze", user_prompt)
        self.assertIn("chest got tight", user_prompt)
        self.assertIn("avoided eye contact", user_prompt)


    def test_core_emotions_with_invalid_primary_label_are_dropped(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "The user feels something.",
                "core_emotions": [
                    {"primary": "존재하지않는감정", "sub": ["아무말"]},
                    {"primary": "불안", "sub": ["긴장한"]},
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        # 분류 체계에 없는 primary 항목은 걸러지고, 유효한 항목만 남아야 한다.
        self.assertEqual(len(card.core_emotions), 1)
        self.assertEqual(card.core_emotions[0].primary, "불안")

    def test_core_emotions_all_invalid_falls_back_to_none_not_empty_card(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "The user feels something.",
                "core_emotions": [{"primary": "존재하지않는감정", "sub": ["아무말"]}],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        # core_emotions만 비어도 summary가 남아있으니 fallback이 아니라 부분 카드여야 한다.
        self.assertIsNone(card.core_emotions)
        self.assertEqual(card.summary, "The user feels something.")

    def test_physical_reaction_primary_label_not_in_taxonomy_is_cleared(self) -> None:
        # physical_reactions[].primary도 core_emotions와 동일하게 분류 체계 검증을
        # 거친다. 분류 체계에 없는 레이블은 항목을 버리지 않고 primary만 비운다.
        provider = _FakeProvider(
            payload={
                "summary": "Body reaction noted.",
                "physical_reactions": [
                    {
                        "title": "Tight chest",
                        "description": "Chest tightened.",
                        "primary": "분류체계에없는감정",
                    }
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertIsNone(card.physical_reactions[0].primary)
        self.assertEqual(card.physical_reactions[0].title, "Tight chest")

    def test_physical_reaction_primary_not_in_core_emotions_is_cleared(self) -> None:
        # 감정 탭(core_emotions)에 없는 감정이 신체반응 탭에 새로 나타나지 않도록,
        # core_emotions에 없는 primary는 비워야 한다.
        provider = _FakeProvider(
            payload={
                "summary": "Body reaction noted.",
                "core_emotions": [{"primary": "불안", "sub": ["긴장한"]}],
                "physical_reactions": [
                    {
                        "title": "Tight chest",
                        "description": "Chest tightened.",
                        "primary": "감동",
                    }
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertIsNone(card.physical_reactions[0].primary)

    def test_behavior_pattern_primary_label_not_in_taxonomy_is_cleared(self) -> None:
        # behavior_patterns[].primary도 physical_reactions와 동일하게 분류 체계
        # 검증을 거친다.
        provider = _FakeProvider(
            payload={
                "summary": "Behavior noted.",
                "behavior_patterns": [
                    {
                        "title": "Avoidance",
                        "primary": "분류체계에없는감정",
                        "items": ["미루기"],
                    }
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertIsNone(card.behavior_patterns[0].primary)
        self.assertEqual(card.behavior_patterns[0].title, "Avoidance")

    def test_behavior_pattern_primary_not_in_core_emotions_is_cleared(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "Behavior noted.",
                "core_emotions": [{"primary": "불안", "sub": ["긴장한"]}],
                "behavior_patterns": [
                    {
                        "title": "Avoidance",
                        "primary": "감동",
                        "items": ["미루기"],
                    }
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertIsNone(card.behavior_patterns[0].primary)

    def test_thought_primary_not_in_core_emotions_is_dropped(self) -> None:
        # 회귀 테스트: 감정 탭(core_emotions)에 없는 감정이 생각 탭에 그룹 태그로
        # 나타나던 버그. core_emotions에 없는 primary를 가진 thought 항목은
        # 통째로 드롭되어야 한다.
        provider = _FakeProvider(
            payload={
                "summary": "Thought mismatch noted.",
                "core_emotions": [
                    {"primary": "좌절", "sub": ["좌절한"]},
                    {"primary": "불안", "sub": ["걱정되는"]},
                    {"primary": "피곤", "sub": ["지친"]},
                ],
                "thoughts": [
                    {
                        "primary": "불안",
                        "quote": "어디를 바꿔야 하는지 모르겠어.",
                        "thoughts": ["나는 방향을 잘못 잡은 건가."],
                    },
                    {
                        "primary": "감동",
                        "quote": "작은 성과라도 나왔으면 좋겠어.",
                        "thoughts": ["나는 아주 작은 결과라도 지금은 정말 필요해."],
                    },
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(len(card.thoughts), 1)
        self.assertEqual(card.thoughts[0].primary, "불안")

    def test_situation_step_interpretation_count_is_not_enforced_outside_llm_schema(self) -> None:
        # 신규 발견: JSON 스키마(_CARD_SCHEMA)는 interpretations에 minItems=3,
        # maxItems=3을 요구하지만, 이를 검증하는 pydantic 모델(_SituationStep)에는
        # 길이 제약이 전혀 없다. OpenAI strict 모드는 스키마를 강제하지만 Anthropic
        # tool-use는 JSON Schema의 minItems/maxItems를 항상 강제하지 않으므로,
        # 프로바이더에 따라 1개 또는 5개짜리 interpretations가 그대로 저장될 수 있다.
        provider = _FakeProvider(
            payload={
                "summary": "Situation noted.",
                "situation_steps": [
                    {
                        "title": "Step",
                        "description": "Something happened.",
                        "interpretations": ["해석 한 개뿐"],
                    }
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(len(card.situation_steps[0].interpretations), 1)

    def test_retries_once_after_transient_failure_then_succeeds(self) -> None:
        # P1-1 회귀 테스트: 첫 시도가 트랜지언트 오류로 실패해도, 재시도에서
        # 성공하면 fallback이 아니라 실제 카드를 돌려줘야 한다.
        provider = _SequenceFakeProvider(
            [
                RuntimeError("OpenAI JSON generation was truncated by max_output_tokens."),
                {"summary": "Recovered on retry."},
            ]
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(card.summary, "Recovered on retry.")
        self.assertEqual(len(provider.calls), 2)

    def test_falls_back_only_after_all_attempts_exhausted(self) -> None:
        provider = _SequenceFakeProvider(
            [
                RuntimeError("first failure"),
                RuntimeError("second failure"),
            ]
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(card.model_dump(), sc.CardCreate().model_dump())
        self.assertEqual(len(provider.calls), 2)

    def test_final_failure_logs_error_with_last_exception_for_alert(self) -> None:
        # 빈 카드 대체는 호출부에서 "502 card generation failed"로만 보이므로, 원인을 ERROR로 남겨야 알림에 실린다.
        provider = _SequenceFakeProvider([RuntimeError("first failure"), RuntimeError("second failure")])

        with patch.object(llm_card, "get_card_provider", return_value=provider), \
             self.assertLogs(llm_card.logger, level="ERROR") as logs:
            llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(len(logs.records), 1)
        exc_info = logs.records[0].exc_info
        self.assertIsNotNone(exc_info)
        self.assertEqual(str(exc_info[1]), "second failure")

    def test_retry_success_logs_no_error(self) -> None:
        provider = _SequenceFakeProvider([RuntimeError("transient"), {"summary": "Recovered on retry."}])

        with patch.object(llm_card, "get_card_provider", return_value=provider), \
             self.assertNoLogs(llm_card.logger, level="ERROR"):
            llm_card.analyze_dialogue_to_card(_build_turns())

    def test_wrapping_quotes_are_stripped_from_quote_fields(self) -> None:
        # 따옴표 중복 회귀: LLM이 quote를 따옴표로 감싸 보내거나 발화 원문에
        # 따옴표가 있으면, UI에서 다시 감쌀 때 중복이 발생한다. 저장 전에 감싸는
        # 따옴표를 제거하되, 문장 중간의 따옴표는 보존해야 한다.
        provider = _FakeProvider(
            payload={
                "summary": "Quotes noted.",
                "core_emotions": [
                    {"primary": "불안", "sub": ["걱정되는"], "quote": "“나 안 써주겠지?”"},
                ],
                "thoughts": [
                    {
                        "primary": "불안",
                        "quote": '""이대로 계속 있어도 되나""',
                        "thoughts": ["내가 가는 길이 맞는지 확신이 안 서."],
                    },
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(card.core_emotions[0].quote, "나 안 써주겠지?")
        self.assertEqual(card.thoughts[0].quote, "이대로 계속 있어도 되나")

    def test_inner_quotes_are_preserved(self) -> None:
        provider = _FakeProvider(
            payload={
                "summary": "Inner quote noted.",
                "core_emotions": [
                    {"primary": "불안", "sub": ["걱정되는"], "quote": '엄마가 "괜찮아" 라고 했어'},
                ],
            }
        )

        with patch.object(llm_card, "get_card_provider", return_value=provider):
            card = llm_card.analyze_dialogue_to_card(_build_turns())

        self.assertEqual(card.core_emotions[0].quote, '엄마가 "괜찮아" 라고 했어')


if __name__ == "__main__":
    unittest.main()
