import {
  CandidateEntityTypeSchema,
  CandidatePayloadSchema,
  type StructuredExtractionRequest
} from "@climbing-guide/core";
import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { createStructuredExtractor } from "../extraction/providers.js";
import { PromotionBlockedError, promoteCandidate } from "../promotion/candidates.js";
import { findOrCreateReviewer } from "../reviewers.js";
import { loadRuntimeSettings } from "../runtimeSettings.js";

const ReviewBodySchema = z.object({
  reviewerName: z.string().min(1).default("Local reviewer"),
  reviewerEmail: z.string().email().optional(),
  decision: z.enum(["approved", "edited", "rejected", "needs_more_context", "merged"]),
  editedPayload: z.unknown().optional(),
  notes: z.string().optional()
}).superRefine((body, context) => {
  if (body.decision === "edited" && body.editedPayload === undefined) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["editedPayload"],
      message: "editedPayload is required for edited review decisions"
    });
  }
});

const RepairBodySchema = z.object({
  includeImage: z.boolean().default(true),
  task: z.enum([
    "classify_page_regions",
    "extract_route_candidates",
    "extract_access_and_hazards",
    "extract_approach_and_parking",
    "match_topo_labels"
  ]).optional()
});

const candidateSelect = `
  SELECT
    c.id,
    c.ingestion_run_id AS "ingestionRunId",
    c.source_document_id AS "sourceDocumentId",
    c.source_page_id AS "sourcePageId",
    c.entity_type AS "entityType",
    c.display_name AS "displayName",
    c.raw_payload AS "rawPayload",
    c.normalized_payload AS "normalizedPayload",
    c.source_citations AS "sourceCitations",
    c.confidence::float AS confidence,
    c.review_state AS "reviewState",
    c.created_at AS "createdAt",
    c.updated_at AS "updatedAt",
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
      'textPreview', left(COALESCE(p.text_content, ''), 2000),
      'artifact', p.artifact,
      'renderedTables', COALESCE((
        SELECT json_agg(
          json_build_object(
            'id', rpt.id,
            'renderedTableKey', rpt.rendered_table_key,
            'extractorName', rpt.extractor_name,
            'extractorVersion', rpt.extractor_version,
            'orientationDegrees', rpt.orientation_degrees,
            'tableIndex', rpt.table_index,
            'boundingBox', rpt.bbox_json,
            'rows', rpt.rows_json,
            'payload', rpt.payload_json,
            'warnings', rpt.warnings,
            'confidence', rpt.confidence::float,
            'createdAt', rpt.created_at
          )
          ORDER BY rpt.table_index ASC
        )
        FROM rendered_page_tables rpt
        WHERE rpt.source_page_id = p.id
          AND rpt.ingestion_run_id = c.ingestion_run_id
      ), '[]'::json)
    ) END AS "sourcePage",
    COALESCE(
      json_agg(
        json_build_object(
          'id', rd.id,
          'decision', rd.decision,
          'editedPayload', rd.edited_payload,
          'notes', rd.notes,
          'createdAt', rd.created_at,
          'reviewer', CASE WHEN rv.id IS NULL THEN NULL ELSE json_build_object(
            'id', rv.id,
            'displayName', rv.display_name,
            'email', rv.email
          ) END
        )
        ORDER BY rd.created_at DESC
      ) FILTER (WHERE rd.id IS NOT NULL),
      '[]'::json
    ) AS "reviewDecisions"
  FROM candidate_entities c
  JOIN source_documents d ON d.id = c.source_document_id
  LEFT JOIN source_pages p ON p.id = c.source_page_id
  LEFT JOIN review_decisions rd ON rd.candidate_entity_id = c.id
  LEFT JOIN reviewers rv ON rv.id = rd.reviewer_id
`;

function candidateGroupBy(): string {
  return "GROUP BY c.id, d.id, p.id";
}

function inferRepairTask(entityType: string): StructuredExtractionRequest["task"] {
  switch (entityType) {
    case "approach":
    case "parking":
      return "extract_approach_and_parking";
    case "access_note":
    case "hazard_note":
      return "extract_access_and_hazards";
    case "topo_image":
      return "match_topo_labels";
    default:
      return "extract_route_candidates";
  }
}

