"""DB 시각 칼럼은 시간대 없는 `DateTime()`이다. UTC 시각을 시간대 없이 넣는다(`datetime.utcnow()`와 같은 값).

`datetime.utcnow()`는 Python 3.12부터 deprecated라 이 함수로 대신한다. 시간대를 붙이는 쪽으로 바꾸려면 칼럼을
`timezone=True`로 옮기는 마이그레이션이 먼저다.
"""

from datetime import datetime, timezone


def utcnow() -> datetime:
    # datetime.UTC는 3.11부터라, 운영 Python 버전을 확인하기 전까지 timezone.utc를 쓴다.
    return datetime.now(timezone.utc).replace(tzinfo=None)
