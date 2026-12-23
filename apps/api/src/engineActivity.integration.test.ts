import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { test } from 'node:test';
import pg from 'pg';
import { ActivityQuerySchema, activityKey } from './activity-contract.js';
import { readEngineActivity } from './engineActivity.js';

// A throwaway database only: the test creates the engine's tables it reads in a schema of its own (and dbos).
const url = process.env.ENGINE_ACTIVITY_TEST_DATABASE_URL;

// The engine's tables the activity statement reads, in a schema of its own (and dbos), dropped afterwards.
async function withEngineTables(body: (admin: pg.Client, pool: pg.Pool) => Promise<void>) {
  assert.equal(new URL(url!).pathname, '/engine_activity_test');
  const schema = `engine_activity_${randomUUID().replaceAll('-', '')}`;
  const admin = new pg.Client({ connectionString: url });
  await admin.connect();
  const pool = new pg.Pool({ connectionString: url, options: `-c search_path=${schema}` });
  try {
    await admin.query(`CREATE SCHEMA ${schema}; SET search_path=${schema};
      CREATE SCHEMA IF NOT EXISTS dbos;
      CREATE TABLE IF NOT EXISTS dbos.workflow_status(workflow_uuid text PRIMARY KEY,status text,updated_at bigint,started_at_epoch_ms bigint);
      CREATE TABLE sources(id uuid PRIMARY KEY,display_name text,retired_at timestamptz);
      CREATE TABLE versions(id uuid PRIMARY KEY,source_id uuid,captured_at timestamptz,updated_at timestamptz,current boolean);
      CREATE TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,receipt jsonb,completed_at timestamptz,workflow_id text,
        attempt int DEFAULT 1,error_code text,retry_at timestamptz);
      CREATE TABLE agent_attempts(id uuid PRIMARY KEY,unit_id uuid,state text,created_at timestamptz);
      CREATE TABLE topo_repair_progress(version_id uuid,page int,started_at timestamptz,updated_at timestamptz,steps int);
      CREATE TABLE deliveries(id uuid,version_id uuid,state text,error_code text,workflow_id text,attempt int);
      CREATE TABLE climb_work(version_id uuid,source_id uuid,state text,blocker jsonb,updated_at timestamptz);
      CREATE TABLE parser_improvement_jobs(id uuid,component text,created_at timestamptz,updated_at timestamptz,lease_until timestamptz,
        state text,attempts int,error_code text);`);
    await body(admin, pool);
  } finally {
    await pool.end();
    await admin.query(`DROP SCHEMA ${schema} CASCADE`);
    await admin.end();
  }
}

test('a view that drops finished units counts them without listing them: every count and task is unchanged', { skip: !url }, async () => {
  await withEngineTables(async (admin, pool) => {
    const source = randomUUID(), version = randomUUID(), now = Date.now();
    const at = (minutes: number) => new Date(now - minutes * 60_000).toISOString();
    await admin.query('INSERT INTO sources VALUES($1,$2,NULL)', [source, 'Guide']);
    // The version predates the window, so a unit completed only through its workflow is counted by the workflow's time
    // (f2's mutation check, 2026-11-21: at 600 min the version's own time counted it either way).
    await admin.query('INSERT INTO versions VALUES($1,$2,$3,$3,true)', [version, source, at(2 * 24 * 60)]);
    const unit = async (receipt: boolean, completed: string | null, workflow?: [string, number]) => {
      const id = randomUUID(), workflowId = workflow ? `unit:${id}:1` : null;
      if (workflow) await admin.query('INSERT INTO dbos.workflow_status VALUES($1,$2,$3,$3)', [workflowId, workflow[0], workflow[1]]);
      await admin.query("INSERT INTO units(id,version_id,kind,receipt,completed_at,workflow_id,error_code) VALUES($1,$2,'understand',$3,$4,$5,$6)",
        [id, version, receipt ? '{}' : null, completed, workflowId, workflow?.[0] === 'ERROR' ? 'model_refused' : null]);
      return id;
    };
    await unit(true, at(60));                                   // succeeded in the window
    await unit(true, null, ['SUCCESS', now - 30 * 60_000]);    // succeeded in the window, completion time from its workflow
    await unit(true, at(3 * 24 * 60));                          // succeeded before the window
    await unit(false, null, ['ERROR', now - 10 * 60_000]);     // failed
    await unit(false, null);                                    // queued
    const running = await unit(false, null);
    await admin.query("INSERT INTO agent_attempts VALUES($1,$2,'running',$3)", [randomUUID(), running, at(5)]);

    const read = (query: Record<string, unknown>) => readEngineActivity(pool, ActivityQuerySchema.parse({ limit: 50, ...query }));
    const all = await read({ view: 'all' });                    // lists every unit
    assert.deepEqual(all.counts, { total: 5, running: 1, waiting: 1, attention: 1 });
    for (const view of ['active', 'attention', 'running', 'waiting']) {
      const page = await read({ view });
      assert.deepEqual(page.counts, all.counts, `${view}: the total is over the window, whatever the view lists`);
      const expected = await read({ view, q: 'Guide' });       // a filter takes the path that builds every unit
      assert.deepEqual(page.tasks, expected.tasks, `${view}: the same tasks`);
      assert.deepEqual(page.counts, expected.counts);
    }
    assert.deepEqual((await read({ view: 'active' })).tasks.map(t => t.state).sort(), ['running', 'waiting']);
    assert.equal((await read({ view: 'history' })).counts.total, 5);
  });
});

