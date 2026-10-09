import assert from "node:assert/strict";
import test from "node:test";
import { randomUUID } from "node:crypto";
import { pendingHeavyWork } from "../../ops/production/pending-heavy-work.mjs";

const emptyRow = () => ({ queued: 0, active: 0, blocked: 0, oldest: null, retry_at: null });
function mockDatabase(select, gates = {}) {
  return { query: async (sql, values) => ({ rows: [sql.includes('AS readiness')
    ? { readiness: gates[values[0]] ?? { ready: true } } : { ...emptyRow(), ...select(sql) }] }) };
}

test("the probe reports actual queued, active and delayed topo work", async () => {
  const oldest = '2026-10-02T00:00:00.000Z';
  const jobs = await pendingHeavyWork(mockDatabase(sql => sql.includes('FROM topo_record_jobs')
    ? { queued: 22, active: 1, blocked: 3, oldest, retry_at: '2026-10-08T00:00:00Z' } : {}));
  assert.deepEqual(jobs['rockingest-topo-records'].background, { queued: 22, active: 1, blocked: 3,
    oldestQueuedAt: oldest, blockedReason: 'retry_backoff', retryAt: '2026-10-08T00:00:00Z' });
  assert.equal(jobs['rockingest-topo-records'].foreground.queued, 0);
});

test("blocked account work stays visible without creating runnable hints", async () => {
  const jobs = await pendingHeavyWork(mockDatabase(sql => sql.includes('rockingest_review_recovery_candidates()')
    ? { queued: 22, oldest: '2026-10-02T00:00:00Z' } : {},
    { runtime_review: { ready: false, reason: 'agent_auth_unavailable', retryAt: null } }));
  const review = jobs['rockingest-runtime-review'].background;
  assert.equal(review.queued, 0);
  assert.equal(review.blocked, 22);
  assert.equal(review.blockedReason, 'agent_auth_unavailable');
  assert.equal(review.oldestQueuedAt, '2026-10-02T00:00:00Z');
});

test("fixture preflight can run once while provider work remains blocked", async () => {
  const jobs = await pendingHeavyWork(mockDatabase(sql => sql.includes("fixture_readiness='pending'")
    ? { queued: 1 } : sql.includes("fixture_readiness='blocked'") ? { queued: 2 } : {},
    { parser_repair: { ready: false, reason: 'agent_auth_unavailable', retryAt: null } }));
  assert.equal(jobs['rockingest-automation'].background.queued, 1);
  assert.equal(jobs['rockingest-automation'].background.blocked, 2);
  assert.equal(jobs['rockingest-automation'].background.blockedReason, 'fixture_evidence_missing');
});

test("migrated SQL counts due and delayed reviews and keeps missing fixtures blocked", {
  skip: !process.env.PENDING_WORK_TEST_DATABASE_URL,
}, async () => {
  const url = process.env.PENDING_WORK_TEST_DATABASE_URL;
  assert.equal(new URL(url).hostname, 'rockingest-heavy-lane-role-db');
  const { default: pg } = await import('pg');
  const database = new pg.Client({ connectionString: url });
  await database.connect();
  try {
    await database.query('BEGIN');
    await database.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,created_at,available_at)
      SELECT 'runtime_review','source_page',gen_random_uuid(),'2026-10-02T00:00:00Z',
        CASE WHEN n<=22 THEN now()-interval '1 hour' ELSE now()+interval '1 day' END
      FROM generate_series(1,25) n`);
    const cluster = (await database.query(`INSERT INTO parser_gap_clusters(component,gap_key,summary,parser_version,
      status,fixture_readiness,eligibility_json) VALUES('route_parser',gen_random_uuid()::text,'Missing structured expectation',
        'test-parser','blocked','blocked','{"eligible":false,"blockedReason":"fixture_evidence_missing"}') RETURNING id`)).rows[0].id;
    await database.query(`INSERT INTO auto_patch_runs(cluster_id,branch_name) VALUES($1,'test-only')`, [cluster]);
    const query = (sql, values) => sql.includes('AS readiness')
      ? Promise.resolve({ rows: [{ readiness: { ready: false, reason: 'agent_auth_unavailable', retryAt: null } }] })
      : database.query(sql, values);
    const jobs = await pendingHeavyWork({ query });
    assert.equal(jobs['rockingest-runtime-review'].background.blocked, 25);
    assert.equal(jobs['rockingest-runtime-review'].background.queued, 0);
    assert.equal(jobs['rockingest-runtime-review'].background.oldestQueuedAt.toISOString(), '2026-10-02T00:00:00.000Z');
    assert.equal(jobs['rockingest-automation'].background.blocked, 1);
    assert.equal(jobs['rockingest-automation'].background.queued, 0);
    const readyJobs = await pendingHeavyWork({ query: (sql, values) => sql.includes('AS readiness')
      ? Promise.resolve({ rows: [{ readiness: { ready: true } }] }) : database.query(sql, values) });
    assert.equal(readyJobs['rockingest-runtime-review'].background.queued, 22);
    assert.equal(readyJobs['rockingest-runtime-review'].background.blocked, 3);
  } finally {
    await database.query('ROLLBACK');
    await database.end();
  }
});

test("saved pages remain schedulable for presentation between extraction quanta", {
  skip: !process.env.PENDING_WORK_TEST_DATABASE_URL,
}, async () => {
  const url = process.env.PENDING_WORK_TEST_DATABASE_URL;
  assert.equal(new URL(url).hostname, 'rockingest-heavy-lane-role-db');
  const { default: pg } = await import('pg');
  const database = new pg.Client({ connectionString: url });
  await database.connect();
  try {
    await database.query('BEGIN');
    const document = randomUUID(), run = randomUUID(), page = randomUUID();
    await database.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
      VALUES($1,'Checkpointed guide.pdf','application/pdf',$2,'/evidence/guide.pdf','processing')`,
      [document, randomUUID().replaceAll('-', '').repeat(2)]);
    await database.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number)
      VALUES($1,$2,'processing',3,2)`, [run, document]);
    await database.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,width,height)
      VALUES($1,$2,$3,1,'/evidence/page.png',600,600)`, [page, document, run]);
    const query = (sql, values) => sql.includes('AS readiness')
      ? Promise.resolve({ rows: [{ readiness: { ready: true } }] }) : database.query(sql, values);
    const before = await pendingHeavyWork({ query });
    assert.equal(before['rockingest-evidence'].background.queued, 1);
    await database.query("UPDATE ingestion_runs SET status='queued' WHERE id=$1", [run]);
    const yielded = await pendingHeavyWork({ query });
    assert.equal(yielded['rockingest-evidence'].background.queued, 1);
    assert.equal(yielded['rockingest-evidence'].background.blocked, 0);
    assert.equal((await database.query('SELECT next_page_number FROM ingestion_runs WHERE id=$1', [run])).rows[0].next_page_number, 2);
  } finally {
    await database.query('ROLLBACK');
    await database.end();
  }
});
