"""user.tokens_valid_after — 이 시각 전에 발급된 토큰을 무효로 하는 기준 시각(#223)

비어 있으면(기존 사용자 전부) 아무 토큰도 막지 않는다.

Revision ID: 0025_user_tokens_valid_after
Revises: 0024_align_prod_schema
Create Date: 2026-12-30
"""
import sqlalchemy as sa
from alembic import op

revision = "0025_user_tokens_valid_after"
down_revision = "0024_align_prod_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 앱이 요청을 받는 중에 돈다. user 테이블 잠금을 5초 안에 못 얻으면 앱 요청을 막고 기다리는 대신 실패한다.
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("user", sa.Column("tokens_valid_after", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("user", "tokens_valid_after")
