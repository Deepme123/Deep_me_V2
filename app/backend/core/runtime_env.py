import os

# 로컬/개발 환경 판정. APP_ENV를 지정하지 않은 배포 환경(Render 등)은 기본값이
# 이 화이트리스트에 없으므로 관련 플래그가 실수로 켜져 있어도 발동하지 않는다.
_LOCAL_APP_ENVS = {"development", "local"}

# 테스트 런타임(프롬프트 연구 API 등)은 로컬/개발 환경에 더해 Render 테스트 서비스도 허용한다.
# RENDER_SERVICE_ID/NAME은 Render가 서비스마다 자동 주입한다. 실제 서비스는
# render.yaml(Blueprint)로 만든 게 아니라서 이름이 render.yaml과 다르다 — 테스트 `Deep_me_test_server`, 운영 `Deep_me_V2`.
# 이름은 대시보드에서 바뀔 수 있으므로 불변인 서비스 ID를 우선 기준으로 쓴다.
# 운영 서비스(srv-d267fau3jp1c73cmcr1g / Deep_me_V2)는 어느 목록에도 없으므로 계속 차단된다.
_TEST_RENDER_SERVICE_IDS = {"srv-d9j0musm0tmc73a7ntv0"}
_TEST_RENDER_SERVICE_NAMES = {"Deep_me_test_server"}
_PROD_RENDER_SERVICE_IDS = {"srv-d267fau3jp1c73cmcr1g"}
_PROD_RENDER_SERVICE_NAMES = {"Deep_me_V2"}

ENV_PROD = "운영 서버"
ENV_TEST = "테스트 서버"
ENV_LOCAL = "local"

# Render 밖(Oracle VM 등)에 띄운 서버는 RENDER_*가 없으므로 DEPLOY_ENV로 직접 밝힌다.
# 값이 있으면 Render 판별보다 우선한다. 그 밖의 값은 없는 것으로 본다.
_DEPLOY_ENV_TEST = "test"
_DEPLOY_ENV_PROD = "prod"


def _deploy_env() -> str:
    value = os.getenv("DEPLOY_ENV", "").strip().lower()
    return value if value in (_DEPLOY_ENV_TEST, _DEPLOY_ENV_PROD) else ""


def is_local_runtime() -> bool:
    return os.getenv("APP_ENV", "production").lower() in _LOCAL_APP_ENVS


def is_test_runtime() -> bool:
    if is_local_runtime():
        return True
    deploy_env = _deploy_env()
    if deploy_env:
        # 운영이라고 밝힌 서버는 Render 서비스 이름이 무엇이든 테스트로 보지 않는다.
        return deploy_env == _DEPLOY_ENV_TEST
    return (
        os.getenv("RENDER_SERVICE_ID", "") in _TEST_RENDER_SERVICE_IDS
        or os.getenv("RENDER_SERVICE_NAME", "") in _TEST_RENDER_SERVICE_NAMES
    )


def runtime_env_label() -> str:
    """알림에 붙일 실행 환경 이름. 알 수 없는 Render 서비스는 서비스 이름을 그대로 쓴다."""
    deploy_env = _deploy_env()
    if deploy_env:
        return ENV_TEST if deploy_env == _DEPLOY_ENV_TEST else ENV_PROD
    service_id = os.getenv("RENDER_SERVICE_ID", "")
    service_name = os.getenv("RENDER_SERVICE_NAME", "")
    # 서비스 ID는 바뀌지 않으므로 먼저 보고, 모르는 ID일 때만 이름을 본다.
    if service_id in _PROD_RENDER_SERVICE_IDS:
        return ENV_PROD
    if service_id in _TEST_RENDER_SERVICE_IDS:
        return ENV_TEST
    if service_name in _PROD_RENDER_SERVICE_NAMES:
        return ENV_PROD
    if service_name in _TEST_RENDER_SERVICE_NAMES:
        return ENV_TEST
    return service_name or service_id or ENV_LOCAL


def api_docs_enabled() -> bool:
    """Swagger UI·ReDoc·openapi.json 공개 여부. 운영은 API 구조가 노출되지 않게 끄고, 로컬·테스트 서버만 켠다."""
    return is_test_runtime()
