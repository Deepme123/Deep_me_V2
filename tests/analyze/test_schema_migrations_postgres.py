"""0024(#195)가 stamp로 시작한 운영 DB의 차이를 실제로 맞추는지 Postgres에서 고정한다.

빈 DB에 처음부터 적용하는 CI `alembic check`는 0024가 아무것도 안 하는 경로만 탄다. 그래서 0023 상태의 DB에 운영 DB의
차이(2026-12-24 조회)를 재현해 넣고 0024를 돌린다. DB를 0023으로 내렸다 올리므로 마이그레이션 전용 DB에서만 돈다:
`ALEMBIC_PG_DRIFT_TEST=1`과 Postgres `DATABASE_URL`이 있을 때만(CI migrations job).
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT_DIR = Path(__file__).resolve().parents[2]
DB_URL = os.getenv("DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    os.getenv("ALEMBIC_PG_DRIFT_TEST") != "1" or not DB_URL.startswith("postgresql"),
    reason="Postgres 마이그레이션 전용 DB에서만(ALEMBIC_PG_DRIFT_TEST=1)",
)

USER_ID = "11111111-1111-1111-1111-111111111111"
LIVE_SESSION = "aaaaaaaa-0000-0000-0000-000000000001"
ORPHAN_SESSION = "bbbbbbbb-0000-0000-0000-000000000002"

# 운영 DB의 차이: 사용자 FK 없음, 대화 기록 FK에 CASCADE 없음, 유니크 제약 없음, 인덱스 이름 다름, 모델에 없는 인덱스 2개.
PROD_DRIFT_SQL = [
    "ALTER TABLE emotionsession DROP CONSTRAINT emotionsession_user_id_fkey",
    "ALTER TABLE emotionstep DROP CONSTRAINT emotionstep_session_id_fkey",
    "ALTER TABLE emotionstep ADD CONSTRAINT emotionstep_session_id_fkey "
    "FOREIGN KEY (session_id) REFERENCES emotionsession(session_id)",
    "ALTER TABLE emotionstep DROP CONSTRAINT uq_emotionstep_session_order",
    "DROP INDEX ix_emotionstep_session_id",
    "ALTER INDEX ix_emotionstep_session_order RENAME TO idx_emotionstep_session_order",
    "CREATE INDEX idx_emotionsession_started_at ON emotionsession (started_at)",
    "CREATE INDEX ix_refreshtoken_jti ON refreshtoken (jti)",
]


def _alembic(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT_DIR,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )


def _constraints(conn) -> set[tuple[str, str]]:
    rows = conn.execute(
        text(
            "SELECT conname, confdeltype::text FROM pg_constraint "
            "WHERE conrelid IN ('emotionstep'::regclass, 'emotionsession'::regclass) AND contype IN ('f', 'u')"
        )
    )
    return {(name, deltype) for name, deltype in rows}


def _indexes(conn) -> set[str]:
    rows = conn.execute(
        text(
            "SELECT indexname FROM pg_indexes "
            "WHERE tablename IN ('emotionstep', 'emotionsession', 'refreshtoken') AND indexname NOT LIKE '%pkey'"
        )
    )
    return {name for (name,) in rows}


@pytest.fixture
def engine():
    eng = create_engine(DB_URL)
    assert _alembic("upgrade", "head").returncode == 0
    yield eng
    # 다음 실행·CI 다음 단계를 위해 head로 되돌린다.
    _alembic("upgrade", "head")
    eng.dispose()


def test_0024_aligns_prod_drift_and_removes_orphans(engine):
    assert _alembic("downgrade", "0023_drop_usertask").returncode == 0
    with engine.begin() as conn:
        for sql in PROD_DRIFT_SQL:
            conn.execute(text(sql))
        conn.execute(
            text("INSERT INTO \"user\"(user_id, name, email, created_at) VALUES (:u, 'a', :e, now())"),
            {"u": USER_ID, "e": f"{USER_ID}@example.com"},
        )
        conn.execute(
            text(
                "INSERT INTO emotionsession(session_id, user_id, started_at) VALUES "
                "(:live, :u, now()), (:orphan, '22222222-2222-2222-2222-222222222222', now())"
            ),
            {"live": LIVE_SESSION, "orphan": ORPHAN_SESSION, "u": USER_ID},
        )
        conn.execute(
            text(
                "INSERT INTO emotionstep(step_id, session_id, step_order, step_type, user_input, gpt_response, created_at) "
                "VALUES (gen_random_uuid(), :live, 1, 'user', 'hi', '', now()), "
                "(gen_random_uuid(), :orphan, 1, 'user', 'orphan', '', now()), "
                "(gen_random_uuid(), :orphan, 2, 'assistant', '', 'orphan', now())"
            ),
            {"live": LIVE_SESSION, "orphan": ORPHAN_SESSION},
        )
        # analysiscard FK는 CASCADE가 없어, 0024가 카드를 먼저 지우지 않으면 고아 세션 삭제가 실패한다.
        conn.execute(
            text("INSERT INTO analysiscard(card_id, session_id, created_at, risk_flag, exportable) VALUES (gen_random_uuid(), :orphan, now(), false, false)"),
            {"orphan": ORPHAN_SESSION},
        )

    try:
        # 대조군: 0024 없이는 모델과 다르다.
        with engine.begin() as conn:
            assert ("emotionstep_session_id_fkey", "a") in _constraints(conn)
        upgraded = _alembic("upgrade", "head")
        assert upgraded.returncode == 0, upgraded.stderr
        checked = _alembic("check")
        assert checked.returncode == 0, checked.stderr

        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM emotionsession WHERE session_id = :s"), {"s": ORPHAN_SESSION}).scalar() == 0
            assert conn.execute(text("SELECT count(*) FROM emotionstep WHERE session_id = :s"), {"s": ORPHAN_SESSION}).scalar() == 0
            assert conn.execute(text("SELECT count(*) FROM emotionstep WHERE session_id = :s"), {"s": LIVE_SESSION}).scalar() == 1
            assert _constraints(conn) >= {
                ("emotionsession_user_id_fkey", "a"),
                ("emotionstep_session_id_fkey", "c"),
                ("uq_emotionstep_session_order", " "),
            }
            indexes = _indexes(conn)
            assert {"ix_emotionstep_session_order", "ix_emotionstep_session_id"} <= indexes
            assert not indexes & {"idx_emotionstep_session_order", "idx_emotionsession_started_at", "ix_refreshtoken_jti"}

        # 이미 맞는 DB에서 다시 돌려도 바뀌지 않는다.
        with engine.begin() as conn:
            before = (_constraints(conn), _indexes(conn))
        downgraded = _alembic("downgrade", "0023_drop_usertask")
        assert downgraded.returncode == 0, downgraded.stderr
        reupgraded = _alembic("upgrade", "head")
        assert reupgraded.returncode == 0, reupgraded.stderr
        with engine.begin() as conn:
            assert (_constraints(conn), _indexes(conn)) == before
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM analysiscard WHERE session_id IN (:a, :b)"), {"a": LIVE_SESSION, "b": ORPHAN_SESSION})
            conn.execute(text("DELETE FROM emotionstep WHERE session_id IN (:a, :b)"), {"a": LIVE_SESSION, "b": ORPHAN_SESSION})
            conn.execute(text("DELETE FROM emotionsession WHERE session_id IN (:a, :b)"), {"a": LIVE_SESSION, "b": ORPHAN_SESSION})
            conn.execute(text('DELETE FROM "user" WHERE user_id = :u'), {"u": USER_ID})
