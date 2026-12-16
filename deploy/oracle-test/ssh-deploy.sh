#!/usr/bin/env bash
# CI를 통과한 커밋을 Oracle VM에 배포한다(테스트·운영 워크플로 공용).
# 서버의 강제 명령은 deploy.sh만 실행하고, 보낸 명령 문자열을 인자 하나로 넘긴다.
# 실패해도 배포한 커밋을 알림에 싣도록 종료 코드는 ssh 것을 따로 잡아 마지막에 돌려준다.
# env: SSH_KEY SECRET_NAME HOST KNOWN_HOSTS TARGET_SHA GITHUB_OUTPUT
set -euo pipefail

if [ -z "$SSH_KEY" ]; then echo "$SECRET_NAME secret이 없습니다"; exit 1; fi
install -m 700 -d ~/.ssh
printf '%s\n' "$SSH_KEY" > ~/.ssh/deploy_key
chmod 600 ~/.ssh/deploy_key
set +e
ssh -T -i ~/.ssh/deploy_key \
  -o BatchMode=yes \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$KNOWN_HOSTS" \
  "deploy@$HOST" "$TARGET_SHA" | tee deploy.log
status=${PIPESTATUS[0]}
set -e
sha=$(sed -n 's/^DEPLOYED_SHA=\([0-9a-f]\{40\}\)$/\1/p' deploy.log | tail -1)
echo "sha=$sha" >> "$GITHUB_OUTPUT"
exit "$status"
