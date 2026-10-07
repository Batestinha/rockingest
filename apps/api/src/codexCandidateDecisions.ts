import { CandidatePayloadSchema, type CandidatePayload } from "@topomare/rockingest-core";
import { z } from "zod";
import { findOrCreateReviewer, type QueryClient } from "./reviewers.js";
import { RETRIABLE_INVALID_EDIT_SQL } from "./codexCandidateReviewQueue.js";

const CodexReviewDecisionSchema = z.enum(["approved", "edited", "rejected", "needs_more_context"]);
const CodexRiskClassSchema = z.enum(["low", "medium", "high"]);
export const CODEX_AUTONOMOUS_REVIEWER_NAME = "Codex autonomous reviewer";

export const CodexCandidateDecisionSchema = z.object({
  candidateId: z.string().uuid(),
  decision: CodexReviewDecisionSchema,
  editedPayload: z.unknown().optional(),
  rationale: z.string().min(1).max(4000),
  checkedCitations: z.boolean().default(false),
  riskClass: CodexRiskClassSchema.default("medium"),
  requiresHuman: z.boolean().default(false),
  confidence: z.number().min(0).max(1).optional()
}).superRefine((decision, context) => {
  if (decision.decision === "edited" && decision.editedPayload === undefined) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["editedPayload"],
      message: "editedPayload is required for edited Codex decisions."
    });
  }
});

export const CodexCandidateDecisionImportSchema = z.object({
  schemaVersion: z.literal("codex-candidate-decisions-v1").default("codex-candidate-decisions-v1"),
  decisions: z.array(CodexCandidateDecisionSchema).min(1).max(200)
});

export const CodexCandidateReviewContextQuerySchema = z.object({
  state: z.enum(["pending", "needs_more_context", "active", "all"]).default("pending"),
  type: z.string().optional(),
  candidateId: z.string().uuid().optional(),
  documentId: z.string().uuid().optional(),
  ingestionRunId: z.string().uuid().optional(),
  limit: z.coerce.number().int().positive().max(200).default(50)
});

export type CodexCandidateDecision = z.infer<typeof CodexCandidateDecisionSchema>;
export type CodexCandidateDecisionImport = z.infer<typeof CodexCandidateDecisionImportSchema>;
type ReviewDecision = z.infer<typeof CodexReviewDecisionSchema>;

export interface DbClient extends QueryClient {
  release: () => void;
}

export interface DbPool {
  connect: () => Promise<DbClient>;
}

export interface CandidateDecisionContext {
  id: string;
  sourceDocumentId: string;
  sourcePageId: string | null;
  entityType: string;
  rawPayload: unknown;
  normalizedPayload: unknown;
  sourceCitations: unknown[];
  confidence: number | null;
  reviewState: string;
  pageWarnings: string[];
}

export interface CodexCandidateDecisionEvaluation {
  allowed: boolean;
  appliedDecision: ReviewDecision;
  blockReasons: string[];
}

export interface CodexCandidateDecisionResult {
  candidateId: string;
  status: "proposed" | "applied" | "blocked" | "skipped" | "failed";
  requestedDecision: ReviewDecision;
  appliedDecision?: ReviewDecision;
  proposalId?: string;
  decisionId?: string;
  blockReasons: string[];
  error?: string;
}

export interface CodexCandidateDecisionImportResult {
  schemaVersion: "codex-candidate-decisions-result-v1";
  importedAt: string;
  results: CodexCandidateDecisionResult[];
}

export const CodexCandidateProposalQuerySchema = z.object({
  status: z.enum(["proposed", "applied", "refused", "blocked", "all"]).default("proposed"),
  q: z.string().trim().max(200).optional(),
  sourceDocumentId: z.string().uuid().optional(),
  sourceId: z.string().uuid().optional(),
  limit: z.coerce.number().int().positive().max(200).default(25),
  offset: z.coerce.number().int().nonnegative().default(0)
});

export const CodexCandidateProposalFinalizeSchema = z.object({
  action: z.enum(["approve", "refuse"]),
  reviewerName: z.string().min(1),
  reviewerEmail: z.string().email().optional(),
  topomareUserId: z.string().uuid(),
  refusalAction: z.enum(["abort", "send_back_to_campaign"]).optional(),
  refusalPrompt: z.string().max(4000).optional()
}).superRefine((value, context) => {
  if (value.action === "refuse" && !value.refusalAction) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["refusalAction"],
      message: "refusalAction is required when refusing a Codex proposal."
    });
  }
});

export interface CodexCandidateReviewContextExport {
  schemaVersion: "codex-candidate-review-contexts-v1";
  generatedAt: string;
  instructions: string;
  safetyPolicy: {
    autoPromotableEntityTypes: string[];
    blockedEntityTypes: string[];
    minCodexDecisionConfidence: number;
    parserCandidateConfidence: "non_authoritative";
  };
  decisionSchema: {
    schemaVersion: "codex-candidate-decisions-v1";
    decisions: Array<{
      candidateId: string;
      decision: "approved | edited | rejected | needs_more_context";
      editedPayload: "required only for edited";
      rationale: string;
      checkedCitations: boolean;
      riskClass: "low | medium | high";
      requiresHuman: boolean;
      confidence: "0..1 optional";
    }>;
  };
  candidates: Record<string, unknown>[];
}

