import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import {
  loadRuntimeSettings,
  upsertRuntimeSetting,
  type RuntimeSettings
} from "../runtimeSettings.js";
import { buildSourceWorkflowStatus, type WorkflowStatusRow } from "../workflowStatus.js";
import { createSourceReviewReadinessCache } from "../sourceReviewReadinessCache.js";

export const workspaceReadinessCache = createSourceReviewReadinessCache(pool);

const PaginationSchema = z.object({
  limit: z.coerce.number().int().positive().max(200).default(50),
  offset: z.coerce.number().int().nonnegative().default(0)
});

const WORKSPACE_SETTING_RULES = {
  "extraction.automaticTopoDetectionEnabled": z.boolean(),
  "extraction.automaticMapDetectionEnabled": z.boolean(),
  "extraction.georeferencingEnabled": z.boolean(),
  "reconciliation.automaticMatchingEnabled": z.boolean(),
  "reconciliation.shadowModeEnabled": z.boolean(),
  "automation.safeModeEnabled": z.boolean(),
  "automation.safeModeReason": z.string().trim().max(500),
  "automation.maxHostLoad1m": z.number().nonnegative().max(128),
  "automation.minAvailableMemoryMb": z.number().int().nonnegative().max(1_048_576),
  "worker.renderedTableExtractionEnabled": z.boolean(),
  "worker.renderedTableMaxRotationsPerPage": z.number().int().min(1).max(4),
  "worker.renderedTableSparseTextLineThreshold": z.number().int().nonnegative().max(10_000),
  "autoPatch.shadowModeEnabled": z.boolean(),
  "autoPatch.pollIntervalSeconds": z.number().int().positive().max(86_400)
} as const;