test('history and all list, page by page, exactly what building every unit lists, and count the same', { skip: !url }, async () => {
  await withEngineTables(async (admin, pool) => {
    const now = Date.now();
    // Microseconds, so two completions within one millisecond share a listing time (the key's tie is the task id).
    const at = (minutes: number, micros = 0) => new Date(now - minutes * 60_000).toISOString().replace('Z', `${String(micros).padStart(3, '0')}Z`);
    const source = randomUUID(), retired = randomUUID();
    await admin.query('INSERT INTO sources VALUES($1,$2,NULL),($3,$4,$5)', [source, 'Guide', retired, 'Guide', at(60)]);
    // Three versions of the live source (all orders by the version's capture, so each version's units tie on time),
    // one with an old update (a unit with neither completion nor workflow falls back to it), one of the retired source.
    const versions: [string, string, string] = [randomUUID(), randomUUID(), randomUUID()], old = randomUUID(), gone = randomUUID();
    const nth = (i: number) => versions[i % 3]!;
    await admin.query('INSERT INTO versions VALUES($1,$2,$3,$4,true),($5,$2,$6,$6,false),($7,$2,$8,$8,false),($9,$2,$10,$11,false),($12,$13,$4,$4,true)',
      [versions[0], source, at(900, 250), at(20), versions[1], at(700), versions[2], at(500, 999), old, at(400), at(3 * 24 * 60), gone, retired]);
    const unit = async (version: string, receipt: boolean, completed: string | null, workflow?: [string, number]) => {
      const id = randomUUID(), workflowId = workflow ? `unit:${id}:1` : null;
      if (workflow) await admin.query('INSERT INTO dbos.workflow_status VALUES($1,$2,$3,$3)', [workflowId, workflow[0], workflow[1]]);
      await admin.query("INSERT INTO units(id,version_id,kind,receipt,completed_at,workflow_id,error_code) VALUES($1,$2,'understand',$3,$4,$5,$6)",
        [id, version, receipt ? '{}' : null, completed, workflowId, workflow?.[0] === 'ERROR' ? 'model_refused' : null]);
      return id;
    };
    for (let i = 0; i < 48; i++) await unit(nth(i), true, at(5 + i * 7, i % 5 === 0 ? 100 : 0));
    await unit(versions[0], true, at(77, 100)); await unit(versions[1], true, at(77, 900));   // one millisecond, two units
    await unit(versions[2], true, at(77, 100));                                               // the same instant again
    for (let i = 0; i < 4; i++) await unit(nth(i), true, null, ['SUCCESS', now - (40 + i) * 60_000]); // workflow's time
    await unit(old, true, null);                                                              // its version's update: 3 days ago
    await unit(versions[0], true, null);                                                      // the version's update, 20 min ago
    await unit(versions[1], true, at(3 * 24 * 60));                                           // before the window
    await unit(gone, true, at(30));                                                           // a retired source's
    await unit(versions[0], false, null, ['ERROR', now - 15 * 60_000]);                       // failed: in history too
    await unit(versions[1], false, null, ['ERROR', now - 77 * 60_000]);
    await unit(versions[2], false, null);                                                     // queued
    const running = await unit(versions[0], false, null);
    await admin.query("INSERT INTO agent_attempts VALUES($1,$2,'running',$3)", [randomUUID(), running, at(5)]);
    await admin.query("INSERT INTO units(id,version_id,kind) VALUES($1,$2,'climb_assemble')", [randomUUID(), versions[0]]); // never admitted

    const read = (query: Record<string, unknown>) => readEngineActivity(pool, ActivityQuerySchema.parse({ limit: 7, ...query }));
    const totals = new Set<number>();
    for (const view of ['all', 'history'] as const) {
      // The source filter takes the path that builds every unit; it matches every task here.
      const pages = async (filter: Record<string, unknown>) => {
        const listed: string[] = [];
        let after = '', more = true, counts: Awaited<ReturnType<typeof read>>['counts'] | undefined;
        for (let n = 0; more && n < 50; n++) {
          const page = await read({ view, after, ...filter });
          listed.push(...page.tasks.map(t => JSON.stringify(t)));
          counts = page.counts; more = page.hasMore;
          if (page.tasks.length) after = activityKey(page.tasks.at(-1)!, view);
        }
        return { listed, counts };
      };
      // Every engine task is automatic (its row names no person), so kind: automatic is no filter that builds every unit:
      // the path the fast one must match. (This provider's own source as a filter is now dropped, so it is fast too.)
      const fast = await pages({}), built = await pages({ kind: 'automatic' });
      assert.ok(built.listed.length > 50, `${view}: enough tasks for several pages`);
      assert.deepEqual(fast.listed, built.listed, `${view}: the same tasks, in the same order, page by page`);
      assert.deepEqual(fast.counts, built.counts, `${view}: the same counts`);
      totals.add(fast.counts!.total);
      const keys = built.listed.map(t => activityKey(JSON.parse(t), view));
      assert.deepEqual([...keys].sort(), keys, `${view}: listed in key order`);
      // Cursors that are not the last key of a page: a rank's start, just before a tied time, on a tied unit, past the end.
      const tied = keys.find((key, i) => keys[i + 1]?.slice(0, 16) === key.slice(0, 16))!;
      for (const after of [view === 'all' ? '3' : '0', tied.slice(0, 16), tied, keys[Math.floor(keys.length / 2)]!, keys.at(-1)!, '9']) {
        const one = await read({ view, after, limit: 5 }), other = await read({ view, after, limit: 5, kind: 'automatic' });
        assert.deepEqual(one.tasks, other.tasks, `${view} after ${after}`);
        assert.equal(one.hasMore, other.hasMore, `${view} after ${after}: hasMore`);
        assert.deepEqual(one.counts, other.counts, `${view} after ${after}: counts`);
      }
    }
    for (const view of ['active', 'attention', 'running', 'waiting']) totals.add((await read({ view })).counts.total);
    assert.equal(totals.size, 1, `one total over the window, whatever the view: ${[...totals]}`);
  });
});
