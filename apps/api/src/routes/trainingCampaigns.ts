import type { FastifyInstance } from "fastify";
import type { QueryResult } from "pg";
import { z } from "zod";
import { pool } from "../db.js";
import { loadRuntimeSettings } from "../runtimeSettings.js";
import { refreshParserGapClusters } from "./parserGaps.js";

const ParamsSchema = z.object({ id: z.string().uuid() });

const CreateCampaignBodySchema = z.object({
  name: z.string().trim().min(1).max(160),
  sourceDocumentIds: z.array(z.string().uuid()).min(1).max(100),
  maxIterations: z.coerce.number().int().positive().max(50).default(5),
  acceptanceCriteria: z.record(z.string(), z.unknown()).default({})
});

const criticalFindingTypes = ["missing_candidate", "wrong_candidate", "normalization_error", "citation_error"];
const routeEntityTypes = ["sport_route", "boulder_problem", "multipitch_route", "pitch"];

type QueryClient = {
  query: <T extends Record<string, unknown> = Record<string, unknown>>(
    statement: string,
    values?: unknown[]
  ) => Promise<QueryResult<T>>;
};

export interface CampaignAcceptanceCriteria {
  requireAllPagesReviewed: boolean;
  maxReviewFailures: number;
  maxHighFindings: number;
  maxMediumCriticalFindings: number;
  maxDuplicateCandidateRate: number;
  requireRouteCandidatesOnRouteTablePages: boolean;
}

export interface DocumentAcceptanceInput {
  pagesTotal: number;
  pagesReviewed: number;
  reviewFailures: number;
  highFindings: number;
  mediumCriticalFindings: number;
  totalCandidateCount: number;
  duplicateCandidateCount: number;
  routeTablePagesWithoutRoutes: number;
}

export interface DocumentAcceptanceResult {
  passed: boolean;
  duplicateCandidateRate: number;
  blockers: string[];
}

export const defaultAcceptanceCriteria: CampaignAcceptanceCriteria = {
  requireAllPagesReviewed: true,
  maxReviewFailures: 0,
  maxHighFindings: 0,
  maxMediumCriticalFindings: 0,
  maxDuplicateCandidateRate: 0.05,
  requireRouteCandidatesOnRouteTablePages: true
};

function nonnegativeInteger(value: unknown, fallback: number): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? Math.trunc(parsed) : fallback;
}

function nonnegativeNumber(value: unknown, fallback: number): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

function booleanSetting(value: unknown, fallback: boolean): boolean {
  if (typeof value === "boolean") {
    return value;
  }
  if (typeof value === "string") {
    return ["1", "true", "yes", "on"].includes(value.toLowerCase());
  }
  return fallback;
}

export function normalizeAcceptanceCriteria(value: unknown): CampaignAcceptanceCriteria {
  const record = value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
  return {
    requireAllPagesReviewed: booleanSetting(record.requireAllPagesReviewed, defaultAcceptanceCriteria.requireAllPagesReviewed),
    maxReviewFailures: nonnegativeInteger(record.maxReviewFailures, defaultAcceptanceCriteria.maxReviewFailures),
    maxHighFindings: nonnegativeInteger(record.maxHighFindings, defaultAcceptanceCriteria.maxHighFindings),
    maxMediumCriticalFindings: nonnegativeInteger(
      record.maxMediumCriticalFindings,
      defaultAcceptanceCriteria.maxMediumCriticalFindings
    ),
    maxDuplicateCandidateRate: nonnegativeNumber(
      record.maxDuplicateCandidateRate,
      defaultAcceptanceCriteria.maxDuplicateCandidateRate
    ),
    requireRouteCandidatesOnRouteTablePages: booleanSetting(
      record.requireRouteCandidatesOnRouteTablePages,
      defaultAcceptanceCriteria.requireRouteCandidatesOnRouteTablePages
    )
  };
}

