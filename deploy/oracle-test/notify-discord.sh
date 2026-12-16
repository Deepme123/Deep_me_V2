#!/usr/bin/env bash
# Oracle 배포 결과를 Discord에 알린다(테스트·운영 워크플로 공용). 알림 실패는 배포 결과를 바꾸지 않는다(워크플로가 continue-on-error).
# 형식은 운영 서버의 Render 배포 알림(app/backend/services/deploy_discord.py)과 같고, 설명 문장(description)은 성공·실패 모두 뺐다(실패 이유는 '오류' 칸).
# env: RESULT CI_RESULT DEPLOYED_SHA RUN_URL GH_TOKEN REPO ENV_LABEL DEPLOY_URL SERVICE DISCORD_WEBHOOK_URL
set -euo pipefail

short="${DEPLOYED_SHA:0:7}"
reason="결과: ${RESULT}. Actions 로그 ${RUN_URL} · VM \`journalctl -u ${SERVICE}-migrate\`(마이그레이션) / \`-u ${SERVICE}\`(앱)"
if [ "$CI_RESULT" != success ]; then
  RESULT=failure
  reason="CI(lint·테스트·마이그레이션 검사) 결과: ${CI_RESULT}. Actions 로그 ${RUN_URL}"
fi
message="확인 못 함"
author="확인 못 함"
# Render 알림처럼 커밋 메시지는 첫 줄, 작성자는 GitHub 계정 이름(없으면 git 이름). API가 실패하면 "확인 못 함"으로 둔다.
if [ -n "$DEPLOYED_SHA" ] && commit_json=$(gh api "repos/$REPO/commits/$DEPLOYED_SHA" 2>/dev/null); then
  message=$(jq -r '.commit.message | split("\n")[0]' <<<"$commit_json")
  author=$(jq -r '.author.login // .commit.author.name' <<<"$commit_json")
fi
now=$(date -u +"%Y-%m-%d %H:%M UTC")
jq -n --arg result "$RESULT" --arg env "$ENV_LABEL" --arg short "${short:-unknown}" \
  --arg message "$message" --arg author "$author" --arg now "$now" --arg reason "$reason" --arg url "$DEPLOY_URL" '
  ([{name: "커밋", value: "`\($short)` — \($message[0:100])", inline: false},
    {name: "작성자", value: $author, inline: true},
    {name: "시각", value: $now, inline: true}]) as $base
  | if $result == "success" then
      {embeds: [{
        title: "✅ [\($env)] 배포 성공",
        color: 5763719,
        fields: ($base + [{name: "🔗 배포 URL", value: $url, inline: false}]),
        footer: {text: "Deep Me Deploy Bot"}}]}
    else
      {embeds: [{
        title: "❌ [\($env)] 배포 실패",
        color: 15548997,
        fields: ($base + [{name: "오류", value: $reason, inline: false}]),
        footer: {text: "Deep Me Deploy Bot"}}]}
    end' \
  | curl -fsS -H "Content-Type: application/json" -d @- "$DISCORD_WEBHOOK_URL" >/dev/null
