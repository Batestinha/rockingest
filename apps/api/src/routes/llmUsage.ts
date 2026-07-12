import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";

const UsageQuerySchema = z.object({
  documentId: z.string().uuid().optional(),
  runId: z.string().uuid().optional(),
  limit: z.coerce.number().int().positive().max(200).default(50)
});

function usageWhere(query: { documentId?: string | undefined; runId?: string | undefined }): { where: string; params: unknown[] } {
  const clauses: string[] = [];
  const params: unknown[] = [];
  if (query.documentId) {
    params.push(query.documentId);
    clauses.push(`source_document_id = $${params.length}`);
  }
  if (query.runId) {
    params.push(query.runId);
    clauses.push(`ingestion_run_id = $${params.length}`);
  }
  return {
    where: clauses.length ? `WHERE ${clauses.join(" AND ")}` : "",
    params
  };
}

export async function registerLlmUsageRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/llm-usage/summary", async (request) => {
    const query = UsageQuerySchema.parse(request.query);
    const { where, params } = usageWhere(query);

    const summary = await pool.query(
      `
        SELECT
          count(*)::int AS "requestCount",
          COALESCE(sum(input_tokens), 0)::float AS "inputTokens",
          COALESCE(sum(cached_input_tokens), 0)::float AS "cachedInputTokens",
          COALESCE(sum(output_tokens), 0)::float AS "outputTokens",
          COALESCE(sum(reasoning_tokens), 0)::float AS "reasoningTokens",
          COALESCE(sum(total_tokens), 0)::float AS "totalTokens",
          min(created_at) AS "firstEventAt",
          max(created_at) AS "lastEventAt"
        FROM llm_usage_events
        ${where}
      `,
      params
    );

    const costs = await pool.query(
      `
        SELECT
          estimated_cost_currency AS currency,
          COALESCE(sum(estimated_cost_amount), 0)::float AS amount
        FROM llm_usage_events
        ${where}
        ${where ? "AND" : "WHERE"} estimated_cost_amount IS NOT NULL
          AND estimated_cost_currency IS NOT NULL
        GROUP BY estimated_cost_currency
        ORDER BY estimated_cost_currency ASC
      `,
      params
    );

    const byTask = await pool.query(
      `
        SELECT
          task,
          provider,
          model,
          estimated_cost_currency AS currency,
          count(*)::int AS "requestCount",
          COALESCE(sum(input_tokens), 0)::float AS "inputTokens",
          COALESCE(sum(cached_input_tokens), 0)::float AS "cachedInputTokens",
          COALESCE(sum(output_tokens), 0)::float AS "outputTokens",
          COALESCE(sum(reasoning_tokens), 0)::float AS "reasoningTokens",
          COALESCE(sum(total_tokens), 0)::float AS "totalTokens",
          COALESCE(sum(estimated_cost_amount), 0)::float AS "estimatedCostAmount"
        FROM llm_usage_events
        ${where}
        GROUP BY task, provider, model, estimated_cost_currency
        ORDER BY "estimatedCostAmount" DESC, "totalTokens" DESC, task ASC
      `,
      params
    );

    const recentParams = [...params, query.limit];
    const recent = await pool.query(
      `
        SELECT
          id,
          ingestion_run_id AS "ingestionRunId",
          source_document_id AS "sourceDocumentId",
          source_page_id AS "sourcePageId",
          extraction_artifact_id AS "extractionArtifactId",
          runtime_review_id AS "runtimeReviewId",
          provider,
          model,
          task,
          prompt_version AS "promptVersion",
          response_id AS "responseId",
          service_tier AS "serviceTier",
          input_tokens::float AS "inputTokens",
          cached_input_tokens::float AS "cachedInputTokens",
          output_tokens::float AS "outputTokens",
          reasoning_tokens::float AS "reasoningTokens",
          total_tokens::float AS "totalTokens",
          estimated_cost_amount::float AS "estimatedCostAmount",
          estimated_cost_currency AS "estimatedCostCurrency",
          created_at AS "createdAt"
        FROM llm_usage_events
        ${where}
        ORDER BY created_at DESC
        LIMIT $${recentParams.length}
      `,
      recentParams
    );

    return {
      summary: {
        ...summary.rows[0],
        estimatedCosts: costs.rows
      },
      byTask: byTask.rows,
      recentEvents: recent.rows
    };
  });
}
