#!/usr/bin/env bash
# systemd 유닛이 실패하면 Discord 오류 채널에 알린다(OnFailure=deepme-alert@%n.service). 인자: 실패한 유닛 이름.
# 웹훅은 앱과 같은 DISCORD_ERROR_WEBHOOK_URL(/etc/deepme/prod.env)을 쓴다. 로그 내용은 싣지 않는다(백업·앱 로그에 사용자 데이터가 섞일 수 있음).
set -euo pipefail

unit="${1:?unit name}"
url=$(grep -E '^DISCORD_ERROR_WEBHOOK_URL=' /etc/deepme/prod.env | tail -1 | cut -d= -f2- || true)
if [ -z "$url" ]; then
  echo "DISCORD_ERROR_WEBHOOK_URL이 없어 ${unit} 실패를 알리지 못함" >&2
  exit 1
fi
now=$(date -u +"%Y-%m-%d %H:%M UTC")
jq -n --arg unit "$unit" --arg host "$(hostname)" --arg now "$now" '
  {embeds: [{
    title: "🔴 [Oracle 운영] \($unit) 실패",
    color: 15548997,
    fields: [
      {name: "서버", value: $host, inline: true},
      {name: "시각", value: $now, inline: true},
      {name: "확인", value: "VM에서 `journalctl -u \($unit) -n 50`", inline: false}],
    footer: {text: "Deep Me Ops"}}]}' \
  | curl -fsS --max-time 20 -H "Content-Type: application/json" -d @- "$url" >/dev/null
