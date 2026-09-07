import { statfs } from "node:fs/promises";
import Fastify, { LogController, type FastifyInstance } from "fastify";
import type { Pool } from "pg";

interface TimestampRow {
  completedAt: Date | string | null;
}

interface BackupFailureRow {
  count: string | number;
  unrecoveredCount: string | number;
}

interface CodexRuntimeRow {
  authReady: boolean;
  lastSuccessAt: Date | string | null;
  oldestBacklogAt: Date | string | null;
  rateLimitWaitUntil: Date | string | null;
  hostPressurePaused: boolean;
  runningRuntimeReview: string | number;
  runningCandidateReview: string | number;
  runningTargetedRepair: string | number;
  runningParserPatch: string | number;
}

const backupFailuresLast24HoursSql = `
  WITH latest_success AS (
    SELECT max(completed_at) AS completed_at
    FROM backup_recovery_sets
    WHERE status = 'completed'
  ), raw_failures AS (
    SELECT id::text AS run_id, completed_at AS failed_at
    FROM backup_recovery_sets
    WHERE status = 'failed'
    UNION ALL
    SELECT run_id, created_at AS failed_at
    FROM heavy_job_attempts
    WHERE workload = 'backup'
      AND state = 'failed'
  ), failure_runs AS (
    SELECT run_id, max(failed_at) AS failed_at
    FROM raw_failures
    GROUP BY run_id
  )
  SELECT count(*) AS count,
         count(*) FILTER (
           WHERE failed_at > coalesce(latest_success.completed_at, '-infinity'::timestamptz)
         ) AS "unrecoveredCount"
  FROM failure_runs CROSS JOIN latest_success
  WHERE failed_at > now() - interval '24 hours'
`;

const codexRuntimeSql = `
  SELECT
    COALESCE((
      SELECT event.status = 'ready'
      FROM codex_runtime_events event
      WHERE event.event_type IN ('readiness', 'auth_failure')
      ORDER BY event.occurred_at DESC, event.id DESC
      LIMIT 1
    ), false) AS "authReady",
    (SELECT max(occurred_at) FROM codex_runtime_events WHERE event_type = 'success') AS "lastSuccessAt",
    (SELECT min(created_at) FROM codex_jobs WHERE state IN ('queued', 'rate_limited')) AS "oldestBacklogAt",
    (SELECT min(next_retry_at) FROM codex_jobs WHERE state = 'rate_limited') AS "rateLimitWaitUntil",
    EXISTS (
      SELECT 1 FROM codex_runtime_events
      WHERE event_type = 'host_pressure_pause'
        AND occurred_at > now() - interval '10 minutes'
    ) AS "hostPressurePaused",
    (SELECT count(*) FROM codex_jobs WHERE state = 'running' AND workload = 'runtime_review') AS "runningRuntimeReview",
    (SELECT count(*) FROM codex_jobs WHERE state = 'running' AND workload = 'candidate_review') AS "runningCandidateReview",
    (SELECT count(*) FROM codex_jobs WHERE state = 'running' AND workload = 'targeted_repair') AS "runningTargetedRepair",
    (SELECT count(*) FROM codex_jobs WHERE state = 'running' AND workload = 'parser_patch') AS "runningParserPatch"
`;

function ageSeconds(value: Date | string | null | undefined, now = Date.now()): number {
  if (!value) return -1;
  return Math.max(0, Math.floor((now - new Date(value).getTime()) / 1000));
}

function waitSeconds(value: Date | string | null | undefined, now = Date.now()): number {
  if (!value) return 0;
  return Math.max(0, Math.ceil((new Date(value).getTime() - now) / 1000));
}

function metric(name: string, value: number, labels?: Record<string, string>): string {
  const serializedLabels = labels
    ? `{${Object.entries(labels).map(([key, item]) => `${key}=${JSON.stringify(item)}`).join(",")}}`
    : "";
  return `${name}${serializedLabels} ${Number.isFinite(value) ? value : 0}`;
}

function isFresh(value: Date | string | null | undefined, maximumAgeSeconds: number, now: number): boolean {
  const age = ageSeconds(value, now);
  return age >= 0 && age <= maximumAgeSeconds;
}

