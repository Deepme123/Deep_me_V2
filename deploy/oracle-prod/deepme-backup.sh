#!/usr/bin/env bash
# 운영 DB 일일 백업. pg_dump를 age로 암호화해 /var/backups/deepme에 두고 14일 지난 것은 지운 뒤,
# 같은 파일을 Object Storage 버킷에 올린다(인스턴스 주체. VM은 새로 올리기·목록만 가능하고 지우기·덮어쓰기·읽기는 못 한다).
# 백업에는 사용자 대화 원문이 들어 있어 평문으로 디스크에 쓰지 않는다. 복호화 키는 VM 밖에만 있다(관리자 보관, README).
#
# 전환 전에는 지금 운영인 Render DB도 같은 방식으로 받는다(render- 접두사, 버킷 render/ 아래). Render 쪽 자동 백업이 확인되지 않아서다.
# 접속 정보는 /etc/deepme/render-db.env(PGHOST·PGPORT·PGUSER·PGDATABASE·PGSSLMODE)와 render-db.pgpass(root 600)에 두고,
# 비밀번호가 명령줄(ps)에 보이지 않게 libpq 환경변수·pgpass로 넘긴다. 파일이 없으면 이 단계는 건너뛴다(전환 뒤 지운다).
set -euo pipefail

DB=deepme
DIR=/var/backups/deepme
RECIPIENT=/etc/deepme/backup-recipient.txt
KEEP_DAYS=14
OCI=/opt/oci-cli/bin/oci
BUCKET=deepme-prod-backup
RENDER_ENV=/etc/deepme/render-db.env
RENDER_PGPASS=/etc/deepme/render-db.pgpass

install -d -m 700 -o root -g root "$DIR"
stamp=$(date -u +%Y%m%dT%H%MZ)
ns=""
tmp=""
trap 'rm -f "$tmp"' EXIT

# 인자: 파일 이름 접두사, 버킷 안 경로 접두사, 덤프 명령(표준 출력으로 custom 형식 덤프)
backup_one() {
  local prefix="$1" key_prefix="$2"
  shift 2
  local out="$DIR/${prefix}-${stamp}.dump.age"
  tmp="$out.partial"
  # 덤프가 실패하면(pipefail) 불완전한 파일을 남기지 않는다.
  "$@" | age -R "$RECIPIENT" > "$tmp"
  mv "$tmp" "$out"
  chmod 600 "$out"
  find "$DIR" -name "${prefix}-*.dump.age" -mtime +"$KEEP_DAYS" -delete
  echo "백업 완료: $(basename "$out") $(stat -c %s "$out")바이트, 보관 $(find "$DIR" -name "${prefix}-*.dump.age" | wc -l)개"

  # VM 안 사본은 이미 남겼으므로, 업로드가 실패하면 서비스만 실패로 끝낸다(journalctl -u deepme-backup로 보임).
  # 한 번에 올린다(--no-multipart). 나눠 올리다 실패하면 남은 조각을 지울 권한이 VM에 없다.
  if [ -z "$ns" ]; then
    ns=$("$OCI" --auth instance_principal os ns get --query data --raw-output)
  fi
  "$OCI" --auth instance_principal os object put --namespace "$ns" --bucket-name "$BUCKET" \
    --file "$out" --name "${key_prefix}$(basename "$out")" --no-overwrite --no-multipart >/dev/null
  echo "버킷 업로드 완료: $BUCKET/${key_prefix}$(basename "$out")"
}

render_dump() {
  (
    set -a
    # shellcheck source=/dev/null
    . "$RENDER_ENV"
    set +a
    PGPASSFILE="$RENDER_PGPASS" PGCONNECT_TIMEOUT=20 pg_dump -Fc
  )
}

# 단계마다 이 스크립트를 따로 실행한다. 한 단계가 실패해도 다른 단계는 돌고, 하나라도 실패하면 서비스가 실패로 끝나 알림이 간다.
# 함수를 `|| rc=1`로 감싸면 그 안에서 set -e가 꺼져 덤프가 실패해도 불완전한 파일을 올리므로 프로세스를 나눈다.
case "${1:-all}" in
  local) backup_one "$DB" "" sudo -u postgres pg_dump -Fc "$DB" ;;
  render) backup_one "render-$DB" "render/" render_dump ;;
  all)
    rc=0
    "$0" local || rc=1
    if [ -f "$RENDER_ENV" ]; then
      "$0" render || rc=1
    fi
    exit "$rc"
    ;;
  *) echo "사용법: $0 [all|local|render]" >&2; exit 2 ;;
esac