export function evaluateDocumentAcceptance(
  input: DocumentAcceptanceInput,
  criteria: CampaignAcceptanceCriteria = defaultAcceptanceCriteria
): DocumentAcceptanceResult {
  const blockers: string[] = [];
  const duplicateCandidateRate = input.totalCandidateCount > 0
    ? input.duplicateCandidateCount / input.totalCandidateCount
    : 0;

  if (input.pagesTotal <= 0) {
    blockers.push("document produced no pages");
  }
  if (criteria.requireAllPagesReviewed && input.pagesReviewed < input.pagesTotal) {
    blockers.push(`${input.pagesTotal - input.pagesReviewed} page(s) missing LLM runtime review`);
  }
  if (input.reviewFailures > criteria.maxReviewFailures) {
    blockers.push(`${input.reviewFailures} runtime review failure(s)`);
  }
  if (input.highFindings > criteria.maxHighFindings) {
    blockers.push(`${input.highFindings} high-severity finding(s)`);
  }
  if (input.mediumCriticalFindings > criteria.maxMediumCriticalFindings) {
    blockers.push(`${input.mediumCriticalFindings} medium critical finding(s)`);
  }
  if (duplicateCandidateRate > criteria.maxDuplicateCandidateRate) {
    blockers.push(`duplicate candidate rate ${duplicateCandidateRate.toFixed(3)} exceeds ${criteria.maxDuplicateCandidateRate}`);
  }
  if (criteria.requireRouteCandidatesOnRouteTablePages && input.routeTablePagesWithoutRoutes > 0) {
    blockers.push(`${input.routeTablePagesWithoutRoutes} route-table page(s) with no route candidates`);
  }

  return {
    passed: blockers.length === 0,
    duplicateCandidateRate,
    blockers
  };
}

async function queueIngestionRun(client: QueryClient, documentId: string, llmProvider: string): Promise<Record<string, unknown>> {
  const run = await client.query(
    `
      INSERT INTO ingestion_runs (source_document_id, status, parser_plan)
      VALUES ($1, 'queued', $2)
      RETURNING id::text, status, created_at AS "createdAt"
    `,
    [
      documentId,
      {
        strategy: "auto",
        candidates: ["docling", "pdfplumber", "ocrmypdf", "tesseract", "paddleocr"],
        llmProvider
      }
    ]
  );
  const row = run.rows[0];
  if (!row) {
    throw new Error("Could not queue ingestion run.");
  }
  return row;
}

async function loadCampaignDetails(client: QueryClient, campaignId: string): Promise<Record<string, unknown> | null> {
  const campaign = await client.query(
    `
      SELECT
        id::text,
        name,
        status,
        max_iterations AS "maxIterations",
        acceptance_criteria_json AS "acceptanceCriteria",
        current_iteration_id::text AS "currentIterationId",
        created_at AS "createdAt",
        updated_at AS "updatedAt"
      FROM training_campaigns
      WHERE id = $1
    `,
    [campaignId]
  );
  const row = campaign.rows[0];
  if (!row) {
    return null;
  }

  const documents = await client.query(
    `
      SELECT
        cd.source_document_id::text AS "sourceDocumentId",
        cd.status,
        cd.latest_ingestion_run_id::text AS "latestIngestionRunId",
        cd.latest_metrics_json AS "latestMetrics",
        cd.created_at AS "createdAt",
        cd.updated_at AS "updatedAt",
        d.original_filename AS "originalFilename",
        d.media_type AS "mediaType",
        d.status AS "documentStatus"
      FROM training_campaign_documents cd
      JOIN source_documents d ON d.id = cd.source_document_id
      WHERE cd.campaign_id = $1
      ORDER BY d.original_filename ASC
    `,
    [campaignId]
  );

  const iterations = await client.query(
    `
      SELECT
        id::text,
        campaign_id::text AS "campaignId",
        iteration_number AS "iterationNumber",
        status,
        parser_version AS "parserVersion",
        started_at AS "startedAt",
        completed_at AS "completedAt",
        summary_json AS summary,
        created_at AS "createdAt",
        updated_at AS "updatedAt"
      FROM training_campaign_iterations
      WHERE campaign_id = $1
      ORDER BY iteration_number DESC
    `,
    [campaignId]
  );

  const metrics = await client.query(
    `
      SELECT
        m.id::text,
        m.campaign_id::text AS "campaignId",
        m.iteration_id::text AS "iterationId",
        m.source_document_id::text AS "sourceDocumentId",
        m.ingestion_run_id::text AS "ingestionRunId",
        m.status,
        m.pages_total AS "pagesTotal",
        m.pages_reviewed AS "pagesReviewed",
        m.review_failures AS "reviewFailures",
        m.high_findings AS "highFindings",
        m.medium_critical_findings AS "mediumCriticalFindings",
        m.total_candidate_count AS "totalCandidateCount",
        m.route_candidate_count AS "routeCandidateCount",
        m.duplicate_candidate_count AS "duplicateCandidateCount",
        m.route_table_pages_without_routes AS "routeTablePagesWithoutRoutes",
        m.passed,
        m.metrics_json AS metrics,
        m.created_at AS "createdAt",
        m.updated_at AS "updatedAt",
        d.original_filename AS "originalFilename"
      FROM training_campaign_metrics m
      JOIN source_documents d ON d.id = m.source_document_id
      WHERE m.campaign_id = $1
      ORDER BY m.created_at DESC
      LIMIT 300
    `,
    [campaignId]
  );

  return { ...row, documents: documents.rows, iterations: iterations.rows, metrics: metrics.rows };
}

