// Oracle 운영 서버가 살아 있는지 밖에서 1분마다 확인하고, 상태가 바뀔 때만 Discord 오류 채널에 알린다(#118).
// VM 안의 타이머·알림은 VM이 멈추거나(유휴 회수 포함) 네트워크가 끊기면 같이 멈추므로 감시는 VM 밖에서 한다.
// GitHub schedule은 수 시간씩 밀려(앱 레포 workers/ga4-cron 참고) 쓰지 않는다.
//
// 상태는 D1(DB, 테이블 state)에 대상별로 {down, fails}를 둔다. 연속 FAIL_THRESHOLD번 실패해야 "다운"으로 알리고,
// 다운 뒤 한 번 성공하면 "복구"를 알린다. KV를 쓰지 않는 이유: 크론은 실행마다 다른 위치에서 돌 수 있고 KV 쓰기는 다른 위치에
// 최대 60초 넘게 늦게 보여, 1분 간격이면 이전 상태를 읽어 다운·복구 알림이 두 번 갈 수 있다. D1은 Sessions API를 쓰지 않으면
// 모든 쿼리가 주 DB로 가서 방금 쓴 값을 읽는다. 쓰기는 상태가 바뀔 때와 실패 횟수가 늘 때만 한다(무료 한도 하루 10만 행).

export const FAIL_THRESHOLD = 3;
const CHECK_TIMEOUT_MS = 10_000;
const NOTIFY_TIMEOUT_MS = 15_000;

// prev: 직전 상태(없으면 처음). ok: 이번 확인 성공 여부.
// 반환: next(저장할 상태), changed(저장 필요), alert('down' | 'up' | null).
export function decide(prev, ok) {
  const state = prev ?? { down: false, fails: 0 };
  if (ok) {
    const next = { down: false, fails: 0 };
    return { next, changed: state.down || state.fails > 0, alert: state.down ? 'up' : null };
  }
  // 이미 다운이면 쓰지 않는다. 장애가 길어져도 쓰기가 분마다 쌓이지 않게.
  if (state.down) return { next: state, changed: false, alert: null };
  const fails = state.fails + 1;
  const goesDown = fails >= FAIL_THRESHOLD;
  return { next: { down: goesDown, fails }, changed: true, alert: goesDown ? 'down' : null };
}

export async function check(url, fetchFn = fetch) {
  try {
    const res = await fetchFn(url, { signal: AbortSignal.timeout(CHECK_TIMEOUT_MS) });
    return { ok: res.ok, detail: `HTTP ${res.status}` };
  } catch (e) {
    return { ok: false, detail: e.name === 'TimeoutError' ? `${CHECK_TIMEOUT_MS / 1000}초 응답 없음` : e.message };
  }
}

export function alertMessage(kind, target, detail, fails) {
  if (kind === 'down') {
    return `🔴 [${target.label}] 서버 응답 없음 — ${target.url} (${detail}, ${fails}회 연속 실패)`;
  }
  return `🟢 [${target.label}] 서버 복구 — ${target.url}`;
}

async function notify(env, fetchFn, text) {
  if (!env.ALERT_DISCORD_WEBHOOK_URL) {
    console.error('ALERT_DISCORD_WEBHOOK_URL이 없어 알리지 못했습니다');
    return false;
  }
  try {
    const res = await fetchFn(env.ALERT_DISCORD_WEBHOOK_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: text }),
      signal: AbortSignal.timeout(NOTIFY_TIMEOUT_MS),
    });
    if (!res.ok) console.error(`알림 전송 실패: HTTP ${res.status}`);
    return res.ok;
  } catch (e) {
    console.error(`알림 전송 실패: ${e.message}`);
    return false;
  }
}

export function d1Store(db) {
  return {
    async get(url) {
      const row = await db.prepare('SELECT down, fails FROM state WHERE url = ?').bind(url).first();
      return row ? { down: row.down === 1, fails: row.fails } : null;
    },
    async put(url, { down, fails }) {
      await db
        .prepare('INSERT INTO state (url, down, fails) VALUES (?, ?, ?) ON CONFLICT(url) DO UPDATE SET down = excluded.down, fails = excluded.fails')
        .bind(url, down ? 1 : 0, fails)
        .run();
    },
  };
}

export async function runChecks(env, fetchFn = fetch, store = d1Store(env.DB)) {
  const targets = JSON.parse(env.TARGETS);
  for (const target of targets) {
    const prev = await store.get(target.url);
    const result = await check(target.url, fetchFn);
    const { next, changed, alert } = decide(prev, result.ok);
    if (alert) {
      const sent = await notify(env, fetchFn, alertMessage(alert, target, result.detail, next.fails));
      // 알림을 못 보냈으면 상태를 바꾸지 않아 다음 실행에서 다시 알린다.
      if (!sent) continue;
    }
    if (changed) await store.put(target.url, next);
    if (!result.ok) console.log(`실패 ${target.url}: ${result.detail} (${next.fails}회 연속)`);
  }
}

export default {
  async scheduled(_controller, env) {
    await runChecks(env);
  },
};
