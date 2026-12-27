import os

# 로컬/개발 환경 판정. APP_ENV를 지정하지 않은 배포 환경은 기본값이
# 이 화이트리스트에 없으므로 관련 플래그가 실수로 켜져 있어도 발동하지 않는다.
_LOCAL_APP_ENVS = {"development", "local"}

ENV_PROD = "운영 서버"
ENV_TEST = "테스트 서버"
ENV_LOCAL = "local"

# 배포 서버(Oracle VM)는 DEPLOY_ENV로 테스트·운영을 밝힌다. 그 밖의 값은 없는 것으로 본다.
_DEPLOY_ENV_TEST = "test"
_DEPLOY_ENV_PROD = "prod"


def _deploy_env() -> str:
    value = os.getenv("DEPLOY_ENV", "").strip().lower()
    return value if value in (_DEPLOY_ENV_TEST, _DEPLOY_ENV_PROD) else ""


def is_local_runtime() -> bool:
    return os.getenv("APP_ENV", "production").lower() in _LOCAL_APP_ENVS


def is_test_runtime() -> bool:
    """테스트 런타임(프롬프트 연구 API 등): 로컬/개발 환경 또는 DEPLOY_ENV=test 서버."""
    return is_local_runtime() or _deploy_env() == _DEPLOY_ENV_TEST


def runtime_env_label() -> str:
    """알림에 붙일 실행 환경 이름."""
    deploy_env = _deploy_env()
    if deploy_env:
        return ENV_TEST if deploy_env == _DEPLOY_ENV_TEST else ENV_PROD
    return ENV_LOCAL


def api_docs_enabled() -> bool:
    """Swagger UI·ReDoc·openapi.json 공개 여부. 운영은 API 구조가 노출되지 않게 끄고, 로컬·테스트 서버만 켠다."""
    return is_test_runtime()
