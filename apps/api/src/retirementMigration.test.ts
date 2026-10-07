import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const sql = await readFile(
  new URL("../../../db/migrations/028_retire_model_api_control.sql", import.meta.url),
  "utf8"
);

test("retirement migration drops only API-control and metering relations in dependency order", () => {
  const retired = [
    "codex_usage_cross_checks",
    "model_usage_reservations",
    "model_budget_ledgers",
    "model_credential_audit_events",
    "model_workload_assignments",
    "model_credential_versions",
    "model_provider_state",
    "llm_usage_events"
  ];
  let prior = -1;
  for (const relation of retired) {
    const position = sql.indexOf(`DROP TABLE ${relation};`);
    assert.ok(position > prior, `${relation} must be retired in explicit dependency order`);
    prior = position;
  }
  for (const preserved of [
    "source_documents",
    "source_pages",
    "web_snapshots",
    "heavy_job_attempts",
    "backup_recovery_sets",
    "deployment_receipts",
    "catalog_proposal_snapshots",
    "catalog_proposal_submission_receipts",
    "schema_migrations"
  ]) {
    assert.doesNotMatch(sql, new RegExp(`DROP\\s+TABLE\\s+${preserved}`, "iu"));
  }
});

test("retirement migration removes obsolete settings and retains a provider-secret guard", () => {
  assert.match(sql, /DELETE FROM runtime_settings/u);
  assert.match(sql, /worker\.llm/u);
  assert.match(sql, /worker\.renderedTableMaxPagesPerRun/u);
  assert.match(sql, /autoPatch\.maxRunsPerDay/u);
  assert.match(sql, /CREATE OR REPLACE FUNCTION reject_runtime_provider_secret/u);
  assert.match(sql, /api\.\?key/u);
});
