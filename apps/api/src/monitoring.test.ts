import assert from "node:assert/strict";
import { test } from "node:test";
import { monitoringInternals } from "./monitoring.js";

test("monitoring values contain no request or credential detail", () => {
  assert.equal(monitoringInternals.ageSeconds("2026-09-03T00:00:00Z", Date.parse("2026-09-03T00:01:00Z")), 60);
  assert.equal(monitoringInternals.ageSeconds(null), -1);
  assert.equal(monitoringInternals.waitSeconds(
    "2026-09-03T00:02:00Z", Date.parse("2026-09-03T00:01:00Z")
  ), 60);
  assert.equal(monitoringInternals.isFresh(
    "2026-09-03T00:00:00Z", 60, Date.parse("2026-09-03T00:01:00Z")
  ), true);
  assert.equal(monitoringInternals.isFresh(
    "2026-09-03T00:00:00Z", 59, Date.parse("2026-09-03T00:01:00Z")
  ), false);
  assert.equal(
    monitoringInternals.metric("rockingest_value", 12, { period: "day" }),
    'rockingest_value{period="day"} 12'
  );
  assert.match(monitoringInternals.backupFailuresLast24HoursSql, /FROM backup_recovery_sets/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql, /FROM heavy_job_attempts/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql, /workload = 'backup'/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql, /state = 'failed'/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql,
    /WHERE status = 'completed'/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql, /GROUP BY run_id/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql,
    /failed_at > coalesce\(latest_success\.completed_at, '-infinity'::timestamptz\)/u);
  assert.match(monitoringInternals.backupFailuresLast24HoursSql,
    /AS "unrecoveredCount"/u);
  assert.doesNotMatch(monitoringInternals.backupFailuresLast24HoursSql,
    /\b(?:DELETE|UPDATE)\b/u);
  assert.match(monitoringInternals.codexRuntimeSql, /FROM codex_runtime_events/u);
  assert.match(monitoringInternals.codexRuntimeSql, /FROM codex_jobs/u);
  assert.doesNotMatch(monitoringInternals.codexRuntimeSql,
    /(?:token|cost|price|budget|credential|email)/iu);
});