const workflowSql = `
  WITH sources AS (
    SELECT
      document.id AS source_id,
      'file'::text AS source_kind,
      document.original_filename AS display_name,
      NULL::text AS source_url,
      document.id AS document_id,
      document.id AS latest_document_id,
      document.status::text AS source_status,
      NULL::text AS monitoring_status,
      NULL::text AS check_status,
      document.created_at,
      document.updated_at,
      NULL::timestamptz AS next_scheduled_at
    FROM source_documents document
    WHERE document.source_kind = 'file_upload'

    UNION ALL

    SELECT
      web_source.id AS source_id,
      'web'::text AS source_kind,
      web_source.display_name,
      web_source.start_url AS source_url,
      snapshot.source_document_id AS document_id,
      latest_snapshot.source_document_id AS latest_document_id,
      document.status::text AS source_status,
      web_source.monitoring_status,
      check_record.status AS check_status,
      web_source.created_at,
      web_source.updated_at,
      web_source.next_check_at AS next_scheduled_at
    FROM web_sources web_source
    LEFT JOIN LATERAL (
      SELECT source_document_id
      FROM web_snapshots
      WHERE web_source_id = web_source.id AND source_document_id IS NOT NULL /* selected snapshot */
      ORDER BY captured_at DESC, id DESC
      LIMIT 1
    ) snapshot ON true
    LEFT JOIN LATERAL (
      SELECT source_document_id FROM web_snapshots
      WHERE web_source_id = web_source.id AND source_document_id IS NOT NULL
      ORDER BY captured_at DESC, id DESC LIMIT 1
    ) latest_snapshot ON true
    LEFT JOIN source_documents document ON document.id = snapshot.source_document_id
    LEFT JOIN LATERAL (
      SELECT status
      FROM web_source_checks
      WHERE web_source_id = web_source.id
      ORDER BY requested_at DESC, id DESC
      LIMIT 1
    ) check_record ON true
    WHERE web_source.monitoring_status <> 'archived'
  )
  SELECT
    source.source_id::text AS "sourceId",
    source.source_kind AS "sourceKind",
    source.display_name AS "displayName",
    source.source_url AS "sourceUrl",
    source.document_id::text AS "documentId",
    source.latest_document_id::text AS "latestDocumentId",
    source.source_status AS "sourceStatus",
    source.monitoring_status AS "monitoringStatus",
    source.check_status AS "checkStatus",
    run.status::text AS "runStatus",
    run.id::text AS "runId",
    COALESCE(job_counts.queued_count, 0)::int AS "codexQueuedCount",
    COALESCE(job_counts.running_count, 0)::int AS "codexRunningCount",
    COALESCE(job_counts.rate_limited_count, 0)::int AS "codexRateLimitedCount",
    COALESCE(job_counts.failed_count, 0)::int AS "codexFailedCount",
    COALESCE(job_counts.succeeded_count, 0)::int AS "codexSucceededCount",
    COALESCE(document_counts.page_count, 0)::int AS "pageCount",
    COALESCE(document_counts.candidate_count, 0)::int AS "candidateCount",
    COALESCE(document_counts.awaiting_final_stamp_count, 0)::int AS "awaitingFinalStampCount",
    COALESCE(document_counts.final_stamped_count, 0)::int AS "finalStampedCount",
    COALESCE(document_counts.publishable_final_stamped_count, 0)::int AS "publishableFinalStampedCount",
    COALESCE(document_counts.submission_count, 0)::int AS "submissionCount",
    source.created_at AS "createdAt",
    source.updated_at AS "updatedAt",
    GREATEST(
      source.updated_at,
      COALESCE(run.completed_at, run.started_at, run.created_at, source.updated_at),
      COALESCE(document_counts.last_candidate_at, source.updated_at),
      COALESCE(document_counts.last_submission_at, source.updated_at)
    ) AS "lastActivityAt",
    source.next_scheduled_at AS "nextScheduledAt"
  FROM sources source
  LEFT JOIN LATERAL (
    SELECT id, status, created_at, started_at, completed_at
    FROM ingestion_runs
    WHERE source_document_id = source.document_id
    ORDER BY created_at DESC, id DESC
    LIMIT 1
  ) run ON true
  LEFT JOIN LATERAL (
    WITH latest_candidates AS MATERIALIZED (
      SELECT id, updated_at FROM candidate_entities
      WHERE source_document_id = source.document_id AND ingestion_run_id = run.id
    ), candidate_proposals AS MATERIALIZED (
      SELECT proposal.id, proposal.status, proposal.applied_decision FROM codex_candidate_decision_proposals proposal
      JOIN latest_candidates candidate ON candidate.id = proposal.candidate_entity_id
    ), submitted AS (
      SELECT receipt.snapshot_id, receipt.submitted_at
      FROM candidate_proposals proposal
      JOIN catalog_proposal_snapshots sealed ON sealed.final_stamp_proposal_id = proposal.id
      JOIN catalog_proposal_submission_receipts receipt ON receipt.snapshot_id = sealed.id
    )
    SELECT
      (SELECT COUNT(*)::int FROM source_pages WHERE source_document_id = source.document_id AND ingestion_run_id = run.id) AS page_count,
      (SELECT COUNT(*)::int FROM latest_candidates) AS candidate_count,
      (SELECT COUNT(*)::int FROM candidate_proposals WHERE status = 'proposed') AS awaiting_final_stamp_count,
      (SELECT COUNT(*)::int FROM candidate_proposals WHERE status = 'applied') AS final_stamped_count,
      (SELECT COUNT(*)::int FROM candidate_proposals WHERE status = 'applied' AND applied_decision IN ('approved', 'edited')) AS publishable_final_stamped_count,
      (SELECT COUNT(DISTINCT snapshot_id)::int FROM submitted) AS submission_count,
      (SELECT MAX(updated_at) FROM latest_candidates) AS last_candidate_at,
      (SELECT MAX(submitted_at) FROM submitted) AS last_submission_at
  ) document_counts ON true
  LEFT JOIN LATERAL (
    SELECT
      COUNT(*) FILTER (WHERE job.state = 'queued')::int AS queued_count,
      COUNT(*) FILTER (WHERE job.state = 'running')::int AS running_count,
      COUNT(*) FILTER (WHERE job.state = 'rate_limited')::int AS rate_limited_count,
      COUNT(*) FILTER (WHERE job.state = 'failed')::int AS failed_count,
      (SELECT count(*) FROM source_pages p WHERE p.ingestion_run_id=run.id
        AND rockingest_page_review_complete(p.id))::int AS succeeded_count
    FROM (SELECT DISTINCT ON(workload,resource_type,resource_id) * FROM codex_jobs
      ORDER BY workload,resource_type,resource_id,created_at DESC,id DESC) job
    WHERE job.workload IN('runtime_review','candidate_review') AND (
      (job.resource_type = 'ingestion_run' AND job.resource_id = run.id)
      OR (
        source.document_id IS NOT NULL
        AND job.resource_type = 'source_page'
        AND EXISTS (
          SELECT 1
          FROM source_pages page
          WHERE page.id = job.resource_id
            AND page.source_document_id = source.document_id
            AND page.ingestion_run_id = run.id
        )
      )
      OR (
        source.document_id IS NOT NULL
        AND job.resource_type = 'candidate'
        AND EXISTS (
          SELECT 1
          FROM candidate_entities candidate
          WHERE candidate.id = job.resource_id
            AND candidate.source_document_id = source.document_id
            AND candidate.ingestion_run_id = run.id
        )
      )
    )
  ) job_counts ON true
`;

