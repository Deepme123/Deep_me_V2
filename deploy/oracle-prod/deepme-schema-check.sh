#!/usr/bin/env bash
# 운영 DB 스키마가 배포된 코드의 모델·마이그레이션과 같은지 `alembic check`로 본다(#197).
# 다르면(또는 DB가 head가 아니면) 실패로 끝나 OnFailure=deepme-alert가 Discord 오류 채널에 알린다. 결과는 VM 저널에만 남긴다.
# CI의 alembic check는 빈 DB에 처음부터 적용해 비교하므로 운영 DB의 차이(stamp로 시작한 DB, 수동 수정 등, #195)를 보지 못한다.
# 조회 계정(읽기 전용)으로만 접속하므로 DB를 바꾸지 않는다.
set -euo pipefail

APP_DIR=/opt/deepme/app
VENV=/opt/deepme/venv
APP_USER=deepme

# 비밀번호는 URL에 넣지 않고 libpq의 PGPASSWORD로 넘긴다(명령줄에 보이지 않고, 특수문자가 있어도 URL·오류 메시지에 섞이지 않음).
PGPASSWORD=$(cat /etc/deepme/db_readonly_password)
export PGPASSWORD
export DATABASE_URL="postgresql+psycopg2://deepme_readonly@127.0.0.1:5432/deepme"

cd "$APP_DIR"
exec runuser --preserve-environment -u "$APP_USER" -- "$VENV/bin/alembic" check
