import {
  CandidatePayloadSchema,
  RuntimeReviewRequestSchema,
  StructuredExtractionRequestSchema,
  type CandidatePayload,
  type SourceCitation
} from "@topomare/rockingest-core";
import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { createStructuredExtractor } from "../extraction/providers.js";
import { createRuntimeReviewer } from "../extraction/runtimeReview.js";
import { requireInternalBearer } from "../internalAuthorization.js";
import { loadRuntimeSettings } from "../runtimeSettings.js";

const StoredPageExtractionBodySchema = z.object({
  task: z.enum([
    "extract_page_candidates",
    "classify_page_regions",
    "extract_route_candidates",
    "extract_access_and_hazards",
    "extract_approach_and_parking",
    "match_topo_labels"
  ]).default("extract_route_candidates"),
  includeImage: z.boolean().default(true),
  writeCandidates: z.boolean().default(false)
});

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

  for (const key of ["title", "description", "note", "sourceLabel"]) {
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
  const entityType = payload.entityType;
  const displayName = candidateDisplayName(payload) ?? "";
  const grade = fieldValue(payload, "grade");
  const citations = collectCitations(payload);
  const citationText = citations[0]?.sourceText ?? "";
  return [
    entityType,
    String(pageNumber ?? ""),
    normalizeFingerprintPart(displayName),
    normalizeFingerprintPart(grade, 24),
    normalizeFingerprintPart(citationText)
  ].join("|");
}

async function runStructuredExtraction(body: unknown) {
  const parsedBody = StructuredExtractionRequestSchema.parse(body);
  const runtimeSettings = await loadRuntimeSettings(pool);
  const extractor = createStructuredExtractor(runtimeSettings.llm);
  return extractor.extract(parsedBody);
}

async function runRuntimeReview(body: unknown) {
  const parsedBody = RuntimeReviewRequestSchema.parse(body);
  const runtimeSettings = await loadRuntimeSettings(pool);
  const reviewer = createRuntimeReviewer(runtimeSettings.llm);
  return reviewer.review(parsedBody);
}

function authorizeInternalMutation(
  request: FastifyRequest,
  reply: FastifyReply,
  token: string | undefined
): FastifyReply | null {
  if (!token) return reply.code(503).send({ error: "internal_mutation_disabled" });
  try {
    requireInternalBearer(request, token);
    return null;
  } catch {
    return reply.code(401).send({ error: "internal_authorization_failed" });
  }
}

export async function registerExtractionRoutes(
  app: FastifyInstance,
  internalMutationToken?: string
): Promise<void> {
  app.post("/api/extraction/preview", async (request) => {
    return runStructuredExtraction(request.body);
  });

  app.post("/api/internal/extraction/structured", async (request, reply) => {
    const denied = authorizeInternalMutation(request, reply, internalMutationToken);
    if (denied) return denied;
    return runStructuredExtraction(request.body);
  });

  app.post("/api/internal/extraction/runtime-review", async (request, reply) => {
    const denied = authorizeInternalMutation(request, reply, internalMutationToken);
    if (denied) return denied;
    return runRuntimeReview(request.body);
  });

  app.post("/api/source-pages/:id/extract", async (request, reply) => {
    const ParamsSchema = z.object({ id: z.string().uuid() });
    const params = ParamsSchema.parse(request.params);
    const body = StoredPageExtractionBodySchema.parse(request.body ?? {});
    const page = await pool.query(
      `
        SELECT
          p.id,
          p.source_document_id,
          p.page_number,
          p.text_content,
          p.image_storage_path,
          r.id AS ingestion_run_id
        FROM source_pages p
        JOIN ingestion_runs r ON r.id = p.ingestion_run_id
        WHERE p.id = $1
      `,
      [params.id]
    );

    if (!page.rowCount) {
      return reply.code(404).send({ error: "Source page not found." });
    }

    const row = page.rows[0];
    const runtimeSettings = await loadRuntimeSettings(pool);
    const extractor = createStructuredExtractor(runtimeSettings.llm);
    const result = await extractor.extract({
      task: body.task,
      schemaVersion: "candidate-payload-v1",
      sourceDocumentId: row.source_document_id,
      sourcePageId: row.id,
      pageNumber: row.page_number,
      text: row.text_content ?? undefined,
      imageStoragePath: body.includeImage ? row.image_storage_path ?? undefined : undefined
    });

    if (row.ingestion_run_id) {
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
          VALUES ($1, $2, 'llm_page_extraction', $3, '0.1.0', $4, $5)
        `,
        [
          row.ingestion_run_id,
          row.id,
          `llm:${result.provider}`,
          result,
          result.confidence ?? null
        ]
      );
    }

    const insertedCandidateIds: string[] = [];
    if (body.writeCandidates) {
      if (!row.ingestion_run_id) {
        return reply.code(400).send({ error: "Cannot write candidates without an ingestion run." });
      }

      for (const candidate of result.candidates) {
        const payload = CandidatePayloadSchema.parse(candidate);
        const citations = collectCitations(payload);
        const fingerprint = candidateFingerprint(payload, row.page_number);
        if (!citations.length) {
          citations.push({
            sourceDocumentId: row.source_document_id,
            sourcePageId: row.id,
            pageNumber: row.page_number,
            sourceText: row.text_content ? String(row.text_content).slice(0, 500) : undefined,
            confidence: result.confidence
          });
        }

        const inserted = await pool.query(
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
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            ON CONFLICT DO NOTHING
            RETURNING id
          `,
          [
            row.ingestion_run_id,
            row.source_document_id,
            row.id,
            payload.entityType,
            candidateDisplayName(payload),
            payload,
            {
              extractionSource: "llm_assisted",
              provider: result.provider,
              model: result.model,
              promptVersion: result.promptVersion,
              task: body.task,
              warnings: result.warnings,
              candidateFingerprint: fingerprint
            },
            citations,
            result.confidence ?? null
          ]
        );
        const existing = inserted.rows[0] ?? (
          await pool.query(
            `
              SELECT id
              FROM candidate_entities
              WHERE ingestion_run_id = $1
                AND normalized_payload->>'candidateFingerprint' = $2
              ORDER BY created_at ASC, id ASC
              LIMIT 1
            `,
            [row.ingestion_run_id, fingerprint]
          )
        ).rows[0];
        if (!existing) {
          throw new Error("Candidate insert was skipped without an existing fingerprint match.");
        }
        insertedCandidateIds.push(existing.id as string);
      }
    }

    return { result, insertedCandidateIds };
  });
}
