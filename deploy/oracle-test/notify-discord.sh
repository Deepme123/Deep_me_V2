#!/usr/bin/env bash
# Oracle 배포 결과를 Discord에 알린다(테스트·운영 워크플로 공용). 알림 실패는 배포 결과를 바꾸지 않는다(워크플로가 continue-on-error).
# 형식은 운영 서버의 Render 배포 알림(app/backend/services/deploy_discord.py)과 같고, 설명 문장(description)은 성공·실패 모두 뺐다(실패 이유는 '오류' 칸).
# env: RESULT CI_RESULT DEPLOYED_SHA RUN_URL GH_TOKEN REPO ENV_LABEL DEPLOY_URL SERVICE DISCORD_WEBHOOK_URL CHANGES(true면 변경 내역, 운영만)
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

# 운영은 main의 머지 커밋을 배포해 커밋 칸만으로는 무엇이 나갔는지 알 수 없다. 같은 워크플로가 마지막으로 성공한 배포의 커밋부터
# 이번 커밋까지의 커밋 제목을 싣는다(#165). 성공한 배포가 없으면 배포 커밋의 첫 부모 이후(머지가 들여온 커밋). 목록 규칙은 changes.jq.
changes=""
if [ "${CHANGES:-false}" = true ] && [ -n "$DEPLOYED_SHA" ]; then
  base=""
  if workflow_id=$(gh api "repos/$REPO/actions/runs/$GITHUB_RUN_ID" --jq .workflow_id 2>/dev/null); then
    base=$(gh api "repos/$REPO/actions/workflows/$workflow_id/runs?status=success&per_page=20" \
      --jq "[.workflow_runs[] | select(.id != $GITHUB_RUN_ID)][0].head_sha // empty" 2>/dev/null || true)
  fi
  if [ -z "$base" ] && [ -n "${commit_json:-}" ]; then
    base=$(jq -r '.parents[0].sha // empty' <<<"$commit_json")
  fi
  if [ -n "$base" ] && compare_json=$(gh api "repos/$REPO/compare/${base}...${DEPLOYED_SHA}" 2>/dev/null); then
    changes=$(jq -r -f "$(dirname "$0")/changes.jq" <<<"$compare_json")
  else
    changes="변경 내역을 가져오지 못함"
  fi
fi
now=$(date -u +"%Y-%m-%d %H:%M UTC")
jq -n --arg result "$RESULT" --arg env "$ENV_LABEL" --arg short "${short:-unknown}" \
  --arg message "$message" --arg author "$author" --arg now "$now" --arg reason "$reason" --arg url "$DEPLOY_URL" \
  --arg changes "$changes" '
  ([{name: "커밋", value: "`\($short)` — \($message[0:100])", inline: false},
    {name: "작성자", value: $author, inline: true},
    {name: "시각", value: $now, inline: true}]
   + (if $changes == "" then [] else [{name: "변경 내역", value: $changes, inline: false}] end)) as $base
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
