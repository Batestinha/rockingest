import assert from "node:assert/strict";
import test from "node:test";
import { pendingHeavyWork } from "../../ops/production/pending-heavy-work.mjs";

test("pending topo jobs advertise only background heavy work", async () => {
  const queries = [];
  const database = { query: async (sql) => {
    queries.push(sql);
    return { rows: [{ pending: sql.includes("FROM topo_record_jobs") }] };
  } };
  const jobs = await pendingHeavyWork(database);
  assert.deepEqual(jobs["rockingest-topo-records"], {
    foreground: { queued: 0, active: 0, oldestQueuedAt: null },
    background: { queued: 1, active: 0, oldestQueuedAt: null },
    lastCompletedAt: null,
  });
  assert.match(queries.find((sql) => sql.includes("FROM topo_record_jobs")),
    /state='running' AND lease_expires_at<now\(\)/u);
});

test("a failed page review wakes the background worker for automatic retry", async () => {
  const queries = [];
  const database = { query: async (sql) => {
    queries.push(sql);
    return { rows: [{ pending: sql.includes("rockingest_review_recovery_candidates()") }] };
  } };
  const jobs = await pendingHeavyWork(database);
  assert.equal(jobs["rockingest-runtime-review"].background.queued, 1);
  const recovery=queries.find(sql=>sql.includes("rockingest_review_recovery_candidates()"));
  assert.ok(recovery,"The probe must use the same native recovery policy as the controller and API");
});

test("unprocessed source presentation wakes ingestion in the background", async () => {
  const database = { query: async sql => ({rows:[{pending:sql.includes("source_page_presentation_jobs")} ]}) };
  const jobs=await pendingHeavyWork(database);
  assert.equal(jobs["rockingest-ingestion"].foreground.queued,0);
  assert.equal(jobs["rockingest-ingestion"].background.queued,1);
});

test("repeated recovery attempts check the same source once and keep future work asleep", {
  skip: !process.env.PENDING_WORK_TEST_DATABASE_URL,
}, async () => {
  const { default: pg } = await import("pg");
  const database = new pg.Client({ connectionString: process.env.PENDING_WORK_TEST_DATABASE_URL });
  await database.connect();
  try {
    await database.query(`BEGIN;
      SET LOCAL search_path=pg_temp,public;
      CREATE TEMP TABLE codex_jobs(workload text,resource_type text,resource_id uuid,state text,
        finished_at timestamptz,available_at timestamptz,next_retry_at timestamptz);
      CREATE TEMP TABLE training_campaign_documents(campaign_id uuid,latest_ingestion_run_id uuid);
      CREATE TEMP TABLE candidate_entities(id uuid,ingestion_run_id uuid);
      CREATE TEMP TABLE evaluation_calls(run_id uuid);
      CREATE FUNCTION pg_temp.rockingest_page_adjudications_complete(run_id uuid) RETURNS boolean
        LANGUAGE plpgsql AS $$ BEGIN INSERT INTO evaluation_calls VALUES(run_id); RETURN false; END $$;
      INSERT INTO codex_jobs SELECT 'candidate_review','ingestion_run',
        '00000000-0000-4000-8000-000000000001','failed',now()-interval '2 days',now(),NULL
        FROM generate_series(1,35);
      INSERT INTO codex_jobs VALUES
        ('targeted_repair','ingestion_run','00000000-0000-4000-8000-000000000001','queued',NULL,now(),NULL),
        ('candidate_review','ingestion_run','00000000-0000-4000-8000-000000000002','queued',NULL,now()+interval '1 day',NULL),
        ('runtime_review','source_page','00000000-0000-4000-8000-000000000003','queued',NULL,now(),NULL);`);
    const jobs = await pendingHeavyWork({ query: (sql, values) =>
      sql.includes("FROM codex_jobs WHERE workload") ? database.query(sql.replaceAll(
        "rockingest_page_adjudications_complete(", "pg_temp.rockingest_page_adjudications_complete("), values)
        : Promise.resolve({ rows: [{ pending: false }] }) });
    assert.equal(jobs["rockingest-candidate-review"].background.queued, 0);
    assert.equal(jobs["rockingest-runtime-review"].background.queued, 1);
    assert.deepEqual((await database.query("SELECT run_id FROM evaluation_calls")).rows,
      [{ run_id: "00000000-0000-4000-8000-000000000001" }]);
  } finally {
    await database.query("ROLLBACK");
    await database.end();
  }
});
