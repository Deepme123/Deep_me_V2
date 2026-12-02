import asyncio
import logging
import os
from types import SimpleNamespace

os.environ.setdefault("JWT_SECRET_KEY", "test_secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test_refresh_secret")
os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from fastapi import HTTPException

from app.backend.routers import auth


class _FakeHttp:
    def __init__(self, status_code: int):
        self._status_code = status_code

    async def get(self, *_args, **_kwargs):
        return SimpleNamespace(status_code=self._status_code, json=lambda: {})


# Google 응답 상태 -> 남길 로그 레벨. 5xx(Google 장애)와 429(한도 초과)는 ERROR라 알림이 가고,
# 나머지 4xx(토큰 만료·위조)는 WARNING.
@pytest.mark.parametrize(
    "status_code, expected_level",
    [
        (500, logging.ERROR),
        (503, logging.ERROR),
        (429, logging.ERROR),
        (401, logging.WARNING),
        (403, logging.WARNING),
        (400, logging.WARNING),
    ],
)
@pytest.mark.parametrize(
    "call",
    [
        lambda http: auth._fetch_userinfo_with_access_token(http, "token"),
        lambda http: auth._verify_id_token_and_extract(http, "token", google_client_id="client"),
    ],
    ids=["userinfo", "tokeninfo"],
)
def test_google_failure_log_level(caplog, call, status_code, expected_level):
    with caplog.at_level(logging.INFO, logger=auth.logger.name), pytest.raises(HTTPException) as err:
        asyncio.run(call(_FakeHttp(status_code)))

    assert err.value.status_code == 400
    records = [r for r in caplog.records if r.name == auth.logger.name]
    assert [r.levelno for r in records] == [expected_level]
    assert f"status={status_code}" in records[0].getMessage()
