#!/usr/bin/env bash
# 운영 DB 일일 백업. pg_dump를 age로 암호화해 /var/backups/deepme에 두고 14일 지난 것은 지운 뒤,
# 같은 파일을 Object Storage 버킷에 올린다(인스턴스 주체. VM은 새로 올리기·목록만 가능하고 지우기·덮어쓰기·읽기는 못 한다).
# 백업에는 사용자 대화 원문이 들어 있어 평문으로 디스크에 쓰지 않는다. 복호화 키는 VM 밖에만 있다(관리자 보관, README).
set -euo pipefail

DB=deepme
DIR=/var/backups/deepme
RECIPIENT=/etc/deepme/backup-recipient.txt
KEEP_DAYS=14
OCI=/opt/oci-cli/bin/oci
BUCKET=deepme-prod-backup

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
  # 접두사와 관계없이 지운다(전환 전 Render DB 백업 render-*.dump.age도 14일 뒤 정리되게).
  find "$DIR" -maxdepth 1 -name "*.dump.age" -mtime +"$KEEP_DAYS" -delete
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

case "${1:-all}" in
  all|local) backup_one "$DB" "" sudo -u postgres pg_dump -Fc "$DB" ;;
  *) echo "사용법: $0 [all|local]" >&2; exit 2 ;;
esac