async function collectCompletedRunMetrics(
  client: QueryClient,
  documentId: string,
  ingestionRunId: string,
  criteria: CampaignAcceptanceCriteria
): Promise<Record<string, unknown>> {
  const pages = await client.query(
    "SELECT COUNT(*)::int AS count FROM source_pages WHERE source_document_id = $1",
    [documentId]
  );
  const reviews = await client.query(
    `
      SELECT
        COUNT(DISTINCT source_page_id) FILTER (WHERE status = 'reviewed')::int AS "pagesReviewed",
        COUNT(*) FILTER (WHERE status = 'failed')::int AS "reviewFailures"
      FROM llm_runtime_reviews
      WHERE ingestion_run_id = $1
    `,
    [ingestionRunId]
  );
  const findings = await client.query(
    `
      SELECT
        COUNT(*) FILTER (WHERE f.severity = 'high' AND f.status <> 'rejected')::int AS "highFindings",
        COUNT(*) FILTER (
          WHERE f.severity = 'medium'
            AND f.finding_type = ANY($2)
            AND f.status <> 'rejected'
        )::int AS "mediumCriticalFindings"
      FROM llm_runtime_review_findings f
      JOIN llm_runtime_reviews r ON r.id = f.review_id
      WHERE r.ingestion_run_id = $1
    `,
    [ingestionRunId, criticalFindingTypes]
  );
  const candidates = await client.query(
    `
      SELECT
        COUNT(*)::int AS "totalCandidateCount",
        COUNT(*) FILTER (WHERE entity_type = ANY($2))::int AS "routeCandidateCount"
      FROM candidate_entities
      WHERE ingestion_run_id = $1
    `,
    [ingestionRunId, routeEntityTypes]
  );
  const duplicates = await client.query(
    `
      SELECT COALESCE(SUM(duplicate_count - 1), 0)::int AS count
      FROM (
        SELECT COUNT(*)::int AS duplicate_count
        FROM candidate_entities
        WHERE ingestion_run_id = $1
        GROUP BY
          entity_type,
          source_page_id,
          lower(COALESCE(display_name, '')),
          COALESCE(raw_payload->'grade'->>'value', '')
        HAVING COUNT(*) > 1
      ) grouped_duplicates
    `,
    [ingestionRunId]
  );
  const emptyRouteTables = await client.query(
    `
      WITH route_table_pages AS (
        SELECT id
        FROM source_pages
        WHERE source_document_id = $1
          AND text_content ~* '(nome\\s+grau|emon.*uarg|cotação|cotacao|n[ºo._ ]*da[ _]*via|sector\\s+[0-9]+|setor\\s+[0-9]+|tecto do cavalo)'
      )
      SELECT COUNT(*)::int AS count
      FROM route_table_pages p
      WHERE NOT EXISTS (
        SELECT 1
        FROM candidate_entities c
        WHERE c.ingestion_run_id = $2
          AND c.source_page_id = p.id
          AND c.entity_type = ANY($3)
      )
    `,
    [documentId, ingestionRunId, routeEntityTypes]
  );

  const input: DocumentAcceptanceInput = {
    pagesTotal: Number(pages.rows[0]?.count ?? 0),
    pagesReviewed: Number(reviews.rows[0]?.pagesReviewed ?? 0),
    reviewFailures: Number(reviews.rows[0]?.reviewFailures ?? 0),
    highFindings: Number(findings.rows[0]?.highFindings ?? 0),
    mediumCriticalFindings: Number(findings.rows[0]?.mediumCriticalFindings ?? 0),
    totalCandidateCount: Number(candidates.rows[0]?.totalCandidateCount ?? 0),
    duplicateCandidateCount: Number(duplicates.rows[0]?.count ?? 0),
    routeTablePagesWithoutRoutes: Number(emptyRouteTables.rows[0]?.count ?? 0)
  };
  const result = evaluateDocumentAcceptance(input, criteria);

  return {
    ...input,
    routeCandidateCount: Number(candidates.rows[0]?.routeCandidateCount ?? 0),
    passed: result.passed,
    duplicateCandidateRate: result.duplicateCandidateRate,
    blockers: result.blockers,
    criteria
  };
}

