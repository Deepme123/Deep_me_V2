import pytest

from app.backend.core import runtime_env
from app.backend.core.runtime_env import is_local_runtime, is_test_runtime, runtime_env_label


def _set_env(monkeypatch, **values):
    for key, value in values.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)


# (APP_ENV, DEPLOY_ENV) -> (is_local_runtime, is_test_runtime, runtime_env_label)
# None은 변수를 지운다. 무인증 웹테스트 폴백은 local, 프롬프트 연구 API·API 문서는 test 판정을 쓴다.
@pytest.mark.parametrize(
    "app_env, deploy_env, expected_local, expected_test, expected_label",
    [
        (None, None, False, False, "local"),
        ("production", None, False, False, "local"),
        ("development", None, True, True, "local"),
        ("local", None, True, True, "local"),
        ("DEVELOPMENT", None, True, True, "local"),
        ("Local", None, True, True, "local"),
        ("staging", None, False, False, "local"),
        (None, "test", False, True, "테스트 서버"),
        (None, "TEST", False, True, "테스트 서버"),
        (None, " test ", False, True, "테스트 서버"),
        (None, "prod", False, False, "운영 서버"),
        ("development", "prod", True, True, "운영 서버"),  # 로컬이면 운영 표시가 있어도 테스트 런타임
        (None, "staging", False, False, "local"),  # 모르는 값은 없는 것으로 본다
        (None, "", False, False, "local"),
    ],
)
def test_runtime_decision_table(monkeypatch, app_env, deploy_env, expected_local, expected_test, expected_label):
    _set_env(monkeypatch, APP_ENV=app_env, DEPLOY_ENV=deploy_env)

    assert is_local_runtime() is expected_local
    assert is_test_runtime() is expected_test
    assert runtime_env_label() == expected_label


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"APP_ENV": "development"}, True),  # 로컬
        ({"DEPLOY_ENV": "test"}, True),  # 테스트 서버
        ({"DEPLOY_ENV": "prod"}, False),
        ({}, False),  # 아무 표시 없는 배포 환경은 운영으로 본다
    ],
)
def test_api_docs_enabled_only_on_local_and_test(monkeypatch, env, expected):
    for key in ("APP_ENV", "DEPLOY_ENV"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert runtime_env.api_docs_enabled() is expected
