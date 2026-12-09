import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.llm.providers import effective_llm_models, llm_models_summary
from app.core.llm_settings import DEFAULT_LLM_MODEL

_MODEL_ENV = ("LLM_MODEL", "NEED_CARD_MODEL", "JUDGE_MODEL", "LLM_PROVIDER")
D = DEFAULT_LLM_MODEL
ROOT_DIR = Path(__file__).resolve().parents[2]


def _set_env(monkeypatch, **values):
    for key in _MODEL_ENV:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


# 환경변수 조합 -> 기능별 실제 모델. NEED_CARD_MODEL은 LLM_MODEL이 없을 때만 쓰이는 옛 이름이고,
# 판단기는 JUDGE_MODEL이 없으면 감정대화 모델을 따른다.
@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, {"chat": D, "card": D, "desire": D, "task": D, "judge": D}),
        ({"LLM_MODEL": "m1"}, {"chat": "m1", "card": "m1", "desire": "m1", "task": "m1", "judge": "m1"}),
        ({"NEED_CARD_MODEL": "n1"}, {"chat": D, "card": D, "desire": "n1", "task": D, "judge": D}),
        (
            {"LLM_MODEL": "m1", "NEED_CARD_MODEL": "n1"},
            {"chat": "m1", "card": "m1", "desire": "m1", "task": "m1", "judge": "m1"},
        ),
        ({"JUDGE_MODEL": "j1"}, {"chat": D, "card": D, "desire": D, "task": D, "judge": "j1"}),
        (
            {"LLM_MODEL": "m1", "JUDGE_MODEL": "j1"},
            {"chat": "m1", "card": "m1", "desire": "m1", "task": "m1", "judge": "j1"},
        ),
    ],
)
def test_effective_models_table(monkeypatch, env, expected):
    _set_env(monkeypatch, **env)
    assert effective_llm_models() == expected


def test_default_model_is_single_luna_constant(monkeypatch):
    _set_env(monkeypatch)
    assert DEFAULT_LLM_MODEL == "gpt-6-luna"
    assert set(effective_llm_models().values()) == {DEFAULT_LLM_MODEL}


def test_summary_lists_models_without_secrets(monkeypatch):
    _set_env(monkeypatch, LLM_MODEL="m1", JUDGE_MODEL="j1", LLM_PROVIDER="openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-appear")

    line = llm_models_summary()

    assert line == "LLM models | provider=openai chat=m1 card=m1 desire=m1 task=m1 judge=j1"
    assert "sk-should-not-appear" not in line


def test_startup_logs_models():
    # app.backend.main은 다른 테스트가 라우터를 바꿔 끼운 뒤에는 import가 깨지므로 별도 프로세스에서 본다.
    env = os.environ.copy()
    env.setdefault("JWT_SECRET_KEY", "test-llm-models-secret")
    env.setdefault("JWT_REFRESH_SECRET", "test-llm-models-refresh")
    script = (
        "from app.backend.main import _log_llm_models, app\n"
        "assert _log_llm_models in app.router.on_startup\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT_DIR, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().endswith("ok")


# 프로바이더별 설정(출력 상한·타임아웃)이 섞이면 분석 카드·욕구 분석 응답이 잘린다(providers.py 주석).
@pytest.mark.parametrize(
    "getter_name, max_tokens, timeout",
    [
        ("get_backend_provider", 800, 60.0),
        ("get_card_provider", 4000, 60.0),
        ("get_task_provider", 800, 60.0),
        ("get_desire_provider", 3000, 15.0),
    ],
)
def test_provider_settings_per_feature(monkeypatch, getter_name, max_tokens, timeout):
    from app.core.llm import providers

    _set_env(monkeypatch, LLM_PROVIDER="openai")
    for key in ("LLM_MAX_TOKENS", "CARD_MAX_TOKENS", "NEED_CARD_MAX_TOKENS", "LLM_TIMEOUT_SEC"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    getter = getattr(providers, getter_name)
    getter.cache_clear()
    try:
        settings = getter()._settings
    finally:
        getter.cache_clear()

    assert (settings.model, settings.max_tokens, settings.timeout_sec) == (D, max_tokens, timeout)
