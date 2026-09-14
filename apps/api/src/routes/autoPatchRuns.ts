import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { loadRuntimeSettings } from "../runtimeSettings.js";

const UuidParamsSchema = z.object({ id: z.string().uuid() });
const CreatePatchRunBodySchema = z.object({
  baseBranch: z.literal("main").optional(),
  triggerReason: z.string().trim().max(500).optional()
});

const PatchRunStatusSchema = z.enum([
  "queued",
  "claimed",
  "fixtures_generated",
  "verifying",
  "patch_required",
  "patched",
  "verified",
  "pr_opened",
  "merged",
  "auto_merge_queued",
  "promotion_queued",
  "promotion_verifying",
  "promotion_committing",
  "rollback_queued",
  "rolled_back",
  "failed",
  "cancelled"
]);

type PatchRiskLevel = "low" | "medium" | "high";

const activeStatuses = [
  "queued",
  "claimed",
  "fixtures_generated",
  "verifying",
  "patch_required",
  "patched",
  "verified",
  "pr_opened",
  "auto_merge_queued",
  "promotion_queued",
  "promotion_verifying",
  "promotion_committing",
  "rollback_queued"
];

const terminalStatuses = [
  "promotion_committing",
  "verified",
  "pr_opened",
  "merged",
  "rolled_back",
  "failed",
  "cancelled"
];

const patchRunSelect = `
  SELECT
    r.id::text,
    r.cluster_id::text AS "clusterId",
    r.base_branch AS "baseBranch",
    r.branch_name AS "branchName",
    r.base_sha AS "baseSha",
    r.candidate_tree AS "candidateTree",
    r.local_release_id AS "localReleaseId",
    r.local_eligibility_json AS "localEligibility",
    r.local_release_report_json AS "localReleaseReport",
    COALESCE((SELECT jsonb_agg(jsonb_build_object(
      'id', rollback.id::text, 'status', rollback.status, 'report', rollback.report_json,
      'requestedAt', rollback.requested_at, 'completedAt', rollback.completed_at
    ) ORDER BY rollback.requested_at DESC) FROM parser_release_rollbacks rollback
      WHERE rollback.patch_run_id = r.id), '[]'::jsonb) AS "localRollbacks",
    r.commit_sha AS "commitSha",
    r.status,
    r.risk_level AS "riskLevel",
    r.trigger_reason AS "triggerReason",
    r.generated_test_paths AS "generatedTestPaths",
    r.changed_file_paths AS "changedFilePaths",
    r.test_report_json AS "testReport",
    r.eval_report_json AS "evalReport",
    r.verification_report_json AS "verificationReport",
    r.shadow_report_json AS "shadowReport",
    r.rollback_report_json AS "rollbackReport",
    r.rollback_commit_sha AS "rollbackCommitSha",
    r.deployment_status AS "deploymentStatus",
    r.deployment_requested_at AS "deploymentRequestedAt",
    r.deployment_started_at AS "deploymentStartedAt",
    r.deployment_completed_at AS "deploymentCompletedAt",
    r.deployment_commit_sha AS "deploymentCommitSha",
    r.deployment_report_json AS "deploymentReport",
    r.parser_version_before AS "parserVersionBefore",
    r.parser_version_after AS "parserVersionAfter",
    r.approved_for_auto_merge AS "approvedForAutoMerge",
    r.pr_url AS "prUrl",
    r.error_message AS "errorMessage",
    r.started_at AS "startedAt",
    r.completed_at AS "completedAt",
    r.rollback_requested_at AS "rollbackRequestedAt",
    r.created_at AS "createdAt",
    r.updated_at AS "updatedAt"
  FROM auto_patch_runs r
`;

function slug(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48) || "parser";
}

export function riskLevelForParserGap(input: {
  component: string;
  gapKey: string;
  summary: string;
  severity: string;
}): PatchRiskLevel {
  const text = `${input.component} ${input.gapKey} ${input.summary}`.toLowerCase();
  if (
    input.component === "note_parser"
    || /\b(access|hazard|danger|rockfall|loose|closed|restricted|private|ban|banned|perigo|queda|privad|interdito|proibido)\b/.test(text)
  ) {
    return "high";
  }
  if (input.component === "normalizer" || input.component === "topo_parser") {
    return "medium";
  }
  if (input.component === "route_parser" && input.gapKey.includes("route_table_candidate_detection")) {
    return "low";
  }
  if (input.component === "route_parser" && input.severity !== "high") {
    return "low";
  }
  return "medium";
}

