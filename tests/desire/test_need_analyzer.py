from __future__ import annotations

import asyncio
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.desire.services import need_analyzer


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


def _valid_need_payload():
    codes = [code.value for code in need_analyzer.NeedCode]
    return {
        "needs": [
            {
                "code": code,
                "score": 100 - (idx * 5),
                "rank": idx + 1,
            }
            for idx, code in enumerate(codes)
        ]
    }


class NeedAnalyzerTests(unittest.TestCase):
    def test_scores_follow_rank_when_llm_disagrees(self) -> None:
        payload = _valid_need_payload()
        payload["needs"][1]["score"], payload["needs"][2]["score"] = 70, 88
        by_rank = [item["code"] for item in payload["needs"]]
        provider = _FakeProvider(payload=payload)
        with patch("app.desire.services.need_analyzer.get_llm_provider", return_value=provider):
            scored = need_analyzer.score_needs("대화")
        self.assertFalse(scored.fallback)
        self.assertEqual([str(getattr(n.code, "value", n.code)) for n in scored.needs], by_rank)
        self.assertEqual([n.score for n in scored.needs][:4], [100, 88, 85, 80])
        self.assertIn("0-100", provider.calls[0][0][0].content)

    def test_analyze_needs_uses_common_generate_json_contract(self) -> None:
        provider = _FakeProvider(payload=_valid_need_payload())

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider), \
             patch.object(need_analyzer, "generate_reflection_messages", return_value={}), \
             patch.object(need_analyzer, "save_need_card_result"):
            result = asyncio.run(need_analyzer.analyze_needs(
                "I need more stability in my life.", uuid4(), MagicMock()
            ))

        self.assertEqual(len(result.needs), 8)
        self.assertEqual(len(result.top4), 4)
        self.assertEqual(result.needs[0].rank, 1)
        messages, schema, _options = provider.calls[0]
        self.assertEqual(messages[0].role, "system")
        self.assertIn("stability", messages[1].content)
        self.assertEqual(schema.name, "need_analysis")

    def test_call_llm_does_not_generate_rationale(self) -> None:
        """화면에 쓰지 않는 점수 근거를 만들면 출력이 몇 배로 늘어 출력 한도에서 잘릴 수 있다."""
        provider = _FakeProvider(payload=_valid_need_payload())

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider):
            needs = need_analyzer._call_llm("conversation")

        messages, schema, _options = provider.calls[0]
        item = schema.schema["properties"]["needs"]["items"]
        self.assertEqual(set(item["properties"]), {"code", "score", "rank"})
        self.assertEqual(set(item["required"]), {"code", "score", "rank"})
        self.assertFalse(any("rationale" in m.content for m in messages))
        self.assertEqual({n.rationale for n in needs}, {""})

    def test_analyze_needs_fills_top4_reflection_messages_only(self) -> None:
        provider = _FakeProvider(payload=_valid_need_payload())
        reflections_by_label = {"자율": "자율 reflection", "안전": "안전 reflection"}

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider), \
             patch.object(
                 need_analyzer, "generate_reflection_messages", return_value=reflections_by_label
             ) as mock_generate, \
             patch.object(need_analyzer, "save_need_card_result"):
            result = asyncio.run(need_analyzer.analyze_needs("conversation", uuid4(), MagicMock()))

        top4_labels = [item.label_ko for item in result.top4]
        mock_generate.assert_called_once()
        self.assertEqual(mock_generate.call_args.args[2], top4_labels)
        for item in result.needs:
            expected = reflections_by_label.get(item.label_ko, "") if item in result.top4 else ""
            self.assertEqual(item.reflection_message, expected)

    def test_analyze_needs_falls_back_on_json_generation_failure(self) -> None:
        provider = _FakeProvider(error=RuntimeError("LLM response was not valid JSON."))

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider), \
             patch.object(need_analyzer, "generate_reflection_messages", return_value={}), \
             patch.object(need_analyzer, "save_need_card_result"):
            result = asyncio.run(need_analyzer.analyze_needs("Conversation text", uuid4(), MagicMock()))

        self.assertEqual(
            [item.score for item in result.needs],
            [need_analyzer.DEFAULT_NEED_SCORE] * 8,
        )
        self.assertEqual([item.rank for item in result.needs], list(range(1, 9)))
        self.assertEqual(len(result.top4), 4)

    def test_analyze_needs_falls_back_on_schema_validation_failure(self) -> None:
        provider = _FakeProvider(payload={"needs": [{"code": "Choice"}]})

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider), \
             patch.object(need_analyzer, "generate_reflection_messages", return_value={}), \
             patch.object(need_analyzer, "save_need_card_result"):
            result = asyncio.run(need_analyzer.analyze_needs("Conversation text", uuid4(), MagicMock()))

        self.assertEqual(
            [item.score for item in result.needs],
            [need_analyzer.DEFAULT_NEED_SCORE] * 8,
        )
        self.assertEqual([item.rank for item in result.needs], list(range(1, 9)))

    # 2026-12-03 운영: LLM이 코드를 겹쳐 주면 빠진 욕구를 rank=99로 채우다 검증 오류가 나
    # 대화와 무관한 기본 점수로 저장됐다.
    def test_call_llm_keeps_llm_scores_when_codes_are_duplicated(self) -> None:
        payload = _valid_need_payload()
        codes = [code.value for code in need_analyzer.NeedCode]
        missing = codes[-1]
        payload["needs"][-1] = {"code": codes[0], "score": 5, "rank": 8}
        payload["needs"][-2]["score"] = 10
        provider = _FakeProvider(payload=payload)

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider), \
             self.assertLogs(need_analyzer.logger, level="WARNING") as logs:
            needs = need_analyzer._call_llm("conversation")

        self.assertIn(missing, logs.output[0])
        self.assertEqual([n.rank for n in needs], list(range(1, 9)))
        self.assertEqual(sorted(need_analyzer.NeedCode(n.code).value for n in needs), sorted(codes))
        self.assertEqual(need_analyzer.NeedCode(needs[0].code).value, codes[0])
        self.assertEqual(needs[0].score, 100)
        # 빠진 욕구는 맨 뒤이고, 점수도 LLM이 준 꼴찌(10)보다 높지 않다.
        self.assertEqual(needs[-2].score, 10)
        self.assertEqual(need_analyzer.NeedCode(needs[-1].code).value, missing)
        self.assertEqual(needs[-1].score, 10)

