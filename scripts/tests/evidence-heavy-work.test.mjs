import assert from "node:assert/strict";
import test from "node:test";
import { pendingHeavyWork } from "../../ops/production/pending-heavy-work.mjs";

test("decoded QR jobs wake the capture service without monitored sources", async () => {
  const result = await pendingHeavyWork({query: async sql => ({rows:[{pending:sql.includes("FROM qr_capture_requests")} ]})});
  assert.equal(result["rockingest-capture"].background.queued, 1);
  assert.equal(result["rockingest-capture"].foreground.queued, 0);
  assert.equal(result["rockingest-ingestion"].background.queued, 0);
  assert.equal(result["rockingest-ingestion"].foreground.queued, 0);
});

for (const table of ["ocr_retry_jobs", "evidence_computation_jobs"]) {
  test(`the ingestion service wakes for ${table} without a queued ingestion run`, async () => {
    const seen = [];
    const result = await pendingHeavyWork({ query: async (sql) => {
      seen.push(sql);
      assert.match(sql, /^SELECT EXISTS /u);
      assert.doesNotMatch(sql, /\b(INSERT|UPDATE|DELETE|FOR UPDATE)\b/u);
      return { rows: [{ pending: sql.includes(`FROM ${table} WHERE state IN ('queued','running')`) }] };
    } });
    assert.equal(result["rockingest-ingestion"].background.queued, 1);
    assert.equal(result["rockingest-ingestion"].foreground.queued, table === "ocr_retry_jobs" ? 1 : 0);
    assert.equal(result["rockingest-runtime-review"].background.queued, 0);
    assert.ok(seen.some(sql => sql.includes(`FROM ${table}`)));
  });
}

test("terminal OCR and alignment computations do not wake ingestion", async () => {
  const seen = [];
  const result = await pendingHeavyWork({ query: async sql => {
    seen.push(sql);
    return { rows: [{ pending: false }] };
  } });
  assert.equal(result["rockingest-ingestion"].background.queued, 0);
  assert.equal(result["rockingest-ingestion"].foreground.queued, 0);
  const directWorkQueries = seen.filter(sql => /FROM (ocr_retry_jobs|evidence_computation_jobs) WHERE state/u.test(sql));
  assert.deepEqual(
    new Set(directWorkQueries.map(sql => sql.match(/FROM (ocr_retry_jobs|evidence_computation_jobs)/u)?.[1])),
    new Set(["ocr_retry_jobs", "evidence_computation_jobs"]),
  );
  for (const sql of directWorkQueries) {
    assert.match(sql, /state IN \('queued','running'\)/u);
    assert.doesNotMatch(sql, /succeeded|failed/u);
  }
});

test("a queued or lease-expired account login wakes the Codex runtime controller", async () => {
  const seen = [];
  const result = await pendingHeavyWork({ query: async sql => {
    seen.push(sql);
    return { rows: [{ pending: sql.includes("FROM codex_auth_sessions") }] };
  } });
  assert.equal(result["rockingest-runtime-review"].background.queued, 1);
  const query = seen.find(sql => sql.includes("FROM codex_auth_sessions"));
  assert.match(query, /status = 'queued'/u);
  assert.match(query, /lease_expires_at <= now\(\)/u);
  assert.doesNotMatch(query, /\b(INSERT|UPDATE|DELETE|FOR UPDATE)\b/u);
});
