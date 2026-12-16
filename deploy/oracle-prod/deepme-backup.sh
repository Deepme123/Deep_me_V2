#!/usr/bin/env bash
# 운영 DB 일일 백업. pg_dump를 age로 암호화해 /var/backups/deepme에 두고 14일 지난 것은 지운 뒤,
# 같은 파일을 Object Storage 버킷에 올린다(인스턴스 주체. VM은 새로 올리기·목록만 가능하고 지우기·덮어쓰기·읽기는 못 한다).
# 백업에는 사용자 대화 원문이 들어 있어 평문으로 디스크에 쓰지 않는다. 복호화 키는 VM 밖(관리자 PC)에만 있다.
set -euo pipefail

DB=deepme
DIR=/var/backups/deepme
RECIPIENT=/etc/deepme/backup-recipient.txt
KEEP_DAYS=14
OCI=/opt/oci-cli/bin/oci
BUCKET=deepme-prod-backup

install -d -m 700 -o root -g root "$DIR"
out="$DIR/${DB}-$(date -u +%Y%m%dT%H%MZ).dump.age"
tmp="$out.partial"
trap 'rm -f "$tmp"' EXIT
# 덤프가 실패하면(pipefail) 불완전한 파일을 남기지 않는다.
sudo -u postgres pg_dump -Fc "$DB" | age -R "$RECIPIENT" > "$tmp"
mv "$tmp" "$out"
chmod 600 "$out"
find "$DIR" -name "${DB}-*.dump.age" -mtime +"$KEEP_DAYS" -delete
echo "백업 완료: $(basename "$out") $(stat -c %s "$out")바이트, 보관 $(find "$DIR" -name "${DB}-*.dump.age" | wc -l)개"

# VM 안 사본은 이미 남겼으므로, 업로드가 실패하면 서비스만 실패로 끝낸다(journalctl -u deepme-backup로 보임).
# 한 번에 올린다(--no-multipart). 나눠 올리다 실패하면 남은 조각을 지울 권한이 VM에 없다.
ns=$("$OCI" --auth instance_principal os ns get --query data --raw-output)
"$OCI" --auth instance_principal os object put --namespace "$ns" --bucket-name "$BUCKET" \
  --file "$out" --name "$(basename "$out")" --no-overwrite --no-multipart >/dev/null
echo "버킷 업로드 완료: $BUCKET/$(basename "$out")"