async function upsertMetric(
  client: QueryClient,
  campaignId: string,
  iterationId: string,
  documentId: string,
  ingestionRunId: string | null,
  status: string,
  metrics: Record<string, unknown>
): Promise<void> {
  await client.query(
    `
      INSERT INTO training_campaign_metrics (
        campaign_id,
        iteration_id,
        source_document_id,
        ingestion_run_id,
        status,
        pages_total,
        pages_reviewed,
        review_failures,
        high_findings,
        medium_critical_findings,
        total_candidate_count,
        route_candidate_count,
        duplicate_candidate_count,
        route_table_pages_without_routes,
        passed,
        metrics_json
      )
      VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16::jsonb)
      ON CONFLICT (iteration_id, source_document_id) DO UPDATE
      SET
        ingestion_run_id = EXCLUDED.ingestion_run_id,
        status = EXCLUDED.status,
        pages_total = EXCLUDED.pages_total,
        pages_reviewed = EXCLUDED.pages_reviewed,
        review_failures = EXCLUDED.review_failures,
        high_findings = EXCLUDED.high_findings,
        medium_critical_findings = EXCLUDED.medium_critical_findings,
        total_candidate_count = EXCLUDED.total_candidate_count,
        route_candidate_count = EXCLUDED.route_candidate_count,
        duplicate_candidate_count = EXCLUDED.duplicate_candidate_count,
        route_table_pages_without_routes = EXCLUDED.route_table_pages_without_routes,
        passed = EXCLUDED.passed,
        metrics_json = EXCLUDED.metrics_json,
        updated_at = now()
    `,
    [
      campaignId,
      iterationId,
      documentId,
      ingestionRunId,
      status,
      metrics.pagesTotal ?? 0,
      metrics.pagesReviewed ?? 0,
      metrics.reviewFailures ?? 0,
      metrics.highFindings ?? 0,
      metrics.mediumCriticalFindings ?? 0,
      metrics.totalCandidateCount ?? 0,
      metrics.routeCandidateCount ?? 0,
      metrics.duplicateCandidateCount ?? 0,
      metrics.routeTablePagesWithoutRoutes ?? 0,
      metrics.passed === true,
      JSON.stringify(metrics)
    ]
  );
}

