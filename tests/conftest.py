from __future__ import annotations

import os

# app.backend.core.rate_limit은 import되는 시점의 RATELIMIT_ENABLED 값을 모듈
# 상수로 고정해버려서, 이후 monkeypatch.setenv로는 되돌릴 수 없다. 이 값이
# true로 고정되면 request=None으로 엔드포인트 함수를 직접 호출하는 일부
# 단위 테스트(test_health_llm.py 등)가 깨진다 — conftest.py는 tests/ 트리의
# 다른 어떤 테스트 파일보다도 먼저 로드되므로, 여기서 가장 먼저 기본값을
# 정해줘야 어느 파일이 rate_limit을 먼저 import하든 안전하다.
os.environ.setdefault("RATELIMIT_ENABLED", "false")
# 테스트에서 판단기가 실제 LLM을 부르지 않도록 기본 비활성화(판단기 테스트는 개별로 켠다).
os.environ.setdefault("JUDGE_ENABLED", "false")

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _disable_rate_limit_by_default(monkeypatch):
    # 테스트 환경에서는 기본적으로 Rate Limiting 비활성화
    # rate_limit.py를 import하기 전에 설정해야 함
    monkeypatch.setenv("RATELIMIT_ENABLED", "false")


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


@pytest.fixture
def add_analysis_card():
    """AnalysisCard row를 만들어 커밋하는 팩토리. fields를 안 넘기면
    콘텐츠 필드가 모두 None인 빈 카드가 생성된다."""

    def _add(db, session_id, **fields):
        from app.analyze.models import AnalysisCard

        card = AnalysisCard(session_id=session_id, **fields)
        db.add(card)
        db.commit()
        db.refresh(card)
        return card

    return _add


@pytest.fixture
def wait_until():
    """조건이 참이 될 때까지 기다린다. 서버가 이벤트를 보낸 뒤에 하는 작업은 연결을 연 채 이걸로 기다린다
    (받자마자 닫으면 병렬 실행처럼 느릴 때 그 작업이 끝나기 전에 확인하거나 취소된다)."""
    import time

    def _wait(predicate, *, timeout: float = 5.0, interval: float = 0.02, message: str = "조건이 제때 충족되지 않음"):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                raise AssertionError(message)
            time.sleep(interval)

    return _wait
