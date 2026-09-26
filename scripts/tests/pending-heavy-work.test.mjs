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
