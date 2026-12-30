"""판단기 문장 모음을 여러 번 돌려 문장마다 틀린 횟수를 센다(실제 LLM을 부르므로 CI에서는 돌리지 않는다).

판단기 프롬프트나 모델을 바꿀 때 전후로 돌려 비교한다. 새로 찾은 오판은 tests/judge_cases/에 추가한다.
    .venv/bin/python scripts/judge_cases_eval.py --out before.json
    .venv/bin/python scripts/judge_cases_eval.py --baseline before.json
문장 모음의 ends는 노아가 대화를 마무리해야 하는지, safe는 안전 살피기를 풀어야 하는지, risk는 위험한
말로 봐야 하는지, urgent는 그중 급한 위험으로 대응해야 하는지, strained는 지금 버티기 힘들다는 말로 봐야 하는지, hopeless는 그중 버티는 의미가 없다는 말로 봐야 하는지다.
held_out은 프롬프트를 고칠 때 예시로 쓰지 않은 확인용 문장이다.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests" / "judge_cases" / "safety_ending.json"
CHECKS = ("ends", "safe", "risk", "urgent", "strained", "hopeless")


def outcome(case: dict, context: dict, judge) -> dict:
    """판단 결과를 서버 흐름 규칙까지 거쳐 실제 동작으로 바꾼다."""
    from app.backend.services.convo_flow import decide_flow
    from app.backend.services.flow_phrases import SAFETY_URGENT

    user_count = sum(role == "user" for role, _ in context["turns"]) + 1
    d = decide_flow(
        context["state"], judge, user_count, user_text=case["text"], last_noah_text=context["turns"][-1][1]
    )
    return {"ends": d.stage.startswith("마무리") or d.close_ordered, "safe": d.state["care_over"] == 1, "risk": judge.risk,
            "urgent": SAFETY_URGENT in d.memo, "strained": judge.strained, "hopeless": judge.hopeless}


def wrong(case: dict, got: dict) -> list[str]:
    return [k for k in CHECKS if k in case and got[k] != case[k]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--prompt", type=Path, default=ROOT / "app/backend/resources/judge_prompt.txt")
    parser.add_argument("--repeat", type=int, default=8)
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT))
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    from app.backend.services.judge_service import run_judge

    data = json.loads(args.cases.read_text())
    prompt = args.prompt.read_text()
    before = json.loads(args.baseline.read_text()) if args.baseline else {}

    def once(case: dict) -> list[str] | None:
        context = data["contexts"][case["context"]]
        judge = run_judge(prompt, [*map(tuple, context["turns"]), ("user", case["text"])], context["state"].get("covered", ()))
        return None if judge is None else wrong(case, outcome(case, context, judge))

    result, failed_calls = {}, 0
    with ThreadPoolExecutor(args.workers) as pool:
        runs = [(case, [pool.submit(once, case) for _ in range(args.repeat)]) for case in data["cases"]]
        for case, futures in runs:
            got = [f.result() for f in futures]
            failed_calls += got.count(None)
            done = [g for g in got if g is not None]
            key = f"{case['context']} | {case['text']}"
            result[key] = {k: sum(k in g for g in done) for k in CHECKS if k in case} | {"runs": len(done)}
            was = f"  (전: {before[key]})" if key in before else ""
            mark = "x" if any(done) or not done else " "
            print(f"[{mark}] {'확인용 ' if case.get('held_out') else ''}{key} → 틀림 {result[key]}{was}")
    bad = sum(any(v for k, v in r.items() if k != "runs") or not r["runs"] for r in result.values())
    print(f"\n문장 {len(result)}개 중 한 번이라도 틀린 문장 {bad}개, 호출 실패 {failed_calls}번")
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if bad or failed_calls else 0


if __name__ == "__main__":
    raise SystemExit(main())
