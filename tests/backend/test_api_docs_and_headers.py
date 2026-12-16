import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-api-docs-headers")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-api-docs-headers-refresh")

import importlib

import pytest
from fastapi.testclient import TestClient

from app.backend import main


@pytest.mark.parametrize(("env", "expected"), [({"DEPLOY_ENV": "test"}, 200), ({"DEPLOY_ENV": "prod"}, 404)])
def test_docs_routes_follow_runtime_decision(monkeypatch, env, expected):
    # 앱이 판정 결과로 문서 경로를 켜고 끄는지(배선). 판정 자체는 test_runtime_env의 표로 고정한다.
    # 앱은 import 시점에 판정하므로 환경을 바꾼 뒤 모듈을 다시 읽고, 끝나면 원래 환경으로 되돌려 다시 읽는다.
    # 로컬 .env·셸의 APP_ENV=development 등이 판정을 덮지 않게 판정 입력을 모두 지우고 시작한다.
    for key in ("APP_ENV", "DEPLOY_ENV", "RENDER_SERVICE_ID", "RENDER_SERVICE_NAME"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    try:
        importlib.reload(main)
        client = TestClient(main.app)
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == expected, path
    finally:
        monkeypatch.undo()
        importlib.reload(main)


def test_responses_carry_security_headers():
    client = TestClient(main.app)
    response = client.get("/health")
    assert response.headers["strict-transport-security"] == "max-age=31536000"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-type"] == "application/json; charset=utf-8"
