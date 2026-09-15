import assert from "node:assert/strict";
import test from "node:test";
import { pendingHeavyWork } from "../../ops/production/pending-heavy-work.mjs";

test("decoded QR jobs wake the capture service without monitored sources", async () => {
  const result = await pendingHeavyWork({query: async sql => ({rows:[{pending:sql.includes("FROM qr_capture_requests")} ]})});
  assert.equal(result["rockingest-capture"],true);
  assert.equal(result["rockingest-ingestion"],false);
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
    assert.equal(result["rockingest-ingestion"], true);
    assert.equal(result["rockingest-runtime-review"], false);
    assert.ok(seen.some(sql => sql.includes(`FROM ${table}`)));
  });
}

test("terminal OCR and alignment computations do not wake ingestion", async () => {
  const seen = [];
  const result = await pendingHeavyWork({ query: async sql => {
    seen.push(sql);
    return { rows: [{ pending: false }] };
  } });
  assert.equal(result["rockingest-ingestion"], false);
  assert.equal(seen.filter(sql => /FROM (ocr_retry_jobs|evidence_computation_jobs)/u.test(sql)).length, 2);
  for (const sql of seen.filter(sql => /FROM (ocr_retry_jobs|evidence_computation_jobs)/u.test(sql))) {
    assert.match(sql, /state IN \('queued','running'\)/u);
    assert.doesNotMatch(sql, /succeeded|failed/u);
  }
});
