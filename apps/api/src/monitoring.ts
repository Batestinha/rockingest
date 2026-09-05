import { statfs } from "node:fs/promises";
import Fastify, { LogController, type FastifyInstance } from "fastify";
import type { Pool } from "pg";
import { ModelBudgetStore } from "./modelBudgetStore.js";

interface TimestampRow {
  completedAt: Date | string | null;
}

interface BackupFailureRow {
  count: string | number;
  unrecoveredCount: string | number;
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

function ageSeconds(value: Date | string | null | undefined, now = Date.now()): number {
  if (!value) return -1;
  return Math.max(0, Math.floor((now - new Date(value).getTime()) / 1000));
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
  modelProxyOrigin: string;
  fetcher?: typeof fetch;
}): FastifyInstance {
  const app = Fastify({
    logger: false,
    logController: new LogController({ disableRequestLogging: true })
  });
  const budget = new ModelBudgetStore(input.database);
  const fetcher = input.fetcher ?? fetch;

  app.get("/live", async () => ({ ok: true }));
  app.get("/ready", async (_request, reply) => {
    try {
      const now = Date.now();
      const [database, backup, restore, failedBackups, crossChecks, proxy, budgetSummary, storage] = await Promise.all([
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
        input.database.query<{ count: string | number }>(`
          SELECT count(*) AS count FROM codex_usage_cross_checks
          WHERE comparison_status <> 'matched' AND created_at > now() - interval '24 hours'
        `),
        fetcher(`${input.modelProxyOrigin}/health/ready`, {
          signal: AbortSignal.timeout(3_000),
          redirect: "error"
        }),
        budget.summary(),
        statfs(input.storageDir)
      ]);
      void database;
      const daily = budgetSummary.daily as Record<string, number>;
      const monthly = budgetSummary.monthly as Record<string, number>;
      const totalBytes = Number(storage.blocks) * Number(storage.bsize);
      const availableBytes = Number(storage.bavail) * Number(storage.bsize);
      const usedRatio = totalBytes > 0 ? (totalBytes - availableBytes) / totalBytes : 1;
      const blockers = [
        ...(proxy.ok ? [] : ["model_proxy"]),
        ...(isFresh(backup.rows[0]?.completedAt, 36 * 60 * 60, now) ? [] : ["backup_stale"]),
        ...(isFresh(restore.rows[0]?.completedAt, 35 * 24 * 60 * 60, now) ? [] : ["restore_rehearsal_stale"]),
        ...(Number(failedBackups.rows[0]?.unrecoveredCount ?? 0) === 0
          ? [] : ["backup_failure"]),
        ...(Number(crossChecks.rows[0]?.count ?? 0) === 0 ? [] : ["model_usage_crosscheck"]),
        ...((daily.remainingMicroEur ?? 0) > 0 && (monthly.remainingMicroEur ?? 0) > 0
          ? [] : ["model_budget_exhausted"]),
        ...(usedRatio < 0.85 ? [] : ["evidence_storage_critical"])
      ];
      return blockers.length === 0
        ? { ok: true }
        : reply.code(503).send({ ok: false, blockers });
    } catch {
      return reply.code(503).send({ ok: false, blockers: ["control_plane"] });
    }
  });

  app.get("/metrics", async (_request, reply) => {
    const now = Date.now();
    const [provider, backup, restore, failedBackups, crossChecks, heavyAttempts, stuckAutomation,
      proxyReady, budgetSummary, storage] = await Promise.all([
      input.database.query<{ ready: boolean }>(`
        SELECT NOT paused AND active_credential_version_id IS NOT NULL AS ready
        FROM model_provider_state WHERE provider = 'openai'
      `),
      input.database.query<TimestampRow>(`
        SELECT completed_at AS "completedAt" FROM backup_recovery_sets
        WHERE status = 'completed' ORDER BY completed_at DESC LIMIT 1
      `),
      input.database.query<TimestampRow>(`
        SELECT completed_at AS "completedAt" FROM restore_rehearsal_receipts
        ORDER BY completed_at DESC LIMIT 1
      `),
      input.database.query<BackupFailureRow>(backupFailuresLast24HoursSql),
      input.database.query<{ count: string | number }>(`
        SELECT count(*) AS count FROM codex_usage_cross_checks
        WHERE comparison_status <> 'matched' AND created_at > now() - interval '24 hours'
      `),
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
      fetcher(`${input.modelProxyOrigin}/health/ready`, {
        signal: AbortSignal.timeout(3_000),
        redirect: "error"
      }).then((response) => response.ok).catch(() => false),
      budget.summary(),
      statfs(input.storageDir)
    ]);
    const daily = budgetSummary.daily as Record<string, number>;
    const monthly = budgetSummary.monthly as Record<string, number>;
    const totalBytes = Number(storage.blocks) * Number(storage.bsize);
    const availableBytes = Number(storage.bavail) * Number(storage.bsize);
    const usedRatio = totalBytes > 0 ? (totalBytes - availableBytes) / totalBytes : 0;
    const credentialReady = provider.rows[0]?.ready === true;
    const overallReady = credentialReady && proxyReady
      && isFresh(backup.rows[0]?.completedAt, 36 * 60 * 60, now)
      && isFresh(restore.rows[0]?.completedAt, 35 * 24 * 60 * 60, now)
      && Number(failedBackups.rows[0]?.unrecoveredCount ?? 0) === 0
      && Number(crossChecks.rows[0]?.count ?? 0) === 0
      && (daily.remainingMicroEur ?? 0) > 0
      && (monthly.remainingMicroEur ?? 0) > 0
      && usedRatio < 0.85;
    const lines = [
      "# TYPE rockingest_ready gauge",
      metric("rockingest_ready", overallReady ? 1 : 0),
      metric("rockingest_model_credential_valid", credentialReady ? 1 : 0),
      metric("rockingest_model_proxy_ready", proxyReady ? 1 : 0),
      "# TYPE rockingest_model_budget_micro_eur gauge",
      metric("rockingest_model_budget_micro_eur", daily.spentMicroEur ?? 0, { period: "day", state: "spent" }),
      metric("rockingest_model_budget_micro_eur", daily.reservedMicroEur ?? 0, { period: "day", state: "reserved" }),
      metric("rockingest_model_budget_micro_eur", daily.remainingMicroEur ?? 0, { period: "day", state: "remaining" }),
      metric("rockingest_model_budget_micro_eur", monthly.spentMicroEur ?? 0, { period: "month", state: "spent" }),
      metric("rockingest_model_budget_micro_eur", monthly.reservedMicroEur ?? 0, { period: "month", state: "reserved" }),
      metric("rockingest_model_budget_micro_eur", monthly.remainingMicroEur ?? 0, { period: "month", state: "remaining" }),
      "# TYPE rockingest_backup_age_seconds gauge",
      metric("rockingest_backup_age_seconds", ageSeconds(backup.rows[0]?.completedAt, now)),
      metric("rockingest_restore_rehearsal_age_seconds", ageSeconds(restore.rows[0]?.completedAt, now)),
      "# TYPE rockingest_backup_failures_24h gauge",
      metric("rockingest_backup_failures_24h", Number(failedBackups.rows[0]?.count ?? 0)),
      metric("rockingest_automation_stuck", Number(stuckAutomation.rows[0]?.count ?? 0)),
      metric("rockingest_codex_usage_crosscheck_failures_24h", Number(crossChecks.rows[0]?.count ?? 0)),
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

export const monitoringInternals = { ageSeconds, backupFailuresLast24HoursSql, isFresh, metric };
