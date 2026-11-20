import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { test } from 'node:test';
import pg from 'pg';
import { ActivityQuerySchema } from './activity-contract.js';
import { readEngineActivity } from './engineActivity.js';

// A throwaway database only: the test creates the engine's tables it reads in a schema of its own (and dbos).
const url = process.env.ENGINE_ACTIVITY_TEST_DATABASE_URL;

test('a view that drops finished units counts them without listing them: every count and task is unchanged', { skip: !url }, async () => {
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
    const all = await read({ view: 'all' });                    // lists every unit: the path without the count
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
  } finally {
    await pool.end();
    await admin.query(`DROP SCHEMA ${schema} CASCADE`);
    await admin.end();
  }
});