function settingDescription(key: string): string {
  const descriptions: Record<string, string> = {
    "extraction.automaticTopoDetectionEnabled": "Detect source topo images and propose route-line geometry for human review.",
    "extraction.automaticMapDetectionEnabled": "Detect access maps and propose depicted features for human review.",
    "extraction.georeferencingEnabled": "Run requested map alignments with independent checks and a 10-metre acceptance limit.",
    "reconciliation.automaticMatchingEnabled": "Compare candidates across independent sources using the reviewed identity rules.",
    "reconciliation.shadowModeEnabled": "Record automatic matching suggestions without changing cluster membership."
  };
  if (descriptions[key]) return descriptions[key];
  return `Workspace operator control for ${key}.`;
}

function workspaceSettingValues(settings: RuntimeSettings): Record<keyof typeof WORKSPACE_SETTING_RULES, unknown> {
  return {
    "extraction.automaticTopoDetectionEnabled": false,
    "extraction.automaticMapDetectionEnabled": false,
    "extraction.georeferencingEnabled": false,
    "reconciliation.automaticMatchingEnabled": false,
    "reconciliation.shadowModeEnabled": true,
    "automation.safeModeEnabled": settings.automation.safeModeEnabled,
    "automation.safeModeReason": settings.automation.safeModeReason ?? "",
    "automation.maxHostLoad1m": settings.automation.maxHostLoad1m,
    "automation.minAvailableMemoryMb": settings.automation.minAvailableMemoryMb,
    "worker.renderedTableExtractionEnabled": settings.worker.renderedTableExtractionEnabled,
    "worker.renderedTableMaxRotationsPerPage": settings.worker.renderedTableMaxRotationsPerPage,
    "worker.renderedTableSparseTextLineThreshold": settings.worker.renderedTableSparseTextLineThreshold,
    "autoPatch.shadowModeEnabled": settings.autoPatch.shadowModeEnabled,
    "autoPatch.pollIntervalSeconds": settings.autoPatch.pollIntervalSeconds
  };
}

