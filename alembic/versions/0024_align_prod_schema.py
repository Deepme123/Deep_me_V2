"""운영 DB 스키마를 마이그레이션·모델에 맞춤(#195)

운영 DB는 0001을 실행하지 않고 stamp로 시작해 초기 테이블이 0001과 다르다. 마이그레이션으로 만든 DB(CI·테스트 서버)는
이미 맞으므로, 각 단계는 차이가 있을 때만 바꾸고 아니면 건너뛴다.

1. 계정이 없는 사용자의 세션(2025-08 초기 데이터)과 그 대화 기록 삭제 — 아래 외래 키를 걸기 위해
2. emotionsession.user_id → user 외래 키
3. emotionstep.session_id 외래 키를 ON DELETE CASCADE로
4. emotionstep (session_id, step_order) 유니크 제약
5. 인덱스를 0001과 같게(이름이 다른 인덱스는 바꾸고, 모델에 없는 인덱스는 지움)

Revision ID: 0024_align_prod_schema
Revises: 0023_drop_usertask
Create Date: 2026-12-24
"""
from alembic import op

revision = "0024_align_prod_schema"
down_revision = "0023_drop_usertask"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 차이는 stamp로 시작한 운영 Postgres DB에만 있다. 마이그레이션으로 처음부터 만든 DB(SQLite 마이그레이션 테스트 포함)는
    # 이미 맞고, 아래 구문(DO 블록·regclass)은 Postgres 전용이다.
    if op.get_bind().dialect.name != "postgresql":
        return

    # 배포 스크립트는 앱이 요청을 받는 중에 마이그레이션을 돌리고, 업그레이드 전체가 트랜잭션 하나다. 아래 DDL은
    # emotionstep·emotionsession에 ACCESS EXCLUSIVE를 잡으므로, 열린 트랜잭션 뒤에서 기다리며 앱 요청을 줄줄이 막지 않게
    # 잠금을 5초 안에 못 얻으면 실패시킨다(전체가 롤백되고 기존 앱은 그대로 돈다).
    op.execute("SET LOCAL lock_timeout = '5s'")

    # 1. 고아 세션: 딸린 대화 기록(운영 FK에 CASCADE 없음)과 분석 카드를 먼저 지운다.
    #    만족도·욕구 선택은 SET NULL, 욕구 분석 결과는 CASCADE라 세션 삭제에 따라간다.
    orphan = (
        'SELECT s.session_id FROM emotionsession s '
        'WHERE NOT EXISTS (SELECT 1 FROM "user" u WHERE u.user_id = s.user_id)'
    )
    op.execute(f"DELETE FROM emotionstep WHERE session_id IN ({orphan})")
    op.execute(f"DELETE FROM analysiscard WHERE session_id IN ({orphan})")
    op.execute(f"DELETE FROM emotionsession WHERE session_id IN ({orphan})")

    # 2. emotionsession.user_id 외래 키(이름은 0001로 만든 DB의 기본 이름과 같게)
    op.execute(
        """
        DO $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'emotionsession'::regclass AND contype = 'f'
              AND confrelid = '"user"'::regclass
          ) THEN
            ALTER TABLE emotionsession
              ADD CONSTRAINT emotionsession_user_id_fkey FOREIGN KEY (user_id) REFERENCES "user"(user_id);
          END IF;
        END $$;
        """
    )

    # 3. emotionstep.session_id 외래 키에 CASCADE가 없으면 바꾼다(confdeltype 'c' = CASCADE).
    op.execute(
        """
        DO $$
        DECLARE fk record;
        BEGIN
          FOR fk IN
            SELECT conname FROM pg_constraint
            WHERE conrelid = 'emotionstep'::regclass AND contype = 'f'
              AND confrelid = 'emotionsession'::regclass AND confdeltype <> 'c'
          LOOP
            EXECUTE format('ALTER TABLE emotionstep DROP CONSTRAINT %I', fk.conname);
          END LOOP;
          IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'emotionstep'::regclass AND contype = 'f'
              AND confrelid = 'emotionsession'::regclass
          ) THEN
            ALTER TABLE emotionstep
              ADD CONSTRAINT emotionstep_session_id_fkey FOREIGN KEY (session_id)
              REFERENCES emotionsession(session_id) ON DELETE CASCADE;
          END IF;
        END $$;
        """
    )

    # 4. 유니크 제약(중복이 있으면 여기서 실패해 전체가 되돌려진다. 운영은 2026-12-24 중복 0건)
    op.execute(
        """
        DO $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'emotionstep'::regclass AND conname = 'uq_emotionstep_session_order'
          ) THEN
            ALTER TABLE emotionstep
              ADD CONSTRAINT uq_emotionstep_session_order UNIQUE (session_id, step_order);
          END IF;
        END $$;
        """
    )

    # 5. 인덱스
    op.execute("DROP INDEX IF EXISTS idx_emotionstep_session_order")
    op.execute("CREATE INDEX IF NOT EXISTS ix_emotionstep_session_order ON emotionstep (session_id, step_order)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_emotionstep_session_id ON emotionstep (session_id)")
    op.execute("DROP INDEX IF EXISTS idx_emotionsession_started_at")
    op.execute("DROP INDEX IF EXISTS ix_refreshtoken_jti")  # 기본 키 인덱스와 같은 열


def downgrade() -> None:
    # 운영 DB의 예전 차이(외래 키 없음, CASCADE 없음 등)로 되돌릴 이유가 없고, 지운 고아 데이터는 되살릴 수 없다.
    pass
