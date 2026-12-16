#!/usr/bin/env bash
# 운영 DB 일일 백업. pg_dump를 age로 암호화해 /var/backups/deepme에 두고 14일 지난 것은 지운다.
# 백업에는 사용자 대화 원문이 들어 있어 평문으로 디스크에 쓰지 않는다. 복호화 키는 VM 밖(관리자 PC)에만 있다.
# VM 밖 보관(Object Storage)은 IAM 권한(동적 그룹·정책)이 생긴 뒤 붙인다(#118).
set -euo pipefail

DB=deepme
DIR=/var/backups/deepme
RECIPIENT=/etc/deepme/backup-recipient.txt
KEEP_DAYS=14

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
