#!/usr/bin/env bash
# Oracle VM 배포(테스트 api-test.deepme.site, 운영 api.deepme.site 공용). VM의 /usr/local/sbin/deepme-<환경>-deploy로 설치해 root로 실행한다.
# VM별 값(브랜치·서비스·env 파일)은 /etc/deepme/deploy.conf가 있으면 그 값을 쓰고, 없으면 테스트 서버 기본값을 쓴다.
# GitHub Actions의 배포 키는 이 스크립트만 실행하도록 강제 명령으로 묶여 있다(설치는 deploy/oracle-test/README.md).
# 이 파일을 바꾸면 VM에 다시 설치해야 반영된다.
# 인자: 배포할 커밋(40자리 16진수). 워크플로가 CI를 통과한 커밋을 넘기고, 그 커밋만 배포한다.
set -euo pipefail

SHA="${1:-}"
if ! [[ "$SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "배포할 커밋 해시(40자리)가 필요합니다"
  exit 2
fi

APP_DIR=/opt/deepme/app
VENV=/opt/deepme/venv
ENV_FILE=/etc/deepme/test.env
BRANCH=develop
SERVICE=deepme-test
APP_USER=deepme
# 마이그레이션은 이 env 파일의 DATABASE_URL로 한다. 운영은 테이블 소유자 계정(앱 계정은 데이터 읽기·쓰기만)을 따로 둔다.
MIGRATE_ENV_FILE=""
CONF=/etc/deepme/deploy.conf
if [ -f "$CONF" ]; then
  # root 소유·다른 사용자가 쓸 수 없는 파일만 읽는다(root로 실행되는 스크립트에 값을 주입하지 못하게).
  if [ "$(stat -c '%U' "$CONF")" != root ] || [ -n "$(find "$CONF" -perm /022)" ]; then
    echo "배포 실패: $CONF는 root 소유이고 다른 사용자가 쓸 수 없어야 합니다"
    exit 1
  fi
  # shellcheck source=/dev/null
  . "$CONF"
fi
MIGRATE_ENV_FILE="${MIGRATE_ENV_FILE:-$ENV_FILE}"

# 배포가 겹치면 마이그레이션·재시작이 엉킨다.
exec 9>"/run/${SERVICE}-deploy.lock"
flock -n 9 || { echo "다른 배포가 진행 중입니다"; exit 1; }

as_app() { sudo -u "$APP_USER" -H "$@"; }

as_app git -C "$APP_DIR" fetch --quiet origin "$BRANCH"
# develop에 들어간 커밋만 배포한다(다른 브랜치의 커밋을 넘겨받아도 배포하지 않음).
if ! as_app git -C "$APP_DIR" merge-base --is-ancestor "$SHA" "origin/$BRANCH"; then
  echo "배포 실패: ${SHA:0:7}은 $BRANCH에 없는 커밋입니다"
  exit 1
fi
# 지금 배포된 것보다 예전 커밋으로는 가지 않는다(옛 실행을 다시 돌려 되돌아가는 것 방지). 같은 커밋 재배포는 된다.
# 되돌려야 할 때는 VM에서 직접 한다(README "실패했을 때").
CUR=$(as_app git -C "$APP_DIR" rev-parse HEAD)
if [ "$SHA" != "$CUR" ] && as_app git -C "$APP_DIR" merge-base --is-ancestor "$SHA" "$CUR"; then
  echo "배포 실패: ${SHA:0:7}은 지금 배포된 ${CUR:0:7}보다 예전 커밋입니다"
  exit 1
fi
as_app git -C "$APP_DIR" reset --quiet --hard "$SHA"
echo "배포 커밋: $(as_app git -C "$APP_DIR" log -1 --format='%h %s')"
echo "DEPLOYED_SHA=$(as_app git -C "$APP_DIR" rev-parse HEAD)"

as_app "$VENV/bin/pip" install --quiet --disable-pip-version-check -r "$APP_DIR/requirements.txt"

# Render의 preDeployCommand와 같은 자리. 실패하면 이전 프로세스가 그대로 떠 있다.
# 서비스와 같은 방식(EnvironmentFile)으로 환경변수를 읽고, 출력은 VM 저널에만 남긴다.
# 마이그레이션 오류에는 행 값·접속 문자열이 섞일 수 있는데 Actions 로그는 공개된다.
if ! systemd-run --quiet --wait --collect --unit="${SERVICE}-migrate" \
    --uid="$APP_USER" --gid="$APP_USER" \
    --property=EnvironmentFile="$MIGRATE_ENV_FILE" --working-directory="$APP_DIR" \
    "$VENV/bin/alembic" upgrade head; then
  echo "배포 실패: 마이그레이션 실패. VM에서 'journalctl -u ${SERVICE}-migrate'로 확인하세요."
  exit 1
fi
echo "마이그레이션 완료"

systemctl restart "$SERVICE"

for _ in $(seq 1 30); do
  if curl -fs -m 5 http://127.0.0.1:8000/health/db >/dev/null 2>&1; then
    echo "배포 완료: /health/db 정상"
    # 스키마 차이 검사(#197). 운영 VM에만 설치돼 있고, 기다리지 않으며 배포 결과를 바꾸지 않는다(다르면 Discord 알림).
    if systemctl cat deepme-schema-check.service >/dev/null 2>&1; then
      if systemctl start --no-block deepme-schema-check.service; then
        echo "스키마 검사 시작(결과는 차이가 있을 때만 오류 채널 알림)"
      else
        echo "스키마 검사를 시작하지 못함(배포는 성공). VM에서 'systemctl status deepme-schema-check'로 확인하세요."
      fi
    fi
    exit 0
  fi
  sleep 2
done

# Actions 로그는 공개된다. 서버 로그(사용자 데이터가 섞일 수 있음)는 여기 찍지 않고 VM에서 본다.
echo "배포 실패: 재시작 뒤 /health/db가 응답하지 않았습니다. VM에서 'journalctl -u $SERVICE'로 확인하세요."
exit 1