function requireRow(rows: Record<string, unknown>[]): Record<string, unknown> {
  const row = rows[0];
  if (!row) {
    throw new Error("Expected database row was not returned.");
  }
  return row;
}

export async function registerCandidateRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/candidates", async (request) => {
    const QuerySchema = z.object({
      state: z.enum(["all", "pending", "approved", "edited", "rejected", "needs_more_context", "merged"]).default("pending"),
      type: CandidateEntityTypeSchema.optional(),
      extractionSource: z.enum(["all", "deterministic", "llm_assisted", "unknown"]).default("all"),
      documentId: z.string().uuid().optional(),
      q: z.string().trim().max(200).optional(),
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);

    const where: string[] = [];
    const params: unknown[] = [];
    if (query.state !== "all") {
      params.push(query.state);
      where.push(`c.review_state = $${params.length}`);
    }
    if (query.type) {
      params.push(query.type);
      where.push(`c.entity_type = $${params.length}`);
    }
    if (query.extractionSource !== "all") {
      params.push(query.extractionSource);
      where.push(`COALESCE(c.normalized_payload->>'extractionSource', 'unknown') = $${params.length}`);
    }
    if (query.documentId) {
      params.push(query.documentId);
      where.push(`c.source_document_id = $${params.length}`);
    }
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        c.id::text ILIKE $${params.length}
        OR c.display_name ILIKE $${params.length}
        OR c.entity_type::text ILIKE $${params.length}
        OR c.review_state ILIKE $${params.length}
        OR c.source_document_id::text ILIKE $${params.length}
        OR d.original_filename ILIKE $${params.length}
        OR COALESCE(c.normalized_payload->>'name', '') ILIKE $${params.length}
        OR COALESCE(c.raw_payload->>'name', '') ILIKE $${params.length}
      )`);
    }
    const countParams = [...params];
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM candidate_entities c
        JOIN source_documents d ON d.id = c.source_document_id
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
        ${candidateSelect}
        ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
        ${candidateGroupBy()}
        ORDER BY c.created_at ASC
        LIMIT ${limitParam}
        OFFSET ${offsetParam}
      `,
      params
    );

    return {
      candidates: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.get("/api/candidates/:id", async (request, reply) => {
    const ParamsSchema = z.object({ id: z.string().uuid() });
    const params = ParamsSchema.parse(request.params);
    const result = await pool.query(
      `
        ${candidateSelect}
        WHERE c.id = $1
        ${candidateGroupBy()}
      `,
      [params.id]
    );

    if (!result.rowCount) {
      return reply.code(404).send({ error: "Candidate not found." });
    }

    return { candidate: result.rows[0] };
  });

  app.post("/api/candidates/:id/review", async (request, reply) => {
    const ParamsSchema = z.object({ id: z.string().uuid() });
    const params = ParamsSchema.parse(request.params);
    const body = ReviewBodySchema.parse(request.body);
    if (["approved", "edited", "merged"].includes(body.decision)) {
      return reply.code(409).send({
        error: "Direct candidate promotion is disabled. Parser output is an untrusted claim; import a Codex candidate proposal and approve it in Final Stamp."
      });
    }
    const editedPayload = body.editedPayload === undefined ? null : CandidatePayloadSchema.parse(body.editedPayload);

    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const candidate = await client.query(
        `
          SELECT
            id,
            source_document_id AS "sourceDocumentId",
            source_page_id AS "sourcePageId",
            entity_type AS "entityType",
            raw_payload AS "rawPayload",
            source_citations AS "sourceCitations"
          FROM candidate_entities
          WHERE id = $1
          FOR UPDATE
        `,
        [params.id]
      );
      if (!candidate.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Candidate not found." });
      }
      const candidateRow = requireRow(candidate.rows);

      const reviewer = await findOrCreateReviewer(client, {
        reviewerName: body.reviewerName,
        ...(body.reviewerEmail ? { reviewerEmail: body.reviewerEmail } : {})
      });
      const reviewerId = reviewer.id as string;

      const promotion =
        body.decision === "approved" || body.decision === "edited"
          ? await promoteCandidate(client, {
              id: params.id,
              sourceDocumentId: candidateRow.sourceDocumentId as string,
              sourcePageId: (candidateRow.sourcePageId as string | null) ?? null,
              entityType: candidateRow.entityType as string,
              payload:
                body.decision === "edited"
                  ? CandidatePayloadSchema.parse(editedPayload)
                  : CandidatePayloadSchema.parse(candidateRow.rawPayload),
              sourceCitations: Array.isArray(candidateRow.sourceCitations) ? candidateRow.sourceCitations : []
            })
          : null;

      const decision = await client.query(
        `
          INSERT INTO review_decisions (
            candidate_entity_id,
            reviewer_id,
            decision,
            edited_payload,
            canonical_table,
            canonical_id,
            notes
          )
          VALUES ($1, $2, $3, $4, $5, $6, $7)
          RETURNING id, decision, created_at AS "createdAt"
        `,
        [
          params.id,
          reviewerId,
          body.decision,
          editedPayload,
          promotion?.canonicalTable ?? null,
          promotion?.canonicalId ?? null,
          body.notes ?? null
        ]
      );

      await client.query(
        `
          UPDATE candidate_entities
          SET review_state = $2, updated_at = now()
          WHERE id = $1
        `,
        [params.id, body.decision]
      );

      await client.query("COMMIT");
      return reply.code(201).send({ reviewer, decision: decision.rows[0], promotion });
    } catch (error) {
      await client.query("ROLLBACK");
      if (error instanceof PromotionBlockedError) {
        return reply.code(409).send({ error: error.message });
      }
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/candidates/:id/repair", async (request, reply) => {
    const ParamsSchema = z.object({ id: z.string().uuid() });
    const params = ParamsSchema.parse(request.params);
    const body = RepairBodySchema.parse(request.body ?? {});
    const candidate = await pool.query(
      `
        SELECT
          c.id,
          c.ingestion_run_id,
          c.source_document_id,
          c.source_page_id,
          c.entity_type,
          c.raw_payload,
          c.normalized_payload,
          c.source_citations,
          p.page_number,
          p.text_content,
          p.image_storage_path
        FROM candidate_entities c
        LEFT JOIN source_pages p ON p.id = c.source_page_id
        WHERE c.id = $1
      `,
      [params.id]
    );

    if (!candidate.rowCount) {
      return reply.code(404).send({ error: "Candidate not found." });
    }

    const row = candidate.rows[0];
    const runtimeSettings = await loadRuntimeSettings(pool);
    const extractor = createStructuredExtractor(runtimeSettings.llm);
    const result = await extractor.extract({
      task: body.task ?? inferRepairTask(row.entity_type as string),
      schemaVersion: "candidate-payload-v1",
      sourceDocumentId: row.source_document_id,
      sourcePageId: row.source_page_id ?? undefined,
      pageNumber: row.page_number ?? undefined,
      text: [
        "Candidate to repair or verify:",
        JSON.stringify(
          {
            entityType: row.entity_type,
            rawPayload: row.raw_payload,
            normalizedPayload: row.normalized_payload,
            sourceCitations: row.source_citations
          },
          null,
          2
        ),
        "",
        "Source page text:",
        row.text_content ?? ""
      ].join("\n"),
      imageStoragePath: body.includeImage ? row.image_storage_path ?? undefined : undefined
    });

    await pool.query(
      `
        INSERT INTO extraction_artifacts (
          ingestion_run_id,
          source_page_id,
          artifact_type,
          extractor_name,
          extractor_version,
          payload,
          confidence
        )
        VALUES ($1, $2, 'candidate_repair', $3, '0.1.0', $4, $5)
      `,
      [
        row.ingestion_run_id,
        row.source_page_id,
        `llm:${result.provider}`,
        result,
        result.confidence ?? null
      ]
    );

    return { result };
  });
}
