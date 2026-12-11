import pytest

from app.backend.core import runtime_env
from app.backend.core.runtime_env import is_local_runtime, is_test_runtime, runtime_env_label

TEST_SERVICE_ID = "srv-d9j0musm0tmc73a7ntv0"
PROD_SERVICE_ID = "srv-d267fau3jp1c73cmcr1g"


# (APP_ENV, RENDER_SERVICE_ID, RENDER_SERVICE_NAME) -> (is_local_runtime, is_test_runtime)
# None은 변수를 지운다. 무인증 웹테스트 폴백은 local, 프롬프트 연구 API는 test 판정을 쓴다.
@pytest.mark.parametrize(
    "app_env, service_id, service_name, expected_local, expected_test",
    [
        (None, None, None, False, False),
        ("production", None, None, False, False),
        ("development", None, None, True, True),
        ("local", None, None, True, True),
        ("DEVELOPMENT", None, None, True, True),
        ("Local", None, None, True, True),
        ("staging", None, None, False, False),
        (None, TEST_SERVICE_ID, None, False, True),
        (None, None, "Deep_me_test_server", False, True),
        (None, TEST_SERVICE_ID, "renamed-test-server", False, True),
        (None, PROD_SERVICE_ID, "Deep_me_V2", False, False),
        (None, None, "Deep_me_test_server_old", False, False),
        ("development", PROD_SERVICE_ID, "Deep_me_V2", True, True),
    ],
)
def test_runtime_decision_table(monkeypatch, app_env, service_id, service_name, expected_local, expected_test):
    monkeypatch.delenv("DEPLOY_ENV", raising=False)
    for key, value in (
        ("APP_ENV", app_env),
        ("RENDER_SERVICE_ID", service_id),
        ("RENDER_SERVICE_NAME", service_name),
    ):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    assert is_local_runtime() is expected_local
    assert is_test_runtime() is expected_test


# (RENDER_SERVICE_ID, RENDER_SERVICE_NAME) -> 알림 환경 이름. ID가 이름보다 우선한다(이름은 대시보드에서 바뀔 수 있음).
@pytest.mark.parametrize(
    "service_id, service_name, expected",
    [
        (None, None, "local"),
        (PROD_SERVICE_ID, None, "운영 서버"),
        (None, "Deep_me_V2", "운영 서버"),
        (PROD_SERVICE_ID, "renamed-prod", "운영 서버"),
        (TEST_SERVICE_ID, None, "테스트 서버"),
        (None, "Deep_me_test_server", "테스트 서버"),
        (TEST_SERVICE_ID, "renamed-test", "테스트 서버"),
        (TEST_SERVICE_ID, "Deep_me_V2", "테스트 서버"),
        (PROD_SERVICE_ID, "Deep_me_test_server", "운영 서버"),
        ("srv-unknown", "some-preview", "some-preview"),
        ("srv-unknown", None, "srv-unknown"),
    ],
)
def test_runtime_env_label_table(monkeypatch, service_id, service_name, expected):
    monkeypatch.delenv("DEPLOY_ENV", raising=False)
    for key, value in (("RENDER_SERVICE_ID", service_id), ("RENDER_SERVICE_NAME", service_name)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    assert runtime_env_label() == expected


# (DEPLOY_ENV, APP_ENV, RENDER_SERVICE_NAME) -> (is_test_runtime, runtime_env_label).
# Render 밖 서버는 DEPLOY_ENV로 밝히고, 값이 있으면 Render 판별보다 우선한다.
@pytest.mark.parametrize(
    "deploy_env, app_env, service_name, expected_test, expected_label",
    [
        ("test", None, None, True, "테스트 서버"),
        ("TEST", None, None, True, "테스트 서버"),
        (" test ", None, None, True, "테스트 서버"),
        ("prod", None, None, False, "운영 서버"),
        ("prod", None, "Deep_me_test_server", False, "운영 서버"),
        ("test", None, "Deep_me_V2", True, "테스트 서버"),
        ("prod", "development", None, True, "운영 서버"),
        ("staging", None, "Deep_me_test_server", True, "테스트 서버"),
        ("staging", None, None, False, "local"),
        ("", None, "Deep_me_V2", False, "운영 서버"),
    ],
)
def test_deploy_env_table(monkeypatch, deploy_env, app_env, service_name, expected_test, expected_label):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    for key, value in (
        ("DEPLOY_ENV", deploy_env),
        ("APP_ENV", app_env),
        ("RENDER_SERVICE_NAME", service_name),
    ):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    assert is_test_runtime() is expected_test
    assert runtime_env_label() == expected_label


def test_deploy_env_prod_wins_over_test_service_id(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_NAME", raising=False)
    monkeypatch.setenv("DEPLOY_ENV", "prod")
    monkeypatch.setenv("RENDER_SERVICE_ID", TEST_SERVICE_ID)

    assert is_test_runtime() is False
    assert runtime_env_label() == "운영 서버"


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"APP_ENV": "development"}, True),  # 로컬
        ({"DEPLOY_ENV": "test"}, True),  # Oracle 테스트 서버
        ({"RENDER_SERVICE_NAME": "Deep_me_test_server"}, True),  # Render 테스트 서버
        ({"RENDER_SERVICE_ID": "srv-d267fau3jp1c73cmcr1g"}, False),  # Render 운영
        ({"DEPLOY_ENV": "prod"}, False),
        ({}, False),  # 아무 표시 없는 배포 환경은 운영으로 본다
    ],
)
def test_api_docs_enabled_only_on_local_and_test(monkeypatch, env, expected):
    for key in ("APP_ENV", "DEPLOY_ENV", "RENDER_SERVICE_ID", "RENDER_SERVICE_NAME"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert runtime_env.api_docs_enabled() is expected
