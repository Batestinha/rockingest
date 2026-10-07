import assert from "node:assert/strict";
import test from "node:test";
import { resolveRuntimeSettings } from "../runtimeSettings.js";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/rockingest_test";

const { workspaceDataInternals } = await import("./workspaceData.js");

test("the Operations settings surface includes every allowlisted effective default", () => {
  const values = workspaceDataInternals.workspaceSettingValues(resolveRuntimeSettings());
  assert.deepEqual(Object.keys(values).sort(), Object.keys(workspaceDataInternals.WORKSPACE_SETTING_RULES).sort());
  assert.equal(values["automation.safeModeEnabled"], false);
  assert.equal(values["automation.maxHostLoad1m"], 6);
  assert.equal(values["automation.minAvailableMemoryMb"], 1536);
  assert.equal(values["autoPatch.shadowModeEnabled"], true);
});

test("workflow phases count evidence and Codex work only from the latest ingestion run", () => {
  const sql = workspaceDataInternals.workflowSql;
  assert.match(sql, /page\.ingestion_run_id = run\.id/u);
  assert.match(sql, /candidate\.ingestion_run_id = run\.id/u);
  assert.match(sql, /job\.resource_type = 'ingestion_run' AND job\.resource_id = run\.id/u);
});
