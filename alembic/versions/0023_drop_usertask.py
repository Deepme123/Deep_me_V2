"""usertask 삭제 — 코드·마이그레이션 어디에도 없고 행이 한 번도 들어간 적 없는 테이블(#180)

운영 DB(Render)와 그 복사본(Oracle 운영)에만 있고 마이그레이션으로 만든 DB에는 없으므로 IF EXISTS로 지운다.

Revision ID: 0023_drop_usertask
Revises: 0022_emotionsession_flow_state
Create Date: 2026-12-19
"""
from alembic import op

revision = "0023_drop_usertask"
down_revision = "0022_emotionsession_flow_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS usertask")


def downgrade() -> None:
    # 마이그레이션이 만든 적 없는 테이블이라 되돌리지 않는다(되살리면 모델에 없는 테이블이 생긴다).
    pass
