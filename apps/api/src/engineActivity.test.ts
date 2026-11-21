import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Pool } from 'pg';
import { ActivityQuerySchema } from './activity-contract.js';
import { readEngineActivity } from './engineActivity.js';

// A pool that answers the activity statement after a gate opens and counts how often it ran.
function fakePool() {
  let statements = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const client = {
    async query(sql: string) {
      if (!sql.includes('WITH raw AS MATERIALIZED')) return { rows: [] };
      statements++;
      await gate;
      return { rows: [{ tasks: [], counts: { total: statements, running: 0, waiting: 0, attention: 0 } }] };
    },
    release() {},
  };
  return { pool: { connect: async () => client } as unknown as Pool, statements: () => statements, open: () => release() };
}

test('concurrent identical activity queries run the statement once and share its reading', async () => {
  const fake = fakePool();
  const query = ActivityQuerySchema.parse({ view: 'active', limit: 50 });
  const first = readEngineActivity(fake.pool, query);
  const second = readEngineActivity(fake.pool, ActivityQuerySchema.parse({ view: 'active', limit: 50 }));
  fake.open();
  const [a, b] = await Promise.all([first, second]);
  assert.equal(fake.statements(), 1);
  assert.deepEqual(a.counts, b.counts);
  assert.deepEqual((await readEngineActivity(fake.pool, query)).counts, a.counts, 'reused within its window');
  assert.equal(fake.statements(), 1);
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