export function buildMonitoringApp(input: {
  database: Pool;
  storageDir: string;
}): FastifyInstance {
  const app = Fastify({
    logger: false,
    logController: new LogController({ disableRequestLogging: true })
  });

  app.get("/live", async () => ({ ok: true }));
  app.get("/ready", async (_request, reply) => {
    try {
      const now = Date.now();
      const [database, backup, restore, failedBackups, storage] = await Promise.all([
        input.database.query("SELECT 1"),
        input.database.query<TimestampRow>(`
          SELECT completed_at AS "completedAt" FROM backup_recovery_sets
          WHERE status = 'completed' ORDER BY completed_at DESC LIMIT 1
        `),
        input.database.query<TimestampRow>(`
          SELECT completed_at AS "completedAt" FROM restore_rehearsal_receipts
          ORDER BY completed_at DESC LIMIT 1
        `),
        input.database.query<BackupFailureRow>(backupFailuresLast24HoursSql),
        statfs(input.storageDir)
      ]);
      void database;
      const totalBytes = Number(storage.blocks) * Number(storage.bsize);
      const availableBytes = Number(storage.bavail) * Number(storage.bsize);
      const usedRatio = totalBytes > 0 ? (totalBytes - availableBytes) / totalBytes : 1;
      const blockers = [
        ...(isFresh(backup.rows[0]?.completedAt, 36 * 60 * 60, now) ? [] : ["backup_stale"]),
        ...(isFresh(restore.rows[0]?.completedAt, 35 * 24 * 60 * 60, now) ? [] : ["restore_rehearsal_stale"]),
        ...(Number(failedBackups.rows[0]?.unrecoveredCount ?? 0) === 0 ? [] : ["backup_failure"]),
        ...(usedRatio < 0.85 ? [] : ["evidence_storage_critical"])
      ];
      // Codex authentication is deliberately not a service-readiness blocker:
      // evidence browsing and human review remain available while model work
      // fails closed and reports a separate degraded state.
      return blockers.length === 0
        ? { ok: true }
        : reply.code(503).send({ ok: false, blockers });
    } catch {
      return reply.code(503).send({ ok: false, blockers: ["control_plane"] });
    }
  });

  app.get("/metrics", async (_request, reply) => {
    const now = Date.now();
    const [backup, restore, failedBackups, codex, heavyAttempts, stuckAutomation, storage] = await Promise.all([
      input.database.query<TimestampRow>(`
        SELECT completed_at AS "completedAt" FROM backup_recovery_sets
        WHERE status = 'completed' ORDER BY completed_at DESC LIMIT 1
      `),
      input.database.query<TimestampRow>(`
        SELECT completed_at AS "completedAt" FROM restore_rehearsal_receipts
        ORDER BY completed_at DESC LIMIT 1
      `),
      input.database.query<BackupFailureRow>(backupFailuresLast24HoursSql),
      input.database.query<CodexRuntimeRow>(codexRuntimeSql),
      input.database.query<{ state: string; count: string | number }>(`
        SELECT state, count(*) AS count FROM heavy_job_attempts
        WHERE created_at > now() - interval '24 hours'
        GROUP BY state
      `),
      input.database.query<{ count: string | number }>(`
        SELECT count(*) AS count FROM auto_patch_runs
        WHERE status IN ('claimed', 'fixtures_generated', 'verifying', 'patch_required', 'patched')
          AND started_at < now() - interval '30 minutes'
      `),
      statfs(input.storageDir)
    ]);
    const totalBytes = Number(storage.blocks) * Number(storage.bsize);
    const availableBytes = Number(storage.bavail) * Number(storage.bsize);
    const usedRatio = totalBytes > 0 ? (totalBytes - availableBytes) / totalBytes : 0;
    const runtime = codex.rows[0];
    const coreReady = isFresh(backup.rows[0]?.completedAt, 36 * 60 * 60, now)
      && isFresh(restore.rows[0]?.completedAt, 35 * 24 * 60 * 60, now)
      && Number(failedBackups.rows[0]?.unrecoveredCount ?? 0) === 0
      && usedRatio < 0.85;
    const running = new Map([
      ["runtime_review", Number(runtime?.runningRuntimeReview ?? 0)],
      ["candidate_review", Number(runtime?.runningCandidateReview ?? 0)],
      ["targeted_repair", Number(runtime?.runningTargetedRepair ?? 0)],
      ["parser_patch", Number(runtime?.runningParserPatch ?? 0)]
    ]);
    const lines = [
      "# TYPE rockingest_ready gauge",
      metric("rockingest_ready", coreReady ? 1 : 0),
      "# TYPE rockingest_codex_auth_ready gauge",
      metric("rockingest_codex_auth_ready", runtime?.authReady === true ? 1 : 0),
      "# TYPE rockingest_codex_last_success_age_seconds gauge",
      metric("rockingest_codex_last_success_age_seconds", ageSeconds(runtime?.lastSuccessAt, now)),
      "# TYPE rockingest_codex_backlog_age_seconds gauge",
      metric("rockingest_codex_backlog_age_seconds", ageSeconds(runtime?.oldestBacklogAt, now)),
      "# TYPE rockingest_codex_current_workload gauge",
      ...[...running].map(([workload, count]) => metric("rockingest_codex_current_workload", count, { workload })),
      "# TYPE rockingest_codex_rate_limit_wait_seconds gauge",
      metric("rockingest_codex_rate_limit_wait_seconds", waitSeconds(runtime?.rateLimitWaitUntil, now)),
      "# TYPE rockingest_codex_host_pressure_paused gauge",
      metric("rockingest_codex_host_pressure_paused", runtime?.hostPressurePaused === true ? 1 : 0),
      "# TYPE rockingest_backup_age_seconds gauge",
      metric("rockingest_backup_age_seconds", ageSeconds(backup.rows[0]?.completedAt, now)),
      metric("rockingest_restore_rehearsal_age_seconds", ageSeconds(restore.rows[0]?.completedAt, now)),
      "# TYPE rockingest_backup_failures_24h gauge",
      metric("rockingest_backup_failures_24h", Number(failedBackups.rows[0]?.count ?? 0)),
      metric("rockingest_automation_stuck", Number(stuckAutomation.rows[0]?.count ?? 0)),
      ...heavyAttempts.rows.map((row) => metric(
        "rockingest_heavy_job_attempts_24h",
        Number(row.count),
        { state: row.state }
      )),
      "# TYPE rockingest_evidence_storage_used_ratio gauge",
      metric("rockingest_evidence_storage_used_ratio", usedRatio)
    ];
    return reply.type("text/plain; version=0.0.4; charset=utf-8").send(`${lines.join("\n")}\n`);
  });
  return app;
}

export const monitoringInternals = {
  ageSeconds,
  waitSeconds,
  backupFailuresLast24HoursSql,
  codexRuntimeSql,
  isFresh,
  metric
};
