import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { decide, runChecks, FAIL_THRESHOLD } from '../src/index.mjs';

test('연속 실패가 기준에 닿을 때 한 번만 다운을 알린다', () => {
  let state;
  const alerts = [];
  for (let i = 0; i < FAIL_THRESHOLD + 2; i++) {
    const r = decide(state, false);
    state = r.next;
    alerts.push(r.alert);
  }
  assert.deepEqual(alerts, [null, null, 'down', null, null]);
  assert.equal(state.down, true);
  // 다운 중 실패는 저장하지 않는다(쓰기 한도).
  assert.equal(decide(state, false).changed, false);
});

test('기준 전에 회복하면 알리지 않고 실패 횟수만 지운다', () => {
  const r1 = decide(undefined, false);
  const r2 = decide(r1.next, true);
  assert.equal(r2.alert, null);
  assert.deepEqual(r2.next, { down: false, fails: 0 });
  assert.equal(r2.changed, true);
});

test('다운 뒤 성공하면 복구를 알리고, 정상 상태 성공은 쓰지 않는다', () => {
  assert.equal(decide({ down: true, fails: 5 }, true).alert, 'up');
  const steady = decide({ down: false, fails: 0 }, true);
  assert.equal(steady.alert, null);
  assert.equal(steady.changed, false);
});

const URL_ = 'https://api.example/health/db';

// d1Store와 같은 SQL을 받는 가짜 D1(prepare → bind → first/run). 실제 D1처럼 down을 0/1 정수로 저장한다.
function fakeDb(initial = {}) {
  const rows = new Map(Object.entries(initial).map(([u, v]) => [u, { down: v.down ? 1 : 0, fails: v.fails }]));
  return {
    rows,
    prepare(sql) {
      return {
        bind(...args) {
          return {
            first: async () => (sql.startsWith('SELECT') ? rows.get(args[0]) ?? null : null),
            run: async () => { if (sql.startsWith('INSERT')) rows.set(args[0], { down: args[1], fails: args[2] }); },
          };
        },
      };
    },
  };
}

function fakeEnv(initial = {}) {
  const DB = fakeDb(initial);
  return {
    TARGETS: JSON.stringify([{ label: 'Oracle 운영', url: URL_ }]),
    ALERT_DISCORD_WEBHOOK_URL: 'https://discord.example/hook',
    DB,
    saved: () => { const r = DB.rows.get(URL_); return r && { down: r.down === 1, fails: r.fails }; },
  };
}

function fakeFetch({ healthOk, hookOk = true }) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, body: init?.body });
    if (url.startsWith('https://discord')) return { ok: hookOk, status: hookOk ? 204 : 500 };
    if (healthOk === 'throw') throw new Error('connect failed');
    return { ok: healthOk, status: healthOk ? 200 : 503 };
  };
  return { fn, calls };
}

test('실제 실행: 기준 횟수만큼 실패하면 Discord로 한 번 알리고 상태를 저장한다', async () => {
  const env = fakeEnv();
  const { fn, calls } = fakeFetch({ healthOk: 'throw' });
  for (let i = 0; i < FAIL_THRESHOLD; i++) await runChecks(env, fn);
  const hooks = calls.filter((c) => c.url.startsWith('https://discord'));
  assert.equal(hooks.length, 1);
  assert.match(JSON.parse(hooks[0].body).content, /서버 응답 없음.*connect failed/);
  assert.equal(env.saved().down, true);
});

test('알림 전송이 실패하면 다운 상태를 저장하지 않아 다음 실행에서 다시 알린다', async () => {
  const env = fakeEnv({ [URL_]: { down: false, fails: FAIL_THRESHOLD - 1 } });
  const { fn } = fakeFetch({ healthOk: false, hookOk: false });
  await runChecks(env, fn);
  assert.equal(env.saved().down, false);
  const retry = fakeFetch({ healthOk: false });
  await runChecks(env, retry.fn);
  assert.equal(retry.calls.filter((c) => c.url.startsWith('https://discord')).length, 1);
});

test('wrangler.json의 크론과 대상이 코드와 맞는다', () => {
  const cfg = JSON.parse(readFileSync(new URL('../wrangler.json', import.meta.url)));
  assert.deepEqual(cfg.triggers.crons, ['* * * * *']);
  const targets = JSON.parse(cfg.vars.TARGETS);
  assert.ok(targets.every((t) => t.url.startsWith('https://') && t.label));
  assert.ok(cfg.d1_databases.some((d) => d.binding === 'DB'));
});

test('복구: 저장된 다운 상태에서 성공하면 복구를 알리고 정상으로 저장한다(D1의 0/1 정수 변환 포함)', async () => {
  const env = fakeEnv({ [URL_]: { down: true, fails: FAIL_THRESHOLD } });
  const { fn, calls } = fakeFetch({ healthOk: true });
  await runChecks(env, fn);
  const hooks = calls.filter((c) => c.url.startsWith('https://discord'));
  assert.equal(hooks.length, 1);
  assert.match(JSON.parse(hooks[0].body).content, /서버 복구/);
  assert.deepEqual(env.saved(), { down: false, fails: 0 });
});