async function evaluateCurrentIteration(client: QueryClient, campaignId: string): Promise<Record<string, unknown>> {
  const campaign = await client.query(
    `
      SELECT id::text, current_iteration_id::text AS "currentIterationId", acceptance_criteria_json AS "acceptanceCriteria"
      FROM training_campaigns
      WHERE id = $1
      FOR UPDATE
    `,
    [campaignId]
  );
  const campaignRow = campaign.rows[0];
  if (!campaignRow?.currentIterationId) {
    throw new Error("Campaign does not have a current iteration.");
  }
  const criteria = normalizeAcceptanceCriteria(campaignRow.acceptanceCriteria);
  const docs = await client.query(
    `
      SELECT
        cd.source_document_id::text AS "sourceDocumentId",
        cd.latest_ingestion_run_id::text AS "latestIngestionRunId",
        r.status AS "runStatus"
      FROM training_campaign_documents cd
      LEFT JOIN ingestion_runs r ON r.id = cd.latest_ingestion_run_id
      WHERE cd.campaign_id = $1
      ORDER BY cd.created_at ASC
    `,
    [campaignId]
  );

  const summary = {
    documentCount: docs.rows.length,
    passedDocuments: 0,
    failedDocuments: 0,
    processingDocuments: 0,
    blockedDocuments: 0,
    blockers: [] as string[]
  };

  for (const doc of docs.rows) {
    const documentId = String(doc.sourceDocumentId);
    const runId = doc.latestIngestionRunId ? String(doc.latestIngestionRunId) : null;
    const runStatus = String(doc.runStatus ?? "missing");
    if (!runId || runStatus === "queued" || runStatus === "processing") {
      const status = runStatus === "processing" ? "processing" : "queued";
      summary.processingDocuments += 1;
      await upsertMetric(client, campaignId, String(campaignRow.currentIterationId), documentId, runId, status, {
        passed: false,
        blockers: [runId ? `ingestion run ${runStatus}` : "ingestion run missing"]
      });
      await client.query(
        "UPDATE training_campaign_documents SET status = $3, updated_at = now() WHERE campaign_id = $1 AND source_document_id = $2",
        [campaignId, documentId, status]
      );
      continue;
    }
    if (runStatus !== "completed") {
      summary.blockedDocuments += 1;
      await upsertMetric(client, campaignId, String(campaignRow.currentIterationId), documentId, runId, "blocked", {
        passed: false,
        blockers: [`ingestion run ${runStatus}`]
      });
      await client.query(
        "UPDATE training_campaign_documents SET status = 'blocked', updated_at = now() WHERE campaign_id = $1 AND source_document_id = $2",
        [campaignId, documentId]
      );
      continue;
    }

    const metrics = await collectCompletedRunMetrics(client, documentId, runId, criteria);
    const status = metrics.passed ? "passed" : "failed";
    if (metrics.passed) {
      summary.passedDocuments += 1;
    } else {
      summary.failedDocuments += 1;
      summary.blockers.push(`${documentId}: ${(metrics.blockers as string[]).join("; ")}`);
    }
    await upsertMetric(client, campaignId, String(campaignRow.currentIterationId), documentId, runId, status, metrics);
    await client.query(
      `
        UPDATE training_campaign_documents
        SET status = $3,
            latest_metrics_json = $4::jsonb,
            updated_at = now()
        WHERE campaign_id = $1 AND source_document_id = $2
      `,
      [campaignId, documentId, status, JSON.stringify(metrics)]
    );
  }

  const iterationStatus = summary.processingDocuments > 0
    ? "processing"
    : summary.blockedDocuments > 0
    ? "blocked"
    : summary.failedDocuments > 0
    ? "failed"
    : "passed";
  const campaignStatus = iterationStatus === "passed" ? "passed" : iterationStatus === "blocked" ? "blocked" : "running";

  await client.query(
    `
      UPDATE training_campaign_iterations
      SET status = $2,
          completed_at = CASE WHEN $2 IN ('passed', 'failed', 'blocked') THEN now() ELSE completed_at END,
          summary_json = $3::jsonb,
          updated_at = now()
      WHERE id = $1
    `,
    [campaignRow.currentIterationId, iterationStatus, JSON.stringify(summary)]
  );
  await client.query(
    "UPDATE training_campaigns SET status = $2, updated_at = now() WHERE id = $1",
    [campaignId, campaignStatus]
  );
  if (iterationStatus === "failed" || iterationStatus === "blocked") {
    await refreshParserGapClusters(client);
  }
  return summary;
}