class PersonalizationHintTests(unittest.TestCase):
    def test_build_hint_returns_empty_when_no_selections(self) -> None:
        self.assertEqual(need_analyzer._build_personalization_hint([]), "")

    def test_build_hint_summarizes_top_frequent_codes(self) -> None:
        selections = [
            MagicMock(selected_codes=["Together"]),
            MagicMock(selected_codes=["Together"]),
            MagicMock(selected_codes=["Together"]),
            MagicMock(selected_codes=["Peace"]),
            MagicMock(selected_codes=["Peace"]),
            MagicMock(selected_codes=["Grow"]),
        ]

        hint = need_analyzer._build_personalization_hint(selections)

        self.assertIn("소속감", hint)
        self.assertIn("평온", hint)
        self.assertNotIn("성장", hint)

    def test_build_hint_returns_empty_when_all_counts_tied_at_one(self) -> None:
        """1회씩만 선택된 욕구들은 "자주 선택했다"고 부를 근거가 없으므로
        임의의 2개를 골라 확정적으로 서술하면 안 된다."""
        selections = [
            MagicMock(selected_codes=["Together"]),
            MagicMock(selected_codes=["Peace"]),
            MagicMock(selected_codes=["Grow"]),
        ]

        hint = need_analyzer._build_personalization_hint(selections)

        self.assertEqual(hint, "")

    def test_call_llm_includes_hint_section_when_present(self) -> None:
        provider = _FakeProvider(payload=_valid_need_payload())

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider):
            need_analyzer._call_llm("conversation", personalization_hint="자율, 안전")

        messages, _schema, _options = provider.calls[0]
        self.assertIn("자율, 안전", messages[1].content)

    def test_call_llm_omits_hint_section_when_absent(self) -> None:
        provider = _FakeProvider(payload=_valid_need_payload())

        with patch.object(need_analyzer, "get_llm_provider", return_value=provider):
            need_analyzer._call_llm("conversation")

        messages, _schema, _options = provider.calls[0]
        self.assertNotIn("참고용 사용자 성향 힌트", messages[1].content)

    def test_resolve_hint_rolls_back_session_on_failure(self) -> None:
        """DB 조회 도중 예외가 나면, 이후 save_need_card_result가 오염된
        트랜잭션 위에서 실패하지 않도록 세션을 롤백해야 한다."""
        db = MagicMock()
        db.get.side_effect = RuntimeError("connection lost")

        hint = need_analyzer._resolve_personalization_hint(db, uuid4())

        self.assertEqual(hint, "")
        db.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