const AUTO_PROMOTABLE_ENTITY_TYPES = new Set([
  "area",
  "crag",
  "sector",
  "wall",
  "sport_route",
  "boulder_problem",
  "multipitch_route",
  "pitch",
  "approach",
  "parking",
  "access_note"
]);
const BLOCKED_ENTITY_TYPES = new Set(["hazard_note", "topo_image"]);
const MIN_CODEX_DECISION_CONFIDENCE = 0;
const MAX_CANDIDATE_CONTEXT_TEXT_CHARS = 8000;
const MAX_CANDIDATE_CONTEXT_TABLES = 3;
const MAX_CANDIDATE_CONTEXT_TABLE_ROWS = 60;
const MAX_CANDIDATE_CONTEXT_ROW_TEXT_CHARS = 600;

function truncateText(value: unknown, maxChars: number): string {
  const text = typeof value === "string" ? value : "";
  if (text.length <= maxChars) {
    return text;
  }
  return `${text.slice(0, maxChars).trimEnd()}\n[truncated]`;
}

function compactCellsText(cells: unknown): string {
  if (!Array.isArray(cells)) {
    return "";
  }
  return cells
    .filter(isRecord)
    .map((cell) => typeof cell.text === "string" ? cell.text.trim() : "")
    .filter(Boolean)
    .join(" | ");
}

function compactTableRows(rows: unknown): Record<string, unknown>[] {
  if (!Array.isArray(rows)) {
    return [];
  }
  return rows
    .filter(isRecord)
    .slice(0, MAX_CANDIDATE_CONTEXT_TABLE_ROWS)
    .map((row) => {
      const text = typeof row.text === "string" && row.text.trim()
        ? row.text
        : compactCellsText(row.cells);
      return {
        rowIndex: row.rowIndex,
        text: truncateText(text, MAX_CANDIDATE_CONTEXT_ROW_TEXT_CHARS)
      };
    });
}

function compactRenderedTables(tables: unknown): Record<string, unknown>[] {
  if (!Array.isArray(tables)) {
    return [];
  }
  return tables
    .filter(isRecord)
    .slice(0, MAX_CANDIDATE_CONTEXT_TABLES)
    .map((table) => ({
      id: table.id,
      renderedTableKey: table.renderedTableKey,
      extractorName: table.extractorName,
      extractorVersion: table.extractorVersion,
      orientationDegrees: table.orientationDegrees,
      tableIndex: table.tableIndex,
      warnings: Array.isArray(table.warnings) ? table.warnings : [],
      confidence: table.confidence,
      rows: compactTableRows(table.rows)
    }));
}

function compactPageArtifact(artifact: unknown): Record<string, unknown> {
  if (!isRecord(artifact)) {
    return {};
  }
  const rendered = isRecord(artifact.renderedTableExtraction) ? artifact.renderedTableExtraction : null;
  return {
    confidence: artifact.confidence,
    mode: artifact.mode,
    parser: artifact.parser,
    mediaType: artifact.mediaType,
    warnings: Array.isArray(artifact.warnings) ? artifact.warnings : [],
    renderedTableExtraction: rendered
      ? {
          attempted: rendered.attempted,
          extractor: rendered.extractor,
          extractorVersion: rendered.extractorVersion,
          selectedOrientationDegrees: rendered.selectedOrientationDegrees,
          tableCount: rendered.tableCount,
          confidence: rendered.confidence
        }
      : undefined,
    tables: compactRenderedTables(artifact.tables)
  };
}

function compactSourcePage(page: unknown): unknown {
  if (!isRecord(page)) {
    return page;
  }
  return {
    id: page.id,
    pageNumber: page.pageNumber,
    imageStoragePath: page.imageStoragePath,
    textContent: truncateText(page.textContent, MAX_CANDIDATE_CONTEXT_TEXT_CHARS),
    warnings: Array.isArray(page.warnings) ? page.warnings : [],
    pageArtifact: compactPageArtifact(page.artifact),
    renderedTables: compactRenderedTables(page.renderedTables)
  };
}