export async function registerTrainingCampaignRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/training-campaigns", async () => {
    const result = await pool.query(
      `
        SELECT
          c.id::text,
          c.name,
          c.status,
          c.max_iterations AS "maxIterations",
          c.acceptance_criteria_json AS "acceptanceCriteria",
          c.current_iteration_id::text AS "currentIterationId",
          c.created_at AS "createdAt",
          c.updated_at AS "updatedAt",
          COUNT(cd.source_document_id)::int AS "documentCount"
        FROM training_campaigns c
        LEFT JOIN training_campaign_documents cd ON cd.campaign_id = c.id
        GROUP BY c.id
        ORDER BY c.updated_at DESC
      `
    );
    return { campaigns: result.rows };
  });

  app.post("/api/training-campaigns", async (request, reply) => {
    const body = CreateCampaignBodySchema.parse(request.body);
    const criteria = normalizeAcceptanceCriteria(body.acceptanceCriteria);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const documents = await client.query(
        "SELECT id::text FROM source_documents WHERE id = ANY($1::uuid[])",
        [body.sourceDocumentIds]
      );
      const foundIds = new Set(documents.rows.map((row) => String(row.id)));
      const missing = body.sourceDocumentIds.filter((id) => !foundIds.has(id));
      if (missing.length) {
        await client.query("ROLLBACK");
        return reply.code(400).send({ error: "One or more source documents do not exist.", missingSourceDocumentIds: missing });
      }

      const campaign = await client.query(
        `
          INSERT INTO training_campaigns (name, max_iterations, acceptance_criteria_json)
          VALUES ($1, $2, $3::jsonb)
          RETURNING id::text
        `,
        [body.name, body.maxIterations, JSON.stringify(criteria)]
      );
      const campaignId = String(campaign.rows[0]?.id);
      for (const sourceDocumentId of body.sourceDocumentIds) {
        await client.query(
          "INSERT INTO training_campaign_documents (campaign_id, source_document_id) VALUES ($1, $2)",
          [campaignId, sourceDocumentId]
        );
      }
      const detail = await loadCampaignDetails(client, campaignId);
      await client.query("COMMIT");
      return reply.code(201).send({ campaign: detail });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.get("/api/training-campaigns/:id", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const detail = await loadCampaignDetails(pool, params.id);
    if (!detail) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    return { campaign: detail };
  });

  app.post("/api/training-campaigns/:id/run-iteration", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const campaign = await client.query(
        `
          SELECT id::text, status, max_iterations AS "maxIterations"
          FROM training_campaigns
          WHERE id = $1
          FOR UPDATE
        `,
        [params.id]
      );
      const campaignRow = campaign.rows[0];
      if (!campaignRow) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Training campaign not found." });
      }
      const active = await client.query(
        `
          SELECT id::text, status
          FROM training_campaign_iterations
          WHERE campaign_id = $1 AND status IN ('queued', 'processing')
          ORDER BY iteration_number DESC
          LIMIT 1
        `,
        [params.id]
      );
      if (active.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Campaign already has an active iteration.", iteration: active.rows[0] });
      }
      const iterationCount = await client.query(
        "SELECT COUNT(*)::int AS count FROM training_campaign_iterations WHERE campaign_id = $1",
        [params.id]
      );
      const nextIteration = Number(iterationCount.rows[0]?.count ?? 0) + 1;
      if (nextIteration > Number(campaignRow.maxIterations)) {
        await client.query("ROLLBACK");
        return reply.code(409).send({ error: "Campaign has reached maxIterations." });
      }

      const iteration = await client.query(
        `
          INSERT INTO training_campaign_iterations (campaign_id, iteration_number, status)
          VALUES ($1, $2, 'queued')
          RETURNING id::text
        `,
        [params.id, nextIteration]
      );
      const iterationId = String(iteration.rows[0]?.id);
      const runtimeSettings = await loadRuntimeSettings(client);
      const docs = await client.query(
        "SELECT source_document_id::text AS id FROM training_campaign_documents WHERE campaign_id = $1 ORDER BY created_at ASC",
        [params.id]
      );

      for (const doc of docs.rows) {
        const documentId = String(doc.id);
        const activeRun = await client.query(
          `
            SELECT id::text, status
            FROM ingestion_runs
            WHERE source_document_id = $1
              AND status IN ('queued', 'processing')
            ORDER BY created_at DESC
            LIMIT 1
          `,
          [documentId]
        );
        const run = activeRun.rows[0] ?? await queueIngestionRun(client, documentId, runtimeSettings.llm.provider);
        const status = String(run.status) === "processing" ? "processing" : "queued";
        await client.query("UPDATE source_documents SET status = $2, updated_at = now() WHERE id = $1", [documentId, status]);
        await client.query(
          `
            UPDATE training_campaign_documents
            SET status = $3,
                latest_ingestion_run_id = $4,
                updated_at = now()
            WHERE campaign_id = $1 AND source_document_id = $2
          `,
          [params.id, documentId, status, run.id]
        );
        await upsertMetric(client, params.id, iterationId, documentId, String(run.id), status, {
          passed: false,
          blockers: [`ingestion run ${status}`]
        });
      }

      await client.query(
        `
          UPDATE training_campaigns
          SET status = 'running', current_iteration_id = $2, updated_at = now()
          WHERE id = $1
        `,
        [params.id, iterationId]
      );
      const detail = await loadCampaignDetails(client, params.id);
      await client.query("COMMIT");
      return reply.code(201).send({ campaign: detail });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/training-campaigns/:id/evaluate", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const exists = await client.query("SELECT id FROM training_campaigns WHERE id = $1", [params.id]);
      if (!exists.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Training campaign not found." });
      }
      const summary = await evaluateCurrentIteration(client, params.id);
      const detail = await loadCampaignDetails(client, params.id);
      await client.query("COMMIT");
      return { campaign: detail, summary };
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });
}
