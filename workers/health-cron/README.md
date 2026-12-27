# 운영 서버 외부 감시 (`deepme-health-cron`)

Cloudflare Worker가 1분마다 `wrangler.json`의 `TARGETS`(지금은 운영 서버 `https://api.deepme.site/health/db`, 라벨 `운영`)를 확인하고,
**상태가 바뀔 때만** Discord 오류 채널에 알린다(#118).

- 연속 3번(약 3분) 실패하면 "서버 응답 없음", 그 뒤 처음 성공하면 "서버 복구"를 한 번씩 보낸다. 10초 안에 2xx가 아니면 실패다.
- 상태는 D1 `deepme-health-state`(바인딩 `DB`, 테이블 `state`, `schema.sql`)에 대상별로 둔다. KV는 다른 위치에 쓰기가 최대 60초 넘게 늦게 보여 1분 간격에서 알림이 두 번 갈 수 있어 쓰지 않는다. D1은 주 DB에서 읽어 방금 쓴 값이 보인다. 다운 중에는 쓰지 않는다(무료 한도 하루 10만 행 쓰기).
- 알림 전송에 실패하면 상태를 바꾸지 않아 다음 실행에서 다시 보낸다.
- VM 안의 타이머·알림(백업 실패 알림 등)은 VM이 멈추면(유휴 회수 포함) 같이 멈추므로 이 감시는 VM 밖에 둔다. GitHub schedule은 수 시간씩 밀려 쓰지 않는다.

## 배포

계정이 둘 이상이면 개인 계정을 지정한다(앱 레포 `workers/ga4-cron`과 같은 계정).

```bash
cd workers/health-cron
export CLOUDFLARE_ACCOUNT_ID=<개인 계정 ID>
wrangler d1 execute deepme-health-state --remote --file schema.sql   # 처음 한 번(테이블 생성)
wrangler secret put ALERT_DISCORD_WEBHOOK_URL   # 운영 서버의 DISCORD_ERROR_WEBHOOK_URL과 같은 값
wrangler deploy
node --test test/index.test.mjs                # CI의 health-cron job과 같은 검사
```

대상을 바꾸려면 `TARGETS`(JSON 배열, `label`·`url`)를 고친다. 테스트(`wrangler.json의 크론과 대상이 코드와 맞는다`)가 형식을 확인한다.
로그는 Cloudflare 대시보드 → Workers → `deepme-health-cron` → Logs(`observability`).