export async function exportCodexCandidateReviewContexts(
  client: QueryClient,
  input: unknown = {}
): Promise<CodexCandidateReviewContextExport> {
  const query = CodexCandidateReviewContextQuerySchema.parse(input);
  const where: string[] = [];
  const params: unknown[] = [];

  if (query.state === "active") {
    where.push(`(
      ((c.review_state = 'pending'
        OR (c.review_state = 'needs_more_context' AND c.entity_type = 'access_note'))
        AND NOT EXISTS (
          SELECT 1 FROM codex_candidate_decision_proposals proposal
          WHERE proposal.candidate_entity_id = c.id
        ))
      OR ${RETRIABLE_INVALID_EDIT_SQL}
    )`);
  } else if (query.state !== "all") {
    params.push(query.state);
    where.push(`c.review_state = $${params.length}`);
  }
  if (query.type) {
    params.push(query.type);
    where.push(`c.entity_type = $${params.length}`);
  }
  if (query.candidateId) {
    params.push(query.candidateId);
    where.push(`c.id = $${params.length}`);
  }
  if (query.documentId) {
    params.push(query.documentId);
    where.push(`c.source_document_id = $${params.length}`);
  }
  if (query.ingestionRunId) {
    params.push(query.ingestionRunId);
    where.push(`c.ingestion_run_id = $${params.length}`);
  }
  params.push(query.limit);
  const limitParam = `$${params.length}`;

  const result = await client.query(
    `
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
        json_build_object(
          'id', d.id,
          'originalFilename', d.original_filename,
          'mediaType', d.media_type,
          'status', d.status
        ) AS "sourceDocument",
        CASE WHEN p.id IS NULL THEN NULL ELSE json_build_object(
          'id', p.id,
          'pageNumber', p.page_number,
          'imageStoragePath', p.image_storage_path,
          'textContent', left(COALESCE(p.text_content, ''), 20000),
          'artifact', p.artifact,
          'warnings', COALESCE(p.artifact->'warnings', '[]'::jsonb),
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
                'warnings', rpt.warnings,
                'confidence', rpt.confidence::float
              )
              ORDER BY rpt.table_index ASC
            )
            FROM rendered_page_tables rpt
            WHERE rpt.source_page_id = p.id
              AND rpt.ingestion_run_id = c.ingestion_run_id
          ), '[]'::json)
        ) END AS "sourcePage"
      FROM candidate_entities c
      JOIN source_documents d ON d.id = c.source_document_id
      LEFT JOIN source_pages p ON p.id = c.source_page_id
      ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      ORDER BY c.created_at ASC
      LIMIT ${limitParam}
    `,
    params
  );

  return {
    schemaVersion: "codex-candidate-review-contexts-v1",
    generatedAt: new Date().toISOString(),
    instructions: [
      "Review each candidate and return JSON with schemaVersion codex-candidate-decisions-v1.",
      "Treat parser output as untrusted claims, not truth. Parser confidence values are non-authoritative heuristic scores.",
      "Verify every promoted field against source page text, images, citations, and rendered table evidence.",
      "Use approved only when the parser payload already exactly matches the source evidence.",
      "For a route table, derive entity type from source Style/Type: Single roped is sport_route, Multipitch is multipitch_route, Boulder is boulder_problem. A wrong candidate entityType needs_more_context and a cited parser defect; editedPayload cannot change the candidate entity type.",
      "Use edited with editedPayload when Codex can produce the corrected final candidate from the source evidence.",
      "For editedPayload, copy candidate.rawPayload as the typed base. Keep entityType, field objects, raw values, and existing source citations. Change only source-verified field values; name, grade, sourceLabel, sitStart and other extracted fields must remain objects with value, never scalar strings or booleans. Never invent a citation; if a correction lacks source evidence, choose needs_more_context.",
      "For route or boulder candidates, do not reject an otherwise exact route fact solely because the same source row contains EXPO or another warning when normalizedPayload.safetyWarnings preserves that warning for explicit review; in that case use approved with medium riskClass.",
      "Derived placeholder names such as Unnamed boulder 10 are acceptable only when the source citation contains a placeholder name and normalizedPayload.sourceNameState is source_placeholder.",
      "Access notes are promotable when the payload exactly preserves the source access text/status and citations were checked.",
      "Use needs_more_context for hazard notes, topo images, safety-sensitive text that is not structurally preserved, missing citations, source warnings that disappear from the parser payload/provenance, corrupted extraction, unreadable tables, or ambiguity.",
      "Use rejected for clear false positives."
    ].join(" "),
    safetyPolicy: {
      autoPromotableEntityTypes: [...AUTO_PROMOTABLE_ENTITY_TYPES].sort(),
      blockedEntityTypes: [...BLOCKED_ENTITY_TYPES].sort(),
      minCodexDecisionConfidence: MIN_CODEX_DECISION_CONFIDENCE,
      parserCandidateConfidence: "non_authoritative"
    },
    decisionSchema: {
      schemaVersion: "codex-candidate-decisions-v1",
      decisions: [
        {
          candidateId: "candidate uuid",
          decision: "approved | edited | rejected | needs_more_context",
          editedPayload: "required only for edited",
          rationale: "short source-grounded reason",
          checkedCitations: true,
          riskClass: "low | medium | high",
          requiresHuman: false,
          confidence: "0..1 optional"
        }
      ]
    },
    candidates: result.rows.map((row) => ({
      ...row,
      sourcePage: compactSourcePage(row.sourcePage)
    }))
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function citationHasEvidence(value: unknown): boolean {
  if (!isRecord(value)) {
    return false;
  }
  return (
    (typeof value.sourcePageId === "string" && value.sourcePageId.length > 0)
    || (typeof value.pageNumber === "number" && Number.isFinite(value.pageNumber))
    || (typeof value.sourceText === "string" && value.sourceText.trim().length > 0)
  );
}

function payloadHasCitation(value: unknown): boolean {
  if (Array.isArray(value)) {
    return value.some(payloadHasCitation);
  }
  if (!isRecord(value)) {
    return false;
  }
  if (citationHasEvidence(value.citation)) {
    return true;
  }
  return Object.entries(value).some(([key, child]) => key !== "citation" && payloadHasCitation(child));
}

function candidateHasEvidence(candidate: CandidateDecisionContext, payload: CandidatePayload): boolean {
  return (
    candidate.sourcePageId !== null
    && (
      candidate.sourceCitations.some(citationHasEvidence)
      || payloadHasCitation(payload)
    )
  );
}

function normalizedWarnings(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function decisionNotes(input: {
  decision: CodexCandidateDecision;
  appliedDecision: ReviewDecision;
  blockReasons: string[];
}): string {
  const lines = [
    "Codex autonomous candidate decision.",
    `Requested decision: ${input.decision.decision}`,
    `Applied decision: ${input.appliedDecision}`,
    `Risk class: ${input.decision.riskClass}`,
    `Checked citations: ${input.decision.checkedCitations ? "yes" : "no"}`,
    input.decision.confidence === undefined ? null : `Codex confidence: ${input.decision.confidence}`,
    `Rationale: ${input.decision.rationale}`
  ].filter((line): line is string => line !== null);

  if (input.blockReasons.length) {
    lines.push(`Automation block reasons: ${input.blockReasons.join("; ")}`);
  }

  return lines.join("\n");
}

function errorSummary(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }
  return "Unknown error.";
}

function isSourcePlaceholderCandidate(candidate: CandidateDecisionContext): boolean {
  return isRecord(candidate.normalizedPayload)
    && candidate.normalizedPayload.sourceNameState === "source_placeholder";
}

function payloadFieldHasValue(payload: unknown, key: string): boolean {
  if (!isRecord(payload)) {
    return false;
  }
  const field = payload[key];
  if (!isRecord(field)) {
    return false;
  }
  const value = field.value;
  return typeof value === "string" ? value.trim().length > 0 : value !== null && value !== undefined;
}

function isMissingHierarchyContextCandidate(candidate: CandidateDecisionContext, decision: CodexCandidateDecision): boolean {
  if (candidate.entityType !== "sector" || !["approved", "edited"].includes(decision.decision)) {
    return false;
  }
  const payload = decision.decision === "edited" ? decision.editedPayload : candidate.rawPayload;
  return isRecord(payload) && (payload.entityType === "sector" || candidate.entityType === "sector")
    && !payloadFieldHasValue(payload, "cragName") && !payloadFieldHasValue(payload, "areaName");
}

function decisionAdjustedForCandidatePolicy(
  candidate: CandidateDecisionContext,
  decision: CodexCandidateDecision
): CodexCandidateDecision {
  return (
    (isSourcePlaceholderCandidate(candidate) || isMissingHierarchyContextCandidate(candidate, decision))
    && (decision.decision === "approved" || decision.decision === "edited")
  )
    ? {
        ...decision,
        decision: "needs_more_context",
        requiresHuman: true,
        riskClass: "high"
      }
    : decision;
}

export function evaluateCodexCandidateDecision(input: {
  candidate: CandidateDecisionContext;
  decision: CodexCandidateDecision;
  payload?: CandidatePayload;
  humanFinalStamp?: boolean;
}): CodexCandidateDecisionEvaluation {
  const blockReasons: string[] = [];
  const requested = input.decision.decision;

  if (requested === "rejected" || requested === "needs_more_context") {
    return { allowed: true, appliedDecision: requested, blockReasons };
  }

  const payload = input.payload;
  if (!payload) {
    blockReasons.push("Approved or edited Codex decisions require a schema-valid candidate payload.");
  }

  const payloadEntityType = payload?.entityType ?? input.candidate.entityType;
  if (input.candidate.entityType !== payloadEntityType) {
    blockReasons.push("Entity type changes require manual review.");
  }
  if (!input.humanFinalStamp && (BLOCKED_ENTITY_TYPES.has(input.candidate.entityType) || BLOCKED_ENTITY_TYPES.has(payloadEntityType))) {
    blockReasons.push("Hazard notes and topo images are not auto-promoted by Codex.");
  }
  if (!input.humanFinalStamp && !AUTO_PROMOTABLE_ENTITY_TYPES.has(payloadEntityType)) {
    blockReasons.push(`Entity type ${payloadEntityType} is not in the Codex auto-promotion allowlist.`);
  }
  if (!input.decision.checkedCitations) {
    blockReasons.push("Codex did not assert that citations were checked.");
  }
  if (payload && !candidateHasEvidence(input.candidate, payload)) {
    blockReasons.push("Candidate lacks page-level citation evidence.");
  }

  return {
    allowed: blockReasons.length === 0,
    appliedDecision: blockReasons.length === 0 ? requested : "needs_more_context",
    blockReasons
  };
}

async function loadCandidateForDecision(client: QueryClient, candidateId: string): Promise<CandidateDecisionContext | null> {
  const result = await client.query(
    `
      SELECT
        c.id,
        c.source_document_id AS "sourceDocumentId",
        c.source_page_id AS "sourcePageId",
        c.entity_type AS "entityType",
        c.raw_payload AS "rawPayload",
        c.normalized_payload AS "normalizedPayload",
        c.source_citations AS "sourceCitations",
        c.confidence::float AS confidence,
        c.review_state AS "reviewState",
        COALESCE(p.artifact->'warnings', '[]'::jsonb) AS "pageWarnings"
      FROM candidate_entities c
      LEFT JOIN source_pages p ON p.id = c.source_page_id
      WHERE c.id = $1
      FOR UPDATE OF c
    `,
    [candidateId]
  );
  const row = result.rows[0];
  if (!row) {
    return null;
  }

  return {
    id: row.id as string,
    sourceDocumentId: row.sourceDocumentId as string,
    sourcePageId: (row.sourcePageId as string | null) ?? null,
    entityType: row.entityType as string,
    rawPayload: row.rawPayload,
    normalizedPayload: row.normalizedPayload,
    sourceCitations: Array.isArray(row.sourceCitations) ? row.sourceCitations : [],
    confidence: typeof row.confidence === "number" ? row.confidence : null,
    reviewState: typeof row.reviewState === "string" ? row.reviewState : "unknown",
    pageWarnings: normalizedWarnings(row.pageWarnings)
  };
}

async function recordCodexDecision(input: {
  client: QueryClient;
  reviewerId: string;
  candidate: CandidateDecisionContext;
  decision: CodexCandidateDecision;
  appliedDecision: ReviewDecision;
  editedPayload: CandidatePayload | null;
  blockReasons: string[];
}): Promise<string> {
  const result = await input.client.query(
    `
      INSERT INTO review_decisions (
        candidate_entity_id,
        reviewer_id,
        decision,
        edited_payload,
        notes
      )
      VALUES ($1, $2, $3, $4, $5)
      RETURNING id
    `,
    [
      input.candidate.id,
      input.reviewerId,
      input.appliedDecision,
      input.editedPayload,
      decisionNotes({
        decision: input.decision,
        appliedDecision: input.appliedDecision,
        blockReasons: input.blockReasons
      })
    ]
  );
  const decisionId = result.rows[0]?.id;
  if (typeof decisionId !== "string") {
    throw new Error("Codex decision insert did not return an id.");
  }

  await input.client.query(
    `
      UPDATE candidate_entities
      SET review_state = $2, updated_at = now()
      WHERE id = $1
    `,
    [input.candidate.id, input.appliedDecision]
  );

  return decisionId;
}

export async function applyFinalStampCandidateDecisionInTransaction(input: {
  client: QueryClient;
  decision: CodexCandidateDecision;
  reviewerName: string;
  reviewerEmail?: string;
  topomareUserId: string;
  allowedReviewStates?: string[];
}): Promise<CodexCandidateDecisionResult> {
  const candidate = await loadCandidateForDecision(input.client, input.decision.candidateId);
  if (!candidate) {
    return {
      candidateId: input.decision.candidateId,
      status: "failed",
      requestedDecision: input.decision.decision,
      blockReasons: [],
      error: "Candidate not found."
    };
  }

  const allowedReviewStates = input.allowedReviewStates ?? ["pending"];
  if (!allowedReviewStates.includes(candidate.reviewState)) {
    return {
      candidateId: candidate.id,
      status: "skipped",
      requestedDecision: input.decision.decision,
      blockReasons: [`Candidate review_state is ${candidate.reviewState}, not ${allowedReviewStates.join(" or ")}.`]
    };
  }

  let payload: CandidatePayload | undefined;
  const importBlockReasons: string[] = [];
  const decisionForEvaluation = input.decision;
  try {
    payload = decisionForEvaluation.decision === "edited"
      ? CandidatePayloadSchema.parse(decisionForEvaluation.editedPayload)
      : decisionForEvaluation.decision === "approved"
      ? CandidatePayloadSchema.parse(candidate.rawPayload)
      : undefined;
  } catch (error) {
    importBlockReasons.push(
      decisionForEvaluation.decision === "edited"
        ? `Codex edited payload failed candidate schema validation: ${errorSummary(error)}`
        : `Candidate payload failed schema validation: ${errorSummary(error)}`
    );
  }
  const evaluation = evaluateCodexCandidateDecision({
    candidate,
    humanFinalStamp: true,
    decision: importBlockReasons.length
      ? {
          ...decisionForEvaluation,
          decision: "needs_more_context",
          requiresHuman: true,
          riskClass: "high"
        }
      : decisionForEvaluation,
    ...(payload ? { payload } : {})
  });
  const reviewer = await findOrCreateReviewer(input.client, {
    reviewerName: input.reviewerName,
    ...(input.reviewerEmail ? { reviewerEmail: input.reviewerEmail } : {}),
    topomareUserId: input.topomareUserId
  });
  const reviewerId = reviewer.id as string;
  const appliedDecision = evaluation.appliedDecision;
  const blockReasons = [...importBlockReasons, ...evaluation.blockReasons];

  const decisionId = await recordCodexDecision({
    client: input.client,
    reviewerId,
    candidate,
    decision: input.decision,
    appliedDecision,
    editedPayload: appliedDecision === "edited" ? payload as CandidatePayload : null,
    blockReasons
  });
  return {
    candidateId: candidate.id,
    status: blockReasons.length ? "blocked" : "applied",
    requestedDecision: input.decision.decision,
    appliedDecision,
    decisionId,
    blockReasons
  };
}

async function insertCodexCandidateProposal(input: {
  client: QueryClient;
  candidate: CandidateDecisionContext;
  decision: CodexCandidateDecision;
  proposedDecision?: CodexCandidateDecision;
  appliedDecision: ReviewDecision;
  editedPayload: CandidatePayload | null;
  status: "proposed" | "applied" | "blocked";
  blockReasons: string[];
}): Promise<string> {
  const proposedDecision = input.proposedDecision ?? input.decision;
  const result = await input.client.query(
    `
      INSERT INTO codex_candidate_decision_proposals (
        candidate_entity_id,
        status,
        requested_decision,
        applied_decision,
        proposed_decision_json,
        edited_payload,
        rationale,
        checked_citations,
        risk_class,
        requires_human,
        confidence,
        safety_report_json,
        reviewer_name,
        reviewer_email
      )
      VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8, $9, $10, $11, $12::jsonb, $13, $14)
      RETURNING id::text
    `,
    [
      input.candidate.id,
      input.status,
      input.decision.decision,
      input.appliedDecision,
      JSON.stringify(proposedDecision),
      input.editedPayload ? JSON.stringify(input.editedPayload) : null,
      proposedDecision.rationale,
      proposedDecision.checkedCitations,
      proposedDecision.riskClass,
      proposedDecision.requiresHuman,
      proposedDecision.confidence ?? null,
      JSON.stringify({ blockReasons: input.blockReasons }),
      CODEX_AUTONOMOUS_REVIEWER_NAME,
      null
    ]
  );
  const proposalId = result.rows[0]?.id;
  if (typeof proposalId !== "string") {
    throw new Error("Codex candidate proposal insert did not return an id.");
  }
  return proposalId;
}

export async function stageCodexCandidateDecisionInTransaction(input: {
  client: QueryClient;
  decision: CodexCandidateDecision;
}): Promise<CodexCandidateDecisionResult> {
  const candidate = await loadCandidateForDecision(input.client, input.decision.candidateId);
  if (!candidate) {
    return {
      candidateId: input.decision.candidateId,
      status: "failed",
      requestedDecision: input.decision.decision,
      blockReasons: [],
      error: "Candidate not found."
    };
  }

  if (!["pending", "needs_more_context"].includes(candidate.reviewState)) {
    return {
      candidateId: candidate.id,
      status: "skipped",
      requestedDecision: input.decision.decision,
      blockReasons: [`Candidate review_state is ${candidate.reviewState}, not pending or needs_more_context.`]
    };
  }

  let payload: CandidatePayload | undefined;
  const importBlockReasons: string[] = [];
  const decisionForEvaluation = decisionAdjustedForCandidatePolicy(candidate, input.decision);
  try {
    payload = decisionForEvaluation.decision === "edited"
      ? CandidatePayloadSchema.parse(decisionForEvaluation.editedPayload)
      : decisionForEvaluation.decision === "approved"
      ? CandidatePayloadSchema.parse(candidate.rawPayload)
      : undefined;
  } catch (error) {
    importBlockReasons.push(
      decisionForEvaluation.decision === "edited"
        ? `Codex edited payload failed candidate schema validation: ${errorSummary(error)}`
        : `Candidate payload failed schema validation: ${errorSummary(error)}`
    );
  }
  const evaluation = evaluateCodexCandidateDecision({
    candidate,
    decision: importBlockReasons.length
      ? {
          ...decisionForEvaluation,
          decision: "needs_more_context",
          requiresHuman: true,
          riskClass: "high"
        }
      : decisionForEvaluation,
    ...(payload ? { payload } : {})
  });
  const blockReasons = [...importBlockReasons, ...evaluation.blockReasons];
  const proposalStatus = evaluation.allowed && !importBlockReasons.length ? "proposed" : "blocked";
  const proposedDecision = blockReasons.length
    ? {
        ...decisionForEvaluation,
        decision: "needs_more_context" as const,
        requiresHuman: true,
        riskClass: "high" as const
      }
    : decisionForEvaluation;
  const proposalId = await insertCodexCandidateProposal({
    client: input.client,
    candidate,
    decision: input.decision,
    proposedDecision,
    appliedDecision: evaluation.appliedDecision,
    editedPayload: evaluation.appliedDecision === "edited" ? payload as CandidatePayload : null,
    status: proposalStatus,
    blockReasons
  });

  await input.client.query(
    `
      UPDATE candidate_entities
      SET review_state = $2, updated_at = now()
      WHERE id = $1
    `,
    [candidate.id, proposalStatus === "proposed" ? "codex_proposed" : "needs_more_context"]
  );

  return {
    candidateId: candidate.id,
    status: proposalStatus,
    requestedDecision: input.decision.decision,
    appliedDecision: evaluation.appliedDecision,
    proposalId,
    blockReasons
  };
}

export async function stageCodexCandidateDecisionImport(
  db: DbPool,
  input: unknown
): Promise<CodexCandidateDecisionImportResult> {
  const parsed = CodexCandidateDecisionImportSchema.parse(input);
  const results: CodexCandidateDecisionResult[] = [];

  for (const decision of parsed.decisions) {
    const client = await db.connect();
    try {
      await client.query("BEGIN");
      const result = await stageCodexCandidateDecisionInTransaction({
        client,
        decision
      });
      await client.query("COMMIT");
      results.push(result);
    } catch (error) {
      await client.query("ROLLBACK").catch(() => undefined);
      results.push({
        candidateId: decision.candidateId,
        status: "failed",
        requestedDecision: decision.decision,
        blockReasons: [],
        error: error instanceof Error ? error.message : "Unknown Codex decision import error."
      });
    } finally {
      client.release();
    }
  }

  return {
    schemaVersion: "codex-candidate-decisions-result-v1",
    importedAt: new Date().toISOString(),
    results
  };
}

export async function listCodexCandidateDecisionProposals(
  client: QueryClient,
  input: unknown = {}
): Promise<Record<string, unknown>> {
  const query = CodexCandidateProposalQuerySchema.parse(input);
  const params: unknown[] = [];
  const where: string[] = [];
  if (query.status !== "all") {
    params.push(query.status);
    where.push(`p.status = $${params.length}`);
  }
  if (query.q) {
    params.push(`%${query.q}%`);
    where.push(`(
      p.rationale ILIKE $${params.length}
      OR p.id::text ILIKE $${params.length}
      OR p.candidate_entity_id::text ILIKE $${params.length}
      OR c.display_name ILIKE $${params.length}
      OR c.entity_type::text ILIKE $${params.length}
      OR d.original_filename ILIKE $${params.length}
    )`);
  }
  if (query.sourceDocumentId) {
    params.push(query.sourceDocumentId);
    where.push(`c.source_document_id = $${params.length}::uuid`);
  }
  if (query.sourceId) {
    params.push(query.sourceId);
    where.push(`((d.source_kind = 'file_upload' AND d.id = $${params.length}::uuid) OR EXISTS (
      SELECT 1 FROM web_snapshots snapshot
      WHERE snapshot.web_source_id = $${params.length}::uuid AND snapshot.source_document_id = d.id
    ))`);
  }
  const countParams = [...params];
  const countResult = await client.query(
    `
      SELECT COUNT(*)::int AS total
      FROM codex_candidate_decision_proposals p
      JOIN candidate_entities c ON c.id = p.candidate_entity_id
      JOIN source_documents d ON d.id = c.source_document_id
      ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
    `,
    countParams
  );
  params.push(query.limit);
  const limitParam = `$${params.length}`;
  params.push(query.offset);
  const offsetParam = `$${params.length}`;

  const result = await client.query(
    `
      SELECT
        p.id::text,
        p.candidate_entity_id::text AS "candidateId",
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
        '${CODEX_AUTONOMOUS_REVIEWER_NAME}'::text AS "reviewerName",
        p.refusal_action AS "refusalAction",
        p.refusal_prompt AS "refusalPrompt",
        p.created_at AS "createdAt",
        p.finalized_at AS "finalizedAt",
        CASE WHEN receipt.snapshot_id IS NULL THEN NULL ELSE json_build_object(
          'snapshotId', snapshot.id::text,
          'centralProposalId', receipt.central_proposal_id::text,
          'centralState', receipt.central_state,
          'envelopeSha256', snapshot.envelope_sha256,
          'centralPayloadSha256', receipt.central_payload_sha256,
          'centralCreated', receipt.central_created,
          'submittedAt', receipt.submitted_at
        ) END AS "submissionReceipt",
        json_build_object(
          'id', c.id,
          'sourceDocumentId', c.source_document_id,
          'sourcePageId', c.source_page_id,
          'entityType', c.entity_type,
          'displayName', c.display_name,
          'rawPayload', c.raw_payload,
          'normalizedPayload', c.normalized_payload,
          'sourceCitations', c.source_citations,
          'confidence', c.confidence::float,
          'reviewState', c.review_state,
          'sourceDocument', json_build_object(
            'id', d.id,
            'originalFilename', d.original_filename,
            'mediaType', d.media_type,
            'status', d.status
          ),
          'sourcePage', CASE WHEN sp.id IS NULL THEN NULL ELSE json_build_object(
            'id', sp.id,
            'pageNumber', sp.page_number,
            'imageUrl', CASE WHEN sp.image_storage_path IS NULL THEN NULL ELSE '/api/review/source-pages/' || sp.id || '/image' END,
            'textPreview', left(COALESCE(sp.text_content, ''), 2000),
            'artifact', sp.artifact
          ) END
        ) AS candidate
      FROM codex_candidate_decision_proposals p
      JOIN candidate_entities c ON c.id = p.candidate_entity_id
      JOIN source_documents d ON d.id = c.source_document_id
      LEFT JOIN source_pages sp ON sp.id = c.source_page_id
      LEFT JOIN catalog_proposal_snapshots snapshot ON snapshot.final_stamp_proposal_id = p.id
      LEFT JOIN catalog_proposal_submission_receipts receipt ON receipt.snapshot_id = snapshot.id
      ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      ORDER BY p.created_at ASC
      LIMIT ${limitParam}
      OFFSET ${offsetParam}
    `,
    params
  );

  return {
    proposals: result.rows,
    pagination: {
      limit: query.limit,
      offset: query.offset,
      total: Number(countResult.rows[0]?.total ?? 0)
    }
  };
}

async function loadCodexCandidateProposalForUpdate(client: QueryClient, proposalId: string): Promise<{
  id: string;
  candidateId: string;
  status: string;
  proposedDecision: unknown;
} | null> {
  const result = await client.query(
    `
      SELECT
        id::text,
        candidate_entity_id::text AS "candidateId",
        status,
        proposed_decision_json AS "proposedDecision"
      FROM codex_candidate_decision_proposals
      WHERE id = $1
      FOR UPDATE
    `,
    [proposalId]
  );
  const row = result.rows[0];
  if (!row) {
    return null;
  }
  return {
    id: row.id as string,
    candidateId: row.candidateId as string,
    status: row.status as string,
    proposedDecision: row.proposedDecision
  };
}

function refusalNotes(input: {
  action: "abort" | "send_back_to_campaign";
  prompt?: string;
}): string {
  return [
    "Codex candidate proposal refused during final stamp.",
    `Refusal action: ${input.action}`,
    input.prompt?.trim() ? `Campaign prompt: ${input.prompt.trim()}` : null
  ].filter((line): line is string => line !== null).join("\n");
}

export async function finalizeCodexCandidateDecisionProposalInTransaction(input: {
  client: QueryClient;
  proposalId: string;
  body: unknown;
  allowPreviouslyReviewed?: boolean;
}): Promise<Record<string, unknown>> {
  const body = CodexCandidateProposalFinalizeSchema.parse(input.body);
  const proposal = await loadCodexCandidateProposalForUpdate(input.client, input.proposalId);
  if (!proposal) {
    throw new Error("Codex candidate proposal not found.");
  }
  if (proposal.status !== "proposed") {
    throw new Error(`Codex candidate proposal is ${proposal.status}, not proposed.`);
  }

  const reviewer = await findOrCreateReviewer(input.client, {
    reviewerName: body.reviewerName,
    ...(body.reviewerEmail ? { reviewerEmail: body.reviewerEmail } : {}),
    topomareUserId: body.topomareUserId
  });
  const reviewerId = reviewer.id as string;

  if (body.action === "approve") {
    const decision = CodexCandidateDecisionSchema.parse(proposal.proposedDecision);
    const result = await applyFinalStampCandidateDecisionInTransaction({
      client: input.client,
      decision,
      reviewerName: body.reviewerName,
      ...(body.reviewerEmail ? { reviewerEmail: body.reviewerEmail } : {}),
      topomareUserId: body.topomareUserId,
      allowedReviewStates: ["pending", "needs_more_context", "codex_proposed", ...(input.allowPreviouslyReviewed ? ["approved", "edited", "rejected"] : [])]
    });
    if (result.status !== "applied" && result.status !== "blocked") {
      throw new Error(result.error ?? (result.blockReasons.join("; ") || "Codex proposal could not be applied."));
    }
    await input.client.query(
      `
        UPDATE codex_candidate_decision_proposals
        SET status = $2,
            final_reviewer_id = $3,
            final_decision_id = $4,
            applied_decision = $5,
            safety_report_json = safety_report_json || $6::jsonb,
            finalized_at = now()
        WHERE id = $1
      `,
      [
        input.proposalId,
        result.status === "applied" ? "applied" : "blocked",
        reviewerId,
        result.decisionId ?? null,
        result.appliedDecision ?? null,
        JSON.stringify({ finalizerBlockReasons: result.blockReasons })
      ]
    );
    return { proposalId: input.proposalId, action: "approve", result };
  }

  const refusalAction = body.refusalAction ?? "send_back_to_campaign";
  const appliedDecision: ReviewDecision = refusalAction === "abort" ? "rejected" : "needs_more_context";
  const decision = await input.client.query(
    `
      INSERT INTO review_decisions (
        candidate_entity_id,
        reviewer_id,
        decision,
        notes
      )
      VALUES ($1, $2, $3, $4)
      RETURNING id::text
    `,
    [
      proposal.candidateId,
      reviewerId,
      appliedDecision,
      refusalNotes({
        action: refusalAction,
        ...(body.refusalPrompt ? { prompt: body.refusalPrompt } : {})
      })
    ]
  );
  const decisionId = decision.rows[0]?.id as string | undefined;
  await input.client.query(
    `
      UPDATE candidate_entities
      SET review_state = $2, updated_at = now()
      WHERE id = $1
    `,
    [proposal.candidateId, appliedDecision]
  );
  await input.client.query(
    `
      UPDATE codex_candidate_decision_proposals
      SET status = 'refused',
          final_reviewer_id = $2,
          final_decision_id = $3,
          refusal_action = $4,
          refusal_prompt = $5,
          finalized_at = now()
      WHERE id = $1
    `,
    [
      input.proposalId,
      reviewerId,
      decisionId ?? null,
      refusalAction,
      body.refusalPrompt?.trim() || null
    ]
  );

  return {
    proposalId: input.proposalId,
    action: "refuse",
    refusalAction,
    decisionId,
    appliedDecision
  };
}

export async function finalizeCodexCandidateDecisionProposal(
  db: DbPool,
  proposalId: string,
  body: unknown
): Promise<Record<string, unknown>> {
  const client = await db.connect();
  try {
    await client.query("BEGIN");
    const result = await finalizeCodexCandidateDecisionProposalInTransaction({ client, proposalId, body });
    await client.query("COMMIT");
    return result;
  } catch (error) {
    await client.query("ROLLBACK").catch(() => undefined);
    throw error;
  } finally {
    client.release();
  }
}
