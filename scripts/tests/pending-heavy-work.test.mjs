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
    return { rows: [{ pending: sql.includes("last_error_code='codex_timeout'") }] };
  } };
  const jobs = await pendingHeavyWork(database);
  assert.equal(jobs["rockingest-runtime-review"].background.queued, 1);
  const recovery = queries.find(sql => sql.includes("last_error_code='codex_timeout'"));
  assert.match(recovery, /rockingest_cycle_allowed\(p\.ingestion_run_id\)/u);
  assert.match(recovery, /p\.page_number<r\.next_page_number/u);
  assert.match(recovery, /NOT EXISTS \(SELECT 1 FROM codex_jobs newer/u);
  assert.match(recovery, /automaticTimeoutRetry/u);
  assert.match(recovery, /automaticRunFailureRetry/u);
  assert.match(recovery, /last_error_code='codex_run_failed'/u);
});
