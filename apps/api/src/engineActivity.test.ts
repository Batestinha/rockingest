import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Pool } from 'pg';
import { ActivityQuerySchema } from './activity-contract.js';
import { ACTIVITY_REUSE_MS, BROWSE_REUSE_MS, BROWSE_TIMEOUT_MS, PLATFORM_PROVIDER_TIMEOUT_MS, PLATFORM_STALE_MS, readEngineActivity } from './engineActivity.js';

// A pool that answers the activity statement after a gate opens (or times it out) and counts how often it ran.
function fakePool(timesOut = false) {
  let statements = 0;
  const windows: string[] = [];
  const timeouts: string[] = [];
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const client = {
    async query(sql: string, params?: unknown[]) {
      if (sql.includes('statement_timeout')) timeouts.push(sql);
      if (!sql.includes('WITH raw AS MATERIALIZED')) return { rows: [] };
      statements++;
      windows.push(String(params?.[5]));
      await gate;
      if (timesOut) throw new Error('canceling statement due to statement timeout');
      return { rows: [{ tasks: [], counts: { total: statements, running: 0, waiting: 0, attention: 0 } }] };
    },
    release() {},
  };
  return { pool: { connect: async () => client } as unknown as Pool, statements: () => statements, windows, timeouts, open: () => release() };
}

test('concurrent identical activity queries run the statement once and share its reading', async () => {
  const fake = fakePool();
  // An explicit start keeps the three reads in one window bucket whatever the clock says.
  const query = ActivityQuerySchema.parse({ view: 'active', limit: 50, since: '2026-11-20T01:52:01.000Z' });
  const first = readEngineActivity(fake.pool, query);
  const second = readEngineActivity(fake.pool, ActivityQuerySchema.parse({ view: 'active', limit: 50, since: '2026-11-20T01:52:01.000Z' }));
  fake.open();
  const [a, b] = await Promise.all([first, second]);
  assert.equal(fake.statements(), 1);
  assert.deepEqual(a.counts, b.counts);
  assert.deepEqual((await readEngineActivity(fake.pool, query)).counts, a.counts, 'reused within its window');
  assert.equal(fake.statements(), 1);
});

test('Hub queries share a reading although Platform stamps each with its own millisecond since', async () => {
  const fake = fakePool();
  fake.open();
  // As Platform's HubActivityService sends them: since = its now − 24 h, a few ms apart; then one 20 s later.
  const hub = (since: string) => ActivityQuerySchema.parse({ view: 'active', limit: 50, since, admissionBlocks: [] });
  await readEngineActivity(fake.pool, hub('2026-11-20T01:52:00.004Z'));
  await readEngineActivity(fake.pool, hub('2026-11-20T01:52:00.917Z'));
  assert.equal(fake.statements(), 1);
  assert.deepEqual(fake.windows, ['2026-11-20T01:52:00.000Z'], 'the statement runs with the floored start the key names');
  await readEngineActivity(fake.pool, hub('2026-11-20T01:52:20.004Z'));
  assert.equal(fake.statements(), 2, 'a window start one reuse period later is read again');
  assert.deepEqual(fake.windows, ['2026-11-20T01:52:00.000Z', '2026-11-20T01:52:15.000Z']);
});

test('the browsing views share a reading and its window for 30 s, the live views for 15 s', async () => {
  const fake = fakePool();
  fake.open();
  const hub = (view: string, since: string) => ActivityQuerySchema.parse({ view, limit: 50, since, admissionBlocks: [] });
  await readEngineActivity(fake.pool, hub('history', '2026-11-20T01:52:00.004Z'));
  await readEngineActivity(fake.pool, hub('history', '2026-11-20T01:52:20.004Z'));
  assert.equal(fake.statements(), 1, 'history 20 s later: the same 30 s window');
  await readEngineActivity(fake.pool, hub('all', '2026-11-20T01:52:29.000Z'));
  await readEngineActivity(fake.pool, hub('history', '2026-11-20T01:52:31.000Z'));
  assert.deepEqual(fake.windows, ['2026-11-20T01:52:00.000Z', '2026-11-20T01:52:00.000Z', '2026-11-20T01:52:30.000Z'],
    'all keeps its own reading; a new window is read again');
  await readEngineActivity(fake.pool, hub('active', '2026-11-20T01:53:50.000Z'));
  assert.equal(fake.windows.at(-1), '2026-11-20T01:53:45.000Z', 'a live view still buckets by 15 s');
});

test('no kept reading is old enough for Platform to drop it', () => {
  // Platform's Hub drops a page more than 45 s behind its read; leave room for the statement and Platform's own 5 s cache.
  for (const reuse of [ACTIVITY_REUSE_MS, BROWSE_REUSE_MS]) assert.ok(reuse + 10_000 <= PLATFORM_STALE_MS, String(reuse));
});

test('a timed-out view is not run again within its window, and is in the next one', async () => {
  const fake = fakePool(true);
  fake.open();
  const hub = (since: string) => ActivityQuerySchema.parse({ view: 'history', limit: 50, since, admissionBlocks: [] });
  await assert.rejects(readEngineActivity(fake.pool, hub('2026-11-20T03:00:00.004Z')), /statement timeout/);
  // Platform keeps its page, with Rockingest unavailable, for 5 s and then asks again.
  await assert.rejects(readEngineActivity(fake.pool, hub('2026-11-20T03:00:05.004Z')), /statement timeout/, 'kept within the window');
  assert.equal(fake.statements(), 1);
  await assert.rejects(readEngineActivity(fake.pool, hub('2026-11-20T03:00:30.004Z')), /statement timeout/);
  assert.equal(fake.statements(), 2, 'the next window is read again');
});

test('the browsing views may run 4 s, the live views 3 s, both inside Platform\'s 5 s for a provider read', async () => {
  const fake = fakePool();
  fake.open();
  for (const view of ['all', 'history', 'active'])
    await readEngineActivity(fake.pool, ActivityQuerySchema.parse({ view, limit: 50, admissionBlocks: [] }));
  assert.deepEqual(fake.timeouts, ["SET LOCAL statement_timeout='4000ms'", "SET LOCAL statement_timeout='4000ms'",
    "SET LOCAL statement_timeout='3000ms'"]);
  // Room for the transaction, TLS and the page's JSON on the way back.
  assert.ok(BROWSE_TIMEOUT_MS + 500 <= PLATFORM_PROVIDER_TIMEOUT_MS);
});

test('different queries and different pools never share a reading', async () => {
  const one = fakePool(), other = fakePool();
  one.open(); other.open();
  await readEngineActivity(one.pool, ActivityQuerySchema.parse({ view: 'active', limit: 50 }));
  await readEngineActivity(one.pool, ActivityQuerySchema.parse({ view: 'attention', limit: 50 }));
  await readEngineActivity(other.pool, ActivityQuerySchema.parse({ view: 'active', limit: 50 }));
  assert.equal(one.statements(), 2);
  assert.equal(other.statements(), 1);
});
