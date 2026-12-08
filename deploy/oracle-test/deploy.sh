#!/usr/bin/env bash
# Oracle 테스트 서버(api-test.deepme.site) 배포. VM의 /usr/local/sbin/deepme-test-deploy로 설치해 root로 실행한다.
# GitHub Actions의 배포 키는 이 스크립트만 실행하도록 강제 명령으로 묶여 있다(설치는 deploy/oracle-test/README.md).
# 이 파일을 바꾸면 VM에 다시 설치해야 반영된다.
set -euo pipefail

APP_DIR=/opt/deepme/app
VENV=/opt/deepme/venv
ENV_FILE=/etc/deepme/test.env
BRANCH=develop
SERVICE=deepme-test
APP_USER=deepme

# 배포가 겹치면 마이그레이션·재시작이 엉킨다.
exec 9>/run/deepme-test-deploy.lock
flock -n 9 || { echo "다른 배포가 진행 중입니다"; exit 1; }

as_app() { sudo -u "$APP_USER" -H "$@"; }

as_app git -C "$APP_DIR" fetch --quiet origin "$BRANCH"
as_app git -C "$APP_DIR" reset --quiet --hard "origin/$BRANCH"
echo "배포 커밋: $(as_app git -C "$APP_DIR" log -1 --format='%h %s')"
# 워크플로가 알림에 실제로 배포한 커밋을 싣는다(push 이후 develop이 앞서 나갈 수 있음).
echo "DEPLOYED_SHA=$(as_app git -C "$APP_DIR" rev-parse HEAD)"

as_app "$VENV/bin/pip" install --quiet --disable-pip-version-check -r "$APP_DIR/requirements.txt"

# Render의 preDeployCommand와 같은 자리. 실패하면 이전 프로세스가 그대로 떠 있다.
# 서비스와 같은 방식(EnvironmentFile)으로 환경변수를 읽고, 출력은 VM 저널에만 남긴다.
# 마이그레이션 오류에는 행 값·접속 문자열이 섞일 수 있는데 Actions 로그는 공개된다.
if ! systemd-run --quiet --wait --collect --unit=deepme-test-migrate \
    --uid="$APP_USER" --gid="$APP_USER" \
    --property=EnvironmentFile="$ENV_FILE" --working-directory="$APP_DIR" \
    "$VENV/bin/alembic" upgrade head; then
  echo "배포 실패: 마이그레이션 실패. VM에서 'journalctl -u deepme-test-migrate'로 확인하세요."
  exit 1
fi
echo "마이그레이션 완료"

systemctl restart "$SERVICE"

for _ in $(seq 1 30); do
  if curl -fs -m 5 http://127.0.0.1:8000/health/db >/dev/null 2>&1; then
    echo "배포 완료: /health/db 정상"
    exit 0
  fi
  sleep 2
done

# Actions 로그는 공개된다. 서버 로그(사용자 데이터가 섞일 수 있음)는 여기 찍지 않고 VM에서 본다.
echo "배포 실패: 재시작 뒤 /health/db가 응답하지 않았습니다. VM에서 'journalctl -u $SERVICE'로 확인하세요."
exit 1
