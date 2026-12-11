import warnings
from datetime import datetime, timedelta

from app.core.clock import utcnow


def test_utcnow_matches_deprecated_datetime_utcnow():
    # DB 칼럼이 시간대 없는 DateTime()이라 예전 datetime.utcnow()와 같은 값(시간대 없는 UTC)이어야 한다.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        expected = datetime.utcnow()  # noqa: DTZ003 — 바꾸기 전 동작과 비교하는 기준값
    value = utcnow()
    assert value.tzinfo is None
    assert abs(value - expected) < timedelta(seconds=2)
