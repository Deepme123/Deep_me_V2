#!/usr/bin/env bash
# Caddy 새 버전이 있으면 앱에 붙은 연결이 없을 때만 업데이트한다(#200). 테스트·운영 VM이 같이 쓴다.
# 패키지를 올리면 Caddy가 재시작돼 진행 중인 감정대화(WebSocket)가 끊기는데, Ubuntu 자동 업데이트는 이를 확인하지 않는다.
# 끝까지 연결이 있거나 업데이트 뒤 응답이 없으면 실패로 끝난다(운영은 OnFailure로 Discord 오류 채널에 알림).
set -euo pipefail

CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
IDLE_CHECKS=6
IDLE_WAIT_SEC=610  # 외부 감시가 1분마다 부르므로 60의 배수면 매번 그 연결과 겹칠 수 있다.

export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_SUSPEND=1  # 이 작업이 앱 등 다른 서비스를 재시작하지 않게 한다.

# Caddy 저장소만 갱신한다. Error-Mode=any가 없으면 갱신에 실패해도 예전 목록으로 "최신"이라 판단한다.
apt-get -o APT::Update::Error-Mode=any -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/caddy-stable.list \
  -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0 update -qq

# 설치가 중간에 멈춘 패키지도 버전은 새 것으로 나온다.
status=$(dpkg-query -W -f='${db:Status-Status}' caddy)
if [ "$status" != "installed" ]; then
  echo "Caddy 패키지 상태 이상(${status}): dpkg --configure -a 필요" >&2
  exit 1
fi
installed=$(dpkg-query -W -f='${Version}' caddy)
candidate=$(apt-cache policy caddy | awk '/Candidate:/ {print $2}')
if [ -z "$candidate" ] || [ "$candidate" = "(none)" ]; then
  echo "Caddy 후보 버전을 찾지 못함(apt 저장소 확인 필요)" >&2
  exit 1
fi
if [ "$installed" = "$candidate" ]; then
  echo "Caddy ${installed}: 최신"
  exit 0
fi

# 잠금은 기다리지 않는다. 기다리는 사이 시작한 대화가 끊길 수 있다(실패하면 다음 날 다시 시도).
upgrade() {
  apt-get -o Dpkg::Options::=--force-confold install -y -qq --only-upgrade "$@" caddy
}

upgrade --download-only  # 연결 확인과 재시작 사이를 줄이려고 미리 받는다.
for ((i = 1; ; i++)); do
  connections=$(ss -Htn state established '( sport = :8000 )' | wc -l)
  if [ "$connections" -eq 0 ]; then
    break
  fi
  if [ "$i" -ge "$IDLE_CHECKS" ]; then
    echo "앱 연결이 계속 있어 Caddy ${installed} → ${candidate} 업데이트를 미룸(다음 실행에 다시 시도)" >&2
    exit 1
  fi
  sleep "$IDLE_WAIT_SEC"
done

echo "Caddy ${installed} → ${candidate} 업데이트"
upgrade

host=$(awk '/^[a-z0-9.-]+ \{/ {print $1; exit}' "$CADDYFILE")
for _ in {1..10}; do
  if curl -fsS --max-time 5 --resolve "${host}:443:127.0.0.1" "https://${host}/health" >/dev/null; then
    echo "업데이트 뒤 ${host} 응답 정상"
    exit 0
  fi
  sleep 3
done
echo "업데이트 뒤 ${host}가 응답하지 않음" >&2
exit 1
