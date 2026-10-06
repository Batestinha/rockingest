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
