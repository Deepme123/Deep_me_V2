"""Oracle 배포 알림(deploy/oracle-test/notify-discord.sh)의 변경 내역(#165).

목록 규칙은 changes.jq를 직접, 알림 스크립트는 가짜 gh·curl을 PATH 앞에 두고 실제로 돌려 확인한다.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/oracle-test/notify-discord.sh"
CHANGES_JQ = ROOT / "deploy/oracle-test/changes.jq"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq 필요")


def _commit(message: str, parents: int = 1) -> dict:
    return {"parents": [{"sha": f"p{i}"} for i in range(parents)], "commit": {"message": message}}


def _changes(compare: dict) -> str:
    out = subprocess.run(
        ["jq", "-r", "-f", str(CHANGES_JQ)], input=json.dumps(compare), capture_output=True, text=True, check=True
    )
    return out.stdout.rstrip("\n")


def test_changes_lists_subjects_without_merge_commits():
    compare = {
        "commits": [
            _commit("feat: a (#1) (#2)\n\nRefs #1"),
            _commit("Merge pull request #3 from Deepme123/develop", parents=2),
            _commit("fix: b (#4)"),
        ]
    }
    assert _changes(compare) == "- feat: a (#1) (#2)\n- fix: b (#4)"


@pytest.mark.parametrize("compare", [{"commits": []}, {}, {"commits": [_commit("Merge x", parents=2)]}])
def test_changes_empty(compare):
    assert _changes(compare) == "변경 내역 없음"


def test_changes_trims_long_subject():
    out = _changes({"commits": [_commit("가" * 200)]})
    assert out == "- " + "가" * 150 + "…"


def test_changes_overflow_keeps_under_limit_and_counts_rest():
    subjects = [f"feat: 변경 {i:02d} " + "나" * 40 for i in range(40)]
    out = _changes({"commits": [_commit(s) for s in subjects]})
    lines = out.split("\n")
    assert len(out) <= 900
    shown = len(lines) - 1
    assert lines[-1] == f"- 외 {len(subjects) - shown}건"
    assert lines[:shown] == [f"- {s}" for s in subjects[:shown]]


def _fake_bin(tmp_path: Path, *, run_lookup_ok: bool, previous_sha: str | None) -> Path:
    """gh: 커밋·실행·워크플로 실행 목록·compare를 고정 응답으로. curl: 보낸 본문을 파일에 남긴다."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "commit.json").write_text(
        json.dumps({"commit": {"message": "Merge pull request #9 from Deepme123/develop"},
                    "author": {"login": "me"}, "parents": [{"sha": "parent1"}, {"sha": "parent2"}]})
    )
    (tmp_path / "compare.json").write_text(json.dumps({"commits": [_commit("feat: 새 기능 (#7)"), _commit("Merge y", 2)]}))
    runs = {"workflow_runs": ([{"id": 111, "head_sha": "cur"}] + ([{"id": 100, "head_sha": previous_sha}] if previous_sha else []))}
    (tmp_path / "runs.json").write_text(json.dumps(runs))
    (tmp_path / "run.json").write_text(json.dumps({"workflow_id": 42}))
    # 실제 gh처럼 응답(JSON)을 돌려주고, --jq가 있으면 그 식을 적용한다(스크립트의 jq 식까지 함께 시험).
    gh = f"""#!/usr/bin/env bash
echo "$*" >> {tmp_path}/gh_calls.txt
path="$2"; shift 2; q=""
while [ $# -gt 0 ]; do [ "$1" = --jq ] && q="$2"; shift; done
case "$path" in
  */commits/*) f=commit.json ;;
  */actions/runs/111) {"f=run.json" if run_lookup_ok else "exit 1"} ;;
  */actions/workflows/42/runs*) f=runs.json ;;
  */compare/*) f=compare.json ;;
  *) exit 1 ;;
esac
if [ -n "$q" ]; then jq -r "$q" {tmp_path}/$f; else cat {tmp_path}/$f; fi
"""
    curl = f"""#!/usr/bin/env bash
cat > {tmp_path}/payload.json
"""
    for name, body in (("gh", gh), ("curl", curl)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return bin_dir


def _run_notify(tmp_path: Path, bin_dir: Path, **extra) -> tuple[dict, str]:
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RESULT": "success", "CI_RESULT": "success", "DEPLOYED_SHA": "abcdef1234567890",
        "RUN_URL": "https://example/run", "GH_TOKEN": "x", "REPO": "o/r", "ENV_LABEL": "운영·Oracle",
        "DEPLOY_URL": "https://api.example", "SERVICE": "deepme-prod", "DISCORD_WEBHOOK_URL": "https://hook",
        "GITHUB_RUN_ID": "111", **extra,
    }
    subprocess.run(["bash", str(SCRIPT)], env=env, check=True, capture_output=True, text=True)
    calls = (tmp_path / "gh_calls.txt").read_text()
    return json.loads((tmp_path / "payload.json").read_text()), calls


def _field(payload: dict, name: str) -> str | None:
    return next((f["value"] for f in payload["embeds"][0]["fields"] if f["name"] == name), None)


def test_notify_adds_changes_since_last_successful_run(tmp_path):
    bin_dir = _fake_bin(tmp_path, run_lookup_ok=True, previous_sha="prevsha")
    payload, calls = _run_notify(tmp_path, bin_dir, CHANGES="true")
    assert _field(payload, "변경 내역") == "- feat: 새 기능 (#7)"
    assert "compare/prevsha...abcdef1234567890" in calls


def test_notify_falls_back_to_first_parent_without_previous_success(tmp_path):
    bin_dir = _fake_bin(tmp_path, run_lookup_ok=True, previous_sha=None)
    payload, calls = _run_notify(tmp_path, bin_dir, CHANGES="true")
    assert "compare/parent1...abcdef1234567890" in calls
    assert _field(payload, "변경 내역") == "- feat: 새 기능 (#7)"


def test_notify_falls_back_when_run_lookup_fails(tmp_path):
    bin_dir = _fake_bin(tmp_path, run_lookup_ok=False, previous_sha="prevsha")
    _, calls = _run_notify(tmp_path, bin_dir, CHANGES="true")
    assert "compare/parent1...abcdef1234567890" in calls


def test_notify_without_changes_flag_keeps_single_commit_message(tmp_path):
    bin_dir = _fake_bin(tmp_path, run_lookup_ok=True, previous_sha="prevsha")
    payload, calls = _run_notify(tmp_path, bin_dir)
    assert _field(payload, "변경 내역") is None
    assert "compare/" not in calls
    assert _field(payload, "커밋").startswith("`abcdef1` — Merge pull request #9")
