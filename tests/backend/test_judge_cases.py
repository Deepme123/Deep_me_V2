"""판단기 문장 모음(tests/judge_cases)이 서버 흐름 규칙과 맞물리는지 LLM 없이 확인한다."""
from __future__ import annotations

import json

import pytest

from app.backend.services.judge_types import JudgeResult
from scripts.judge_cases_eval import CASES, CHECKS, outcome, wrong

DATA = json.loads(CASES.read_text())


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda c: f"{c['context']}-{c['text']}")
def test_a_correct_judge_gives_the_expected_behaviour(case):
    ends, safe = case.get("ends", False), case.get("safe", False)
    judge = JudgeResult(wrap=ends, stop=ends, safety_ok=safe, secured=safe, risk=case.get("risk", False),
                        strained=case.get("strained", False), hopeless=case.get("hopeless", False))
    assert any(k in case for k in CHECKS)
    assert wrong(case, outcome(case, DATA["contexts"][case["context"]], judge)) == []


def test_a_wrong_judge_is_counted():
    context = DATA["contexts"]["살피는중"]
    case = {"text": "그만할래", "ends": True, "safe": False}
    assert wrong(case, outcome(case, context, JudgeResult(safety_ok=True))) == ["ends", "safe"]