async function loadPatchRun(id: string): Promise<Record<string, unknown> | null> {
  const result = await pool.query(`${patchRunSelect} WHERE r.id = $1`, [id]);
  return result.rows[0] ?? null;
}

export async function registerAutoPatchRoutes(app: FastifyInstance): Promise<void> {
  app.post("/api/parser-gaps/:id/patch-runs", async (request, reply) => {
    const params = UuidParamsSchema.parse(request.params);
    const body = CreatePatchRunBodySchema.parse(request.body ?? {});
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const cluster = await client.query<{
        id: string;
        status: string;
        component: string;
        gapKey: string;
        summary: string;
        parserVersion: string;
        severity: string;
      }>(
        `
          SELECT
            id::text,
            status,
            component,
            gap_key AS "gapKey",
            summary,
            parser_version AS "parserVersion",
            severity
          FROM parser_gap_clusters
          WHERE id = $1
          FOR UPDATE
        `,
        [params.id]
      );
      const gap = cluster.rows[0];
      if (!gap) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Parser gap cluster not found." });
      }
      if (gap.status !== "eligible") {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: `Parser gap is ${gap.status}, not eligible.` });
      }

      const existing = await client.query(
        `
          SELECT id::text
          FROM auto_patch_runs
          WHERE cluster_id = $1
            AND status = ANY($2)
          ORDER BY created_at DESC
          LIMIT 1
        `,
        [params.id, activeStatuses]
      );
      if (existing.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "An active patch run already exists for this parser gap." });
      }

      const riskLevel = riskLevelForParserGap(gap);
      const settings = await loadRuntimeSettings(client);
      const baseBranch = body.baseBranch ?? settings.autoPatch.baseBranch;
      const branchName = `auto/parser-gap/${params.id.slice(0, 8)}/${slug(gap.component)}`;
      const triggerReason = body.triggerReason
        ?? `Queued from eligible parser gap ${params.id}.`;

      const inserted = await client.query(
        `
          INSERT INTO auto_patch_runs (
            cluster_id,
            base_branch,
            branch_name,
            status,
            risk_level,
            trigger_reason,
            parser_version_before
          )
          VALUES ($1, $2, $3, 'queued', $4, $5, $6)
          RETURNING id::text
        `,
        [params.id, baseBranch, branchName, riskLevel, triggerReason, gap.parserVersion]
      );
      const runId = inserted.rows[0]?.id;
      await client.query(
        `
          UPDATE parser_gap_clusters
          SET status = 'patching', branch_name = $2, updated_at = now()
          WHERE id = $1
        `,
        [params.id, branchName]
      );
      await client.query("COMMIT");

      const run = typeof runId === "string" ? await loadPatchRun(runId) : null;
      return reply.code(201).send({ run });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.get("/api/auto-patch-runs", async (request) => {
    const QuerySchema = z.object({
      status: z.union([PatchRunStatusSchema, z.literal("all")]).default("all"),
      clusterId: z.string().uuid().optional(),
      q: z.string().trim().max(200).optional(),
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);
    const params: unknown[] = [];
    const where: string[] = [];
    if (query.status !== "all") {
      params.push(query.status);
      where.push(`r.status = $${params.length}`);
    }
    if (query.clusterId) {
      params.push(query.clusterId);
      where.push(`r.cluster_id = $${params.length}`);
    }
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        r.id::text ILIKE $${params.length}
        OR r.status ILIKE $${params.length}
        OR r.branch_name ILIKE $${params.length}
        OR COALESCE(r.pr_url, '') ILIKE $${params.length}
        OR COALESCE(g.summary, '') ILIKE $${params.length}
      )`);
    }
    const countParams = [...params];
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM auto_patch_runs r
        JOIN parser_gap_clusters g ON g.id = r.cluster_id
        ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      `,
      countParams
    );
    params.push(query.limit);
    const limitParam = `$${params.length}`;
    params.push(query.offset);
    const offsetParam = `$${params.length}`;

    const result = await pool.query(
      `
        ${patchRunSelect.replace('r.local_release_report_json AS "localReleaseReport"', '(r.local_release_report_json - \'diff\') AS "localReleaseReport"')}
        ${query.q ? "JOIN parser_gap_clusters g ON g.id = r.cluster_id" : ""}
        ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
        ORDER BY r.created_at DESC
        LIMIT ${limitParam}
        OFFSET ${offsetParam}
      `,
      params
    );
    return {
      runs: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.get("/api/auto-patch-runs/metrics", async () => {
    const [byStatus, byRisk, totals] = await Promise.all([
      pool.query(
        `
          SELECT status, COUNT(*)::int AS count
          FROM auto_patch_runs
          GROUP BY status
          ORDER BY status ASC
        `
      ),
      pool.query(
        `
          SELECT risk_level AS "riskLevel", COUNT(*)::int AS count
          FROM auto_patch_runs
          GROUP BY risk_level
          ORDER BY risk_level ASC
        `
      ),
      pool.query(
        `
          SELECT
            COUNT(*)::int AS total,
            COUNT(*) FILTER (WHERE status IN ('verified', 'pr_opened', 'merged', 'rolled_back'))::int AS successful,
            COUNT(*) FILTER (WHERE status = 'failed')::int AS failed,
            COUNT(*) FILTER (WHERE created_at >= now() - interval '1 day')::int AS "createdLastDay",
            COUNT(*) FILTER (WHERE completed_at >= now() - interval '1 day')::int AS "completedLastDay"
          FROM auto_patch_runs
        `
      )
    ]);
    const total = Number(totals.rows[0]?.total ?? 0);
    const successful = Number(totals.rows[0]?.successful ?? 0);
    const failed = Number(totals.rows[0]?.failed ?? 0);
    return {
      totals: {
        total,
        successful,
        failed,
        createdLastDay: Number(totals.rows[0]?.createdLastDay ?? 0),
        completedLastDay: Number(totals.rows[0]?.completedLastDay ?? 0),
        successRate: total ? successful / total : 0,
        failureRate: total ? failed / total : 0
      },
      byStatus: byStatus.rows,
      byRisk: byRisk.rows
    };
  });

  app.get("/api/auto-patch-runs/:id", async (request, reply) => {
    const params = UuidParamsSchema.parse(request.params);
    const run = await loadPatchRun(params.id);
    if (!run) {
      return reply.code(404).send({ error: "Auto patch run not found." });
    }
    return { run };
  });

  app.post("/api/auto-patch-runs/:id/rollback", async (request, reply) => {
    const params = UuidParamsSchema.parse(request.params);
    const result = await pool.query(
      `INSERT INTO parser_release_rollbacks (patch_run_id)
       SELECT id FROM auto_patch_runs WHERE id = $1 AND status = 'merged' AND commit_sha IS NOT NULL
       ON CONFLICT DO NOTHING RETURNING id::text`, [params.id]
    );
    if (!result.rowCount) return reply.code(409).send({ error: "Rollback requires a merged patch without a pending rollback." });
    return { run: await loadPatchRun(params.id) };
  });

  app.post("/api/auto-patch-runs/:id/cancel", async (request, reply) => {
    const params = UuidParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const result = await client.query<{ clusterId: string; status: string }>(
        `
          UPDATE auto_patch_runs
          SET status = 'cancelled', completed_at = now(), updated_at = now()
          WHERE id = $1
          AND status <> ALL($2)
          RETURNING cluster_id::text AS "clusterId", status
        `,
        [params.id, terminalStatuses]
      );
      const row = result.rows[0];
      if (!row) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Cancellable auto patch run not found." });
      }
      await client.query(
        `
          UPDATE parser_gap_clusters
          SET status = CASE
              WHEN (eligibility_json->>'eligible')::boolean THEN 'eligible'
              ELSE 'collecting'
            END,
            updated_at = now()
          WHERE id = $1
            AND status = 'patching'
        `,
        [row.clusterId]
      );
      await client.query("COMMIT");
      const run = await loadPatchRun(params.id);
      return { run };
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/auto-patch-runs/:id/approve-auto-merge", async (_request, reply) => {
    return reply.code(410).send({ error: "Parser changes are promoted automatically after local verification." });
  });
}
