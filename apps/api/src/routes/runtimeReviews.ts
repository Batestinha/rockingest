import { CandidatePayloadSchema, type CandidatePayload, type SourceCitation } from "@topomare/rockingest-core";
import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { refreshParserGapClusters } from "./parserGaps.js";

const ParamsSchema = z.object({ id: z.string().uuid() });
const FindingParamsSchema = z.object({ id: z.string().uuid(), findingId: z.string().uuid() });
const FeedbackStatusBodySchema = z.object({ status: z.enum(["pending", "useful", "ignored", "implemented"]) });

type QueryClient = {
  query: (statement: string, values?: unknown[]) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

function fieldValue(payload: CandidatePayload, key: string): unknown {
  const field = (payload as Record<string, unknown>)[key];
  if (!field || typeof field !== "object") {
    return undefined;
  }
  return (field as { value?: unknown }).value;
}

function candidateDisplayName(payload: CandidatePayload): string | null {
  const named = fieldValue(payload, "name");
  if (typeof named === "string" && named.trim()) {
    return named.trim();
  }

  for (const key of ["title", "description", "note", "sourceLabel", "targetName"]) {
    const value = fieldValue(payload, key);
    if (typeof value === "string" && value.trim()) {
      return value.trim().slice(0, 120);
    }
  }

  return null;
}

function collectCitations(value: unknown, citations: SourceCitation[] = []): SourceCitation[] {
  if (!value || typeof value !== "object") {
    return citations;
  }

  const record = value as Record<string, unknown>;
  const citation = record.citation;
  if (citation && typeof citation === "object") {
    citations.push(citation as SourceCitation);
  }

  for (const child of Object.values(record)) {
    if (Array.isArray(child)) {
      for (const item of child) {
        collectCitations(item, citations);
      }
    } else {
      collectCitations(child, citations);
    }
  }

  return citations;
}

function normalizeFingerprintPart(value: unknown, maxLength = 80): string {
  return String(value ?? "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .replace(/[^a-z0-9+ ./_-]+/g, "")
    .trim()
    .slice(0, maxLength);
}

function candidateFingerprint(payload: CandidatePayload, pageNumber?: number | null): string {
  const displayName = candidateDisplayName(payload) ?? "";
  const grade = fieldValue(payload, "grade");
  const citations = collectCitations(payload);
  const citationText = citations[0]?.sourceText ?? "";
  const base = [
    payload.entityType,
    String(pageNumber ?? ""),
    normalizeFingerprintPart(displayName),
    normalizeFingerprintPart(grade, 24),
    normalizeFingerprintPart(citationText)
  ].join("|");
  const locator = citations[0]?.sourceLocator;
  if (locator && typeof locator.tableKey === "string" && locator.tableKey
      && typeof locator.rowIndex === "number" && Number.isInteger(locator.rowIndex)
      && locator.rowIndex >= 0) {
    return `${base}|table:${locator.tableKey}:${locator.rowIndex}`;
  }
  return base;
}

function nonEmptyRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length
    ? value as Record<string, unknown>
    : null;
}

async function maybeCompleteReview(client: QueryClient, reviewId: string): Promise<void> {
  await client.query(
    `
      UPDATE llm_runtime_reviews r
      SET status = 'reviewed', updated_at = now()
      WHERE r.id = $1
        AND r.status = 'pending'
        AND NOT EXISTS (
          SELECT 1 FROM llm_runtime_review_findings f WHERE f.review_id = r.id AND f.status = 'pending'
        )
        AND NOT EXISTS (
          SELECT 1 FROM deterministic_feedback_items d WHERE d.review_id = r.id AND d.status = 'pending'
        )
    `,
    [reviewId]
  );
}

async function refreshParserGapsAfterDecision(app: FastifyInstance): Promise<void> {
  try {
    await refreshParserGapClusters();
  } catch (error) {
    app.log.warn({ err: error }, "Could not refresh parser gap clusters after review decision");
  }
}

const reviewSelect = `
  SELECT
    r.id,
    r.ingestion_run_id AS "ingestionRunId",
    r.source_document_id AS "sourceDocumentId",
    r.source_page_id AS "sourcePageId",
    r.provider,
    r.model,
    r.prompt_version AS "promptVersion",
    r.deterministic_parser_version AS "deterministicParserVersion",
    r.status,
    r.summary_json AS summary,
    r.deterministic_candidate_count AS "deterministicCandidateCount",
    r.confidence::float AS confidence,
    r.warnings,
    r.created_at AS "createdAt",
    r.updated_at AS "updatedAt",
    json_build_object(
      'id', d.id,
      'originalFilename', d.original_filename,
      'mediaType', d.media_type,
      'status', d.status
    ) AS "sourceDocument",
    CASE WHEN p.id IS NULL THEN NULL ELSE json_build_object(
      'id', p.id,
      'pageNumber', p.page_number,
      'imageUrl', CASE WHEN p.image_storage_path IS NULL THEN NULL ELSE '/api/source-pages/' || p.id || '/image' END,
      'textPreview', left(COALESCE(p.text_content, ''), 2000)
    ) END AS "sourcePage",
    COUNT(DISTINCT f.id)::int AS "findingCount",
    COUNT(DISTINCT f.id) FILTER (WHERE f.status = 'pending')::int AS "pendingFindingCount",
    COUNT(DISTINCT fb.id)::int AS "feedbackCount",
    COUNT(DISTINCT fb.id) FILTER (WHERE fb.status = 'pending')::int AS "pendingFeedbackCount"
  FROM llm_runtime_reviews r
  JOIN source_documents d ON d.id = r.source_document_id
  LEFT JOIN source_pages p ON p.id = r.source_page_id
  LEFT JOIN llm_runtime_review_findings f ON f.review_id = r.id
  LEFT JOIN deterministic_feedback_items fb ON fb.review_id = r.id
`;

function reviewGroupBy(): string {
  return "GROUP BY r.id, d.id, p.id";
}

export async function registerRuntimeReviewRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/runtime-reviews", async (request) => {
    const QuerySchema = z.object({
      status: z.enum(["all", "pending", "reviewed", "failed"]).default("pending"),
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
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        r.id::text ILIKE $${params.length}
        OR r.provider ILIKE $${params.length}
        OR COALESCE(r.model, '') ILIKE $${params.length}
        OR r.prompt_version ILIKE $${params.length}
        OR r.deterministic_parser_version ILIKE $${params.length}
        OR d.original_filename ILIKE $${params.length}
        OR d.id::text ILIKE $${params.length}
        OR COALESCE(r.summary->>'overallAssessment', '') ILIKE $${params.length}
      )`);
    }
    const countParams = [...params];
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM llm_runtime_reviews r
        JOIN source_documents d ON d.id = r.source_document_id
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
        ${reviewSelect}
        ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
        ${reviewGroupBy()}
        ORDER BY r.created_at DESC
        LIMIT ${limitParam}
        OFFSET ${offsetParam}
      `,
      params
    );

    return {
      reviews: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.get("/api/runtime-reviews/:id", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const review = await pool.query(
      `
        ${reviewSelect}
        WHERE r.id = $1
        ${reviewGroupBy()}
      `,
      [params.id]
    );
    if (!review.rowCount) {
      return reply.code(404).send({ error: "Runtime review not found." });
    }

    const reviewRow = review.rows[0];
    const findings = await pool.query(
      `
        SELECT
          id,
          review_id AS "reviewId",
          severity,
          finding_type AS "findingType",
          entity_type AS "entityType",
          current_value_json AS "currentValue",
          suggested_value_json AS "suggestedValue",
          evidence_text AS "evidenceText",
          citation_json AS citation,
          reason,
          status,
          created_candidate_id AS "createdCandidateId",
          accepted_at AS "acceptedAt",
          rejected_at AS "rejectedAt",
          created_at AS "createdAt",
          updated_at AS "updatedAt"
        FROM llm_runtime_review_findings
        WHERE review_id = $1
        ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, created_at ASC
      `,
      [params.id]
    );
    const feedback = await pool.query(
      `
        SELECT
          id,
          review_id AS "reviewId",
          component,
          problem,
          suggested_rule AS "suggestedRule",
          evidence_text AS "evidenceText",
          severity,
          evidence_count AS "evidenceCount",
          status,
          created_at AS "createdAt",
          updated_at AS "updatedAt"
        FROM deterministic_feedback_items
        WHERE review_id = $1
        ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, created_at ASC
      `,
      [params.id]
    );
    const candidates = await pool.query(
      `
        SELECT
          c.id::text,
          c.entity_type AS "entityType",
          c.display_name AS "displayName",
          c.raw_payload AS "rawPayload",
          c.normalized_payload AS "normalizedPayload",
          c.source_citations AS "sourceCitations",
          c.confidence::float,
          c.review_state AS "reviewState",
          COALESCE(c.normalized_payload->>'extractionSource', 'deterministic') AS "extractionSource",
          COALESCE(
            c.normalized_payload->>'parserVersion',
            c.normalized_payload->>'extractor',
            c.raw_payload->>'parserVersion',
            c.raw_payload->>'extractor',
            $3
          ) AS "parserVersion",
          c.created_at AS "createdAt",
          c.updated_at AS "updatedAt"
        FROM candidate_entities c
        WHERE c.ingestion_run_id IS NOT DISTINCT FROM $1::uuid
          AND c.source_page_id IS NOT DISTINCT FROM $2::uuid
        ORDER BY c.created_at ASC
      `,
      [
        reviewRow.ingestionRunId ?? null,
        reviewRow.sourcePageId ?? null,
        reviewRow.deterministicParserVersion ?? "unknown"
      ]
    );
    const codexActions = await pool.query(
      `
        SELECT
          p.id::text,
          p.candidate_entity_id::text AS "candidateId",
          c.entity_type AS "entityType",
          c.display_name AS "candidateDisplayName",
          p.status,
          p.requested_decision AS "requestedDecision",
          p.applied_decision AS "appliedDecision",
          p.proposed_decision_json AS "proposedDecision",
          p.edited_payload AS "editedPayload",
          p.rationale,
          p.checked_citations AS "checkedCitations",
          p.risk_class AS "riskClass",
          p.requires_human AS "requiresHuman",
          p.confidence::float,
          p.safety_report_json AS "safetyReport",
          'Codex autonomous reviewer'::text AS "reviewerName",
          p.final_decision_id::text AS "finalDecisionId",
          p.refusal_action AS "refusalAction",
          p.refusal_prompt AS "refusalPrompt",
          p.created_at AS "createdAt",
          p.finalized_at AS "finalizedAt",
          CASE WHEN rd.id IS NULL THEN NULL ELSE json_build_object(
            'id', rd.id,
            'decision', rd.decision,
            'editedPayload', rd.edited_payload,
            'notes', rd.notes,
            'createdAt', rd.created_at
          ) END AS "finalDecision"
        FROM codex_candidate_decision_proposals p
        JOIN candidate_entities c ON c.id = p.candidate_entity_id
        LEFT JOIN review_decisions rd ON rd.id = p.final_decision_id
        WHERE c.ingestion_run_id IS NOT DISTINCT FROM $1::uuid
          AND c.source_page_id IS NOT DISTINCT FROM $2::uuid
        ORDER BY p.created_at ASC
      `,
      [reviewRow.ingestionRunId ?? null, reviewRow.sourcePageId ?? null]
    );

    return {
      review: reviewRow,
      findings: findings.rows,
      feedback: feedback.rows,
      pageExtraction: {
        candidates: candidates.rows
      },
      codexActions: codexActions.rows
    };
  });

  app.post("/api/runtime-reviews/:id/findings/:findingId/accept", async (request, reply) => {
    const params = FindingParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const rows = await client.query(
        `
          SELECT
            f.id,
            f.status,
            f.suggested_value_json AS "suggestedValue",
            f.citation_json AS citation,
            r.id AS "reviewId",
            r.ingestion_run_id AS "ingestionRunId",
            r.source_document_id AS "sourceDocumentId",
            r.source_page_id AS "sourcePageId",
            r.provider,
            r.model,
            r.prompt_version AS "promptVersion",
            p.page_number AS "pageNumber",
            p.text_content AS "textContent"
          FROM llm_runtime_review_findings f
          JOIN llm_runtime_reviews r ON r.id = f.review_id
          LEFT JOIN source_pages p ON p.id = r.source_page_id
          WHERE r.id = $1 AND f.id = $2
          FOR UPDATE OF f
        `,
        [params.id, params.findingId]
      );
      const row = rows.rows[0];
      if (!row) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Runtime review finding not found." });
      }

      let createdCandidateId: string | null = null;
      const suggestedValue = nonEmptyRecord(row.suggestedValue);
      if (suggestedValue) {
        const payload = CandidatePayloadSchema.parse(suggestedValue);
        const fingerprint = candidateFingerprint(payload, row.pageNumber as number | undefined);
        const citations = collectCitations(payload);
        const findingCitation = nonEmptyRecord(row.citation);
        if (findingCitation) {
          citations.push(findingCitation as SourceCitation);
        }
        if (!citations.length) {
          citations.push({
            sourceDocumentId: row.sourceDocumentId as string,
            sourcePageId: row.sourcePageId as string | undefined,
            pageNumber: row.pageNumber as number | undefined,
            sourceText: typeof row.textContent === "string" ? row.textContent.slice(0, 500) : undefined
          });
        }

        const inserted = await client.query(
          `
            INSERT INTO candidate_entities (
              ingestion_run_id,
              source_document_id,
              source_page_id,
              entity_type,
              display_name,
              raw_payload,
              normalized_payload,
              source_citations,
              confidence
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NULL)
            ON CONFLICT DO NOTHING
            RETURNING id
          `,
          [
            row.ingestionRunId,
            row.sourceDocumentId,
            row.sourcePageId,
            payload.entityType,
            candidateDisplayName(payload),
            payload,
            {
              extractionSource: "llm_review_suggestion",
              runtimeReviewId: row.reviewId,
              runtimeReviewFindingId: row.id,
              provider: row.provider,
              model: row.model,
              promptVersion: row.promptVersion,
              candidateFingerprint: fingerprint
            },
            citations
          ]
        );
        const existingCandidate = inserted.rows[0] ?? (
          await client.query(
            `
              SELECT id
              FROM candidate_entities
              WHERE ingestion_run_id = $1
                AND normalized_payload->>'candidateFingerprint' = $2
              ORDER BY created_at ASC, id ASC
              LIMIT 1
            `,
            [row.ingestionRunId, fingerprint]
          )
        ).rows[0];
        if (!existingCandidate) {
          throw new Error("Candidate insert was skipped without an existing fingerprint match.");
        }
        createdCandidateId = existingCandidate.id as string;
      }

      await client.query(
        `
          UPDATE llm_runtime_review_findings
          SET status = 'accepted', accepted_at = now(), rejected_at = NULL, created_candidate_id = $3, updated_at = now()
          WHERE review_id = $1 AND id = $2
        `,
        [params.id, params.findingId, createdCandidateId]
      );
      await maybeCompleteReview(client, params.id);
      await client.query("COMMIT");
      await refreshParserGapsAfterDecision(app);
      return { ok: true, createdCandidateId };
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/runtime-reviews/:id/findings/:findingId/reject", async (request, reply) => {
    const params = FindingParamsSchema.parse(request.params);
    const result = await pool.query(
      `
        UPDATE llm_runtime_review_findings
        SET status = 'rejected', rejected_at = now(), accepted_at = NULL, updated_at = now()
        WHERE review_id = $1 AND id = $2
        RETURNING review_id
      `,
      [params.id, params.findingId]
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Runtime review finding not found." });
    }
    await maybeCompleteReview(pool, params.id);
    await refreshParserGapsAfterDecision(app);
    return { ok: true };
  });

  app.post("/api/deterministic-feedback/:id/status", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const body = FeedbackStatusBodySchema.parse(request.body ?? {});
    const result = await pool.query(
      `
        UPDATE deterministic_feedback_items
        SET status = $2, updated_at = now()
        WHERE id = $1
        RETURNING review_id AS "reviewId"
      `,
      [params.id, body.status]
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Deterministic feedback item not found." });
    }
    const reviewId = result.rows[0]?.reviewId;
    if (typeof reviewId === "string") {
      await maybeCompleteReview(pool, reviewId);
    }
    await refreshParserGapsAfterDecision(app);
    return { ok: true };
  });
}