export async function registerWorkspaceDataRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/internal/workspace/summary", async () => {
    const result = await pool.query(`
      SELECT
        (SELECT COUNT(*) FROM source_documents WHERE source_kind = 'file_upload')::int AS "fileSources",
        (SELECT COUNT(*) FROM web_sources WHERE monitoring_status <> 'archived')::int AS "webSources",
        (SELECT COUNT(*) FROM ingestion_runs WHERE status IN ('queued', 'processing'))::int AS "activeIngestionRuns",
        (SELECT COUNT(*) FROM web_source_checks WHERE status IN ('queued', 'processing'))::int AS "activeWebChecks",
        (SELECT COUNT(*) FROM codex_jobs WHERE state IN ('queued', 'running', 'rate_limited'))::int AS "activeCodexJobs",
        (SELECT COUNT(*) FROM codex_candidate_decision_proposals WHERE status = 'proposed')::int AS "awaitingFinalStamp",
        ((SELECT COUNT(*) FROM catalog_proposal_submission_receipts)
          + (SELECT COUNT(DISTINCT snapshot_id) FROM catalog_subject_publication_receipts))::int AS submissions,
        (
          (SELECT COUNT(*) FROM ingestion_runs WHERE status = 'failed')
          + (SELECT COUNT(*) FROM web_source_checks WHERE status = 'failed')
          + (SELECT COUNT(*) FROM codex_jobs WHERE state = 'failed')
        )::int AS failures
    `);
    const summary = result.rows[0] ?? {};
    const activeWork = Number(summary.activeIngestionRuns ?? 0)
      + Number(summary.activeWebChecks ?? 0)
      + Number(summary.activeCodexJobs ?? 0);
    return { summary, pollAfterMs: activeWork > 0 ? 5000 : 30000 };
  });

  app.get("/api/internal/workspace/workflow-status", async (request) => {
    const query = PaginationSchema.extend({ sourceId: z.string().uuid().optional(), documentId: z.string().uuid().optional() }).strict()
      .refine((value) => !value.documentId || Boolean(value.sourceId), "A selected snapshot requires a source ID").parse(request.query);
    // Only these fixed parameter positions enter SQL. Snapshot IDs remain bound values.
    const selectedSql = (parameter: "$2" | "$4") => query.documentId
      ? workflowSql.replace("/* selected snapshot */", `AND source_document_id = ${parameter}::uuid`)
      : workflowSql;
    const filter = query.sourceId ? ` WHERE source.source_id = $3::uuid${query.documentId ? " AND source.document_id = $4::uuid" : ""}` : "";
    const [rows, count] = await Promise.all([
      pool.query(`${selectedSql("$4")}${filter} ORDER BY "lastActivityAt" DESC, "sourceId" ASC LIMIT $1 OFFSET $2`, [query.limit, query.offset, ...(query.sourceId ? [query.sourceId] : []), ...(query.documentId ? [query.documentId] : [])]),
      query.sourceId ? pool.query(`SELECT COUNT(*)::int AS total FROM (${selectedSql("$2")} WHERE source.source_id = $1::uuid${query.documentId ? " AND source.document_id = $2::uuid" : ""}) scoped`, [query.sourceId, ...(query.documentId ? [query.documentId] : [])]) : pool.query(`
        SELECT (
          (SELECT COUNT(*) FROM source_documents WHERE source_kind = 'file_upload')
          + (SELECT COUNT(*) FROM web_sources WHERE monitoring_status <> 'archived')
        )::int AS total
      `)
    ]);
    const sourceIds = [...new Set(rows.rows.flatMap((row) => row.documentId ? [String(row.documentId)] : []))];
    const readiness = [];
    for (let offset = 0; offset < sourceIds.length; offset += 100) {
      const result = await workspaceReadinessCache.get(sourceIds.slice(offset, offset + 100));
      readiness.push(...result.sources.map((source) => ({ ...source, status: result.status })));
    }
    const bySource = new Map(readiness.map((source) => [source.sourceDocumentId, source]));
    const statuses = rows.rows.map((row) => buildSourceWorkflowStatus(row as WorkflowStatusRow, bySource.get(String(row.documentId))));
    return {
      sources: statuses,
      active: statuses.some((status) => status.active),
      pollAfterMs: statuses.some((status) => status.active) ? 5000 : 30000,
      pagination: { limit: query.limit, offset: query.offset, total: Number(count.rows[0]?.total ?? 0) }
    };
  });

  app.get("/api/internal/workspace/codex-runtime", async () => {
    const result = await pool.query(`
      SELECT
        (SELECT json_build_object(
          'status', CASE
            WHEN event.status = 'ready' THEN 'ready'
            WHEN event.status IS NULL THEN 'unknown'
            ELSE 'degraded'
          END,
          'lastCheckedAt', event.occurred_at,
          'errorCode', event.error_code
        ) FROM codex_runtime_events event
          WHERE event.event_type IN ('readiness', 'auth_failure')
          ORDER BY event.occurred_at DESC LIMIT 1) AS auth,
        (SELECT MAX(occurred_at) FROM codex_runtime_events WHERE event_type = 'success') AS "lastSuccessfulRunAt",
        (SELECT MIN(created_at) FROM codex_jobs WHERE state IN ('queued', 'rate_limited')) AS "oldestBacklogAt",
        (SELECT json_build_object('workload', workload, 'jobId', id, 'startedAt', started_at)
          FROM codex_jobs WHERE state = 'running' ORDER BY started_at ASC LIMIT 1) AS "currentWorkload",
        (SELECT MIN(next_retry_at) FROM codex_jobs WHERE state = 'rate_limited') AS "rateLimitWaitUntil",
        EXISTS (
          SELECT 1 FROM codex_runtime_events
          WHERE event_type = 'host_pressure_pause'
            AND occurred_at > now() - interval '10 minutes'
        ) AS "hostPressurePaused",
        (SELECT COUNT(*) FROM codex_jobs WHERE state IN ('queued', 'rate_limited'))::int AS backlog
    `);
    const runtime = result.rows[0] ?? {};
    return {
      auth: runtime.auth ?? { status: "unknown", lastCheckedAt: null, errorCode: "codex_readiness_unknown" },
      lastSuccessfulRunAt: runtime.lastSuccessfulRunAt ?? null,
      oldestBacklogAt: runtime.oldestBacklogAt ?? null,
      currentWorkload: runtime.currentWorkload ?? null,
      rateLimitWaitUntil: runtime.rateLimitWaitUntil ?? null,
      hostPressurePaused: runtime.hostPressurePaused === true,
      backlog: Number(runtime.backlog ?? 0)
    };
  });

  app.get("/api/internal/workspace/audit", async (request) => {
    const query = PaginationSchema.parse(request.query);
    const result = await pool.query(
      `
        SELECT
          id::text,
          topomare_user_id::text AS "topomareUserId",
          action,
          resource_type AS "resourceType",
          resource_id AS "resourceId",
          details_json AS details,
          occurred_at AS "occurredAt"
        FROM workspace_audit_events
        ORDER BY occurred_at DESC, id DESC
        LIMIT $1 OFFSET $2
      `,
      [query.limit, query.offset]
    );
    return { events: result.rows, pagination: query };
  });

  app.get("/api/internal/workspace/settings", async () => {
    const keys = Object.keys(WORKSPACE_SETTING_RULES);
    const [result, effective] = await Promise.all([pool.query(
      `
        SELECT key, value_json AS value,
               COALESCE(description, 'Allowlisted workspace setting.') AS description,
               updated_at AS "updatedAt"
        FROM runtime_settings
        WHERE key = ANY($1::text[])
        ORDER BY key ASC
      `,
      [keys]
    ), loadRuntimeSettings(pool)]);
    const explicit = new Map(result.rows.map((row) => [String(row.key), row]));
    const values = workspaceSettingValues(effective);
    return {
      settings: keys.map((key) => {
        const row = explicit.get(key);
        return {
          key,
          value: row?.value ?? values[key as keyof typeof WORKSPACE_SETTING_RULES],
          description: row?.description ?? settingDescription(key),
          updatedAt: row?.updatedAt ?? null
        };
      }),
      allowlistedKeys: keys
    };
  });

  app.put("/api/internal/workspace/settings/:key", async (request, reply) => {
    const params = z.object({ key: z.string() }).parse(request.params);
    const schema = WORKSPACE_SETTING_RULES[params.key as keyof typeof WORKSPACE_SETTING_RULES];
    if (!schema) return reply.code(404).send({ error: "setting_not_allowlisted" });
    const body = z.object({ value: z.unknown() }).strict().parse(request.body ?? {});
    const value = schema.parse(body.value);
    await upsertRuntimeSetting(pool, {
      key: params.key,
      value,
      sensitivity: "plain",
      description: settingDescription(params.key)
    });
    return { ok: true, setting: { key: params.key, value } };
  });
}

export const workspaceDataInternals = { WORKSPACE_SETTING_RULES, workflowSql, workspaceSettingValues };
