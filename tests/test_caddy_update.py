"""deploy/oracle-test/deepme-caddy-update.sh: 연결이 없을 때만 Caddy를 올린다. apt·ss 등은 가짜 명령으로 바꾼다."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/oracle-test/deepme-caddy-update.sh"

# 설정 파일을 유지하고, needrestart가 앱을 재시작하지 않게 한다.
UPGRADE = "--force-confold install -y -qq --only-upgrade caddy suspend=1"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash 필요")


@pytest.fixture
def run(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.touch()
    caddyfile = tmp_path / "Caddyfile"
    caddyfile.write_text("{\n\tservers {\n\t\tprotocols h1 h2\n\t}\n}\n\napi.example.test {\n}\n")

    def _run(*, candidate="2.0", connections=(0,), ss_exit=0, health_exit=0, update_exit=0, status="installed"):
        """connections: 확인할 때마다의 연결 수(마지막 값이 반복된다)."""
        counts = tmp_path / "counts"
        counts.write_text("\n".join(map(str, connections)) + "\n")
        stubs = {
            "apt-get": f'echo "apt-get $* suspend=$NEEDRESTART_SUSPEND" >> "$CALLS"; [[ "$*" != *" update "* ]] || exit {update_exit}',
            "dpkg-query": f'[[ "$*" == *Status* ]] && printf {status} || printf 1.0',
            "apt-cache": f'printf "caddy:\\n  Installed: 1.0\\n  Candidate: {candidate}\\n"',
            "ss": f'''echo "ss $*" >> "$CALLS"
[ {ss_exit} -eq 0 ] || exit {ss_exit}
n=$(head -1 "{counts}")
[ "$(wc -l < "{counts}")" -gt 1 ] && {{ tail -n +2 "{counts}" > "{counts}.t"; mv "{counts}.t" "{counts}"; }}
for ((k = 0; k < n; k++)); do echo conn; done''',
            "sleep": 'echo "sleep $*" >> "$CALLS"',
            "curl": f'echo "curl $*" >> "$CALLS"; exit {health_exit}',
        }
        for name, body in stubs.items():
            path = bin_dir / name
            path.write_text(f"#!/usr/bin/env bash\n{body}\n")
            path.chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(calls), "CADDYFILE": str(caddyfile)}
        done = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
        return done, calls.read_text()

    return _run


def test_up_to_date_does_nothing(run):
    done, calls = run(candidate="1.0")
    assert done.returncode == 0 and "install" not in calls


def test_updates_when_idle_and_checks_the_site(run):
    done, calls = run()
    assert done.returncode == 0, done.stderr
    assert UPGRADE in calls and "sleep" not in calls
    assert "ss -Htn state established ( sport = :8000 )" in calls and "Lock::Timeout" not in calls
    assert "https://api.example.test/health" in calls


def test_waits_until_the_connection_closes(run):
    done, calls = run(connections=(2, 1, 0))
    assert done.returncode == 0 and calls.count("sleep 610") == 2 and UPGRADE in calls


def test_never_updates_while_someone_is_connected(run):
    done, calls = run(connections=(1,))
    assert done.returncode == 1 and "미룸" in done.stderr and UPGRADE not in calls


def test_does_not_treat_a_failed_connection_check_as_idle(run):
    done, calls = run(ss_exit=1)
    assert done.returncode != 0 and UPGRADE not in calls


def test_fails_when_no_candidate_or_site_down(run):
    done, calls = run(candidate="(none)")
    assert done.returncode == 1 and "install" not in calls
    done, _ = run(health_exit=22)
    assert done.returncode == 1 and "응답하지 않음" in done.stderr


def test_failed_refresh_or_broken_package_is_not_up_to_date(run):
    done, calls = run(candidate="1.0", update_exit=100)
    assert done.returncode != 0 and "APT::Update::Error-Mode=any" in calls
    done, _ = run(candidate="1.0", status="half-configured")
    assert done.returncode == 1 and "dpkg --configure -a" in done.stderr
