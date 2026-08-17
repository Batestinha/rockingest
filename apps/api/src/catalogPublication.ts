import { createHash } from "node:crypto";
import { CandidatePayloadSchema, type CandidatePayload } from "@climbing-guide/core";
import { z } from "zod";

const UuidSchema = z.string().uuid();
const Sha256Schema = z.string().regex(/^[a-f0-9]{64}$/u);
const StableIdentifierSchema = z
  .string()
  .min(1)
  .max(255)
  .regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]*$/u);
const VisibilitySchema = z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]);
const CatalogStateSchema = z.enum([
  "SUBMITTED",
  "IN_REVIEW",
  "CHANGES_REQUESTED",
  "ACCEPTED",
  "REJECTED",
  "WITHDRAWN"
]);

const CatalogReferenceSchema = z.object({
  kind: z.literal("CATALOG"),
  catalogEntityId: UuidSchema
}).strict();

const CatalogTargetShape = {
  targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: z.number().int().positive().optional()
};

export const CatalogPublicationSelectionSchema = z.object({
  ...CatalogTargetShape,
  visibility: VisibilitySchema,
  parentCatalogEntityId: UuidSchema.optional(),
  boulderCatalogEntityId: UuidSchema.optional()
}).strict().superRefine((target, context) => {
  if ((target.targetCatalogEntityId === undefined) !== (target.baseCatalogVersion === undefined)) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message: "targetCatalogEntityId and baseCatalogVersion must be supplied together"
    });
  }
});

export const CatalogPublicationRequestSchema = z.object({
  submittedByUserId: UuidSchema,
  selection: CatalogPublicationSelectionSchema
}).strict();

const PlaceChangeSchema = z.object({
  entityKind: z.literal("PLACE"),
  localRef: StableIdentifierSchema,
  targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: z.number().int().positive().optional(),
  placeKind: z.enum(["REGION", "AREA", "CRAG", "SECTOR", "BOULDER"]),
  parent: CatalogReferenceSchema.optional(),
  name: z.string().trim().min(1).max(240),
  aliases: z.array(z.string().trim().min(1).max(240)).max(50),
  visibility: VisibilitySchema
}).strict();

const ProblemChangeSchema = z.object({
  entityKind: z.literal("PROBLEM"),
  localRef: StableIdentifierSchema,
  targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: z.number().int().positive().optional(),
  boulder: CatalogReferenceSchema,
  name: z.string().trim().min(1).max(240),
  gradeSystem: z.string().trim().min(1).max(50).optional(),
  gradeValue: z.string().trim().min(1).max(50).optional(),
  description: z.string().trim().max(10_000).optional(),
  visibility: VisibilitySchema
}).strict();

export const ClimbingIngestCatalogEnvelopeSchema = z.object({
  schemaVersion: z.literal(1),
  sourceSystem: z.literal("CLIMBING_INGEST"),
  sourceRecordId: StableIdentifierSchema,
  sourceVersion: StableIdentifierSchema,
  idempotencyKey: StableIdentifierSchema,
  submittedByUserId: UuidSchema,
  changes: z.array(z.union([PlaceChangeSchema, ProblemChangeSchema])).length(1),
  provenance: z.array(z.object({
    kind: z.literal("SOURCE_DOCUMENT"),
    reference: StableIdentifierSchema,
    citation: z.string().trim().min(1).max(2_000),
    observedAt: z.string().datetime({ offset: true })
  }).strict()).min(1).max(1_000)
}).strict();

export type ClimbingIngestCatalogEnvelope = z.infer<typeof ClimbingIngestCatalogEnvelopeSchema>;
export type CatalogPublicationRequest = z.infer<typeof CatalogPublicationRequestSchema>;

const CentralProposalResponseSchema = z.object({
  id: UuidSchema,
  state: CatalogStateSchema,
  payloadSha256: Sha256Schema,
  created: z.boolean()
}).strict();

export type CentralProposalResponse = z.infer<typeof CentralProposalResponseSchema>;

const ArtifactSchema = z.object({
  id: UuidSchema,
  artifactType: z.string().min(1),
  extractorName: z.string().min(1),
  extractorVersion: z.string().nullable(),
  payload: z.unknown(),
  confidence: z.number().nullable(),
  createdAt: z.coerce.date()
}).strict();

const FinalStampRowSchema = z.object({
  finalStampProposalId: UuidSchema,
  proposalStatus: z.string(),
  finalizedAt: z.coerce.date().nullable(),
  finalReviewerId: UuidSchema.nullable(),
  proposedDecision: z.unknown(),
  safetyReport: z.unknown(),
  finalDecisionId: UuidSchema,
  finalDecision: z.string(),
  finalDecisionEditedPayload: z.unknown().nullable(),
  finalDecisionNotes: z.string().nullable(),
  candidateId: UuidSchema,
  ingestionRunId: UuidSchema,
  sourceDocumentId: UuidSchema,
  sourcePageId: UuidSchema.nullable(),
  entityType: z.string(),
  rawPayload: z.unknown(),
  normalizedPayload: z.unknown(),
  sourceCitations: z.array(z.unknown()),
  candidateReviewState: z.string(),
  documentFilename: z.string().min(1),
  documentMediaType: z.string().min(1),
  documentSha256: Sha256Schema,
  documentSourceRights: z.string().min(1),
  documentCreatedAt: z.coerce.date(),
  pageNumber: z.number().int().positive().nullable(),
  pageText: z.string().nullable(),
  pageArtifact: z.unknown().nullable(),
  artifacts: z.array(ArtifactSchema)
}).strict();

const ExistingSnapshotRowSchema = z.object({
  snapshotId: UuidSchema,
  submittedByUserId: UuidSchema,
  envelope: ClimbingIngestCatalogEnvelopeSchema,
  envelopeSha256: Sha256Schema,
  evidence: z.object({
    schemaVersion: z.literal("climbing-ingest-catalog-snapshot-v1"),
    selection: CatalogPublicationSelectionSchema
  }).passthrough(),
  centralProposalId: UuidSchema.nullable(),
  centralState: CatalogStateSchema.nullable(),
  centralPayloadSha256: Sha256Schema.nullable(),
  centralCreated: z.boolean().nullable()
}).strict();

export interface QueryClient {
  query: (statement: string, values?: unknown[]) => Promise<{
    rowCount: number | null;
    rows: Record<string, unknown>[];
  }>;
}

export interface DbClient extends QueryClient {
  release: () => void;
}

export interface DbPool {
  connect: () => Promise<DbClient>;
}

export type Fetch = (input: string | URL, init?: RequestInit) => Promise<Response>;

export class CatalogPublicationError extends Error {
  constructor(
    readonly code:
      | "not_found"
      | "not_finalized"
      | "unsupported_entity_type"
      | "invalid_mapping"
      | "snapshot_conflict"
      | "central_rejected"
      | "central_response_invalid",
    message: string
  ) {
    super(message);
    this.name = "CatalogPublicationError";
  }
}

export class CatalogProposalApiClient {
  readonly #origin: string;
  readonly #fetch: Fetch;
  readonly #timeoutMs: number;

  constructor(origin: string, fetcher: Fetch = fetch, timeoutMs = 5_000) {
    const url = new URL(origin);
    if (
      url.protocol !== "https:"
      || url.username
      || url.password
      || url.pathname !== "/"
      || url.search
      || url.hash
      || origin !== url.origin
    ) {
      throw new Error("TOPOMARE_API_ORIGIN must be one exact credential-free HTTPS origin");
    }
    if (!Number.isInteger(timeoutMs) || timeoutMs < 500 || timeoutMs > 30_000) {
      throw new Error("TOPOMARE_API_TIMEOUT_MS must be an integer from 500 through 30000");
    }
    this.#origin = origin;
    this.#fetch = fetcher;
    this.#timeoutMs = timeoutMs;
  }

  async submit(envelopeInput: ClimbingIngestCatalogEnvelope, authorization: string): Promise<CentralProposalResponse> {
    const envelope = ClimbingIngestCatalogEnvelopeSchema.parse(envelopeInput);
    if (!/^Bearer [^\s]+$/u.test(authorization)) {
      throw new CatalogPublicationError("central_rejected", "A single bearer token is required for Catalog submission.");
    }

    let response: Response;
    try {
      response = await this.#fetch(`${this.#origin}/v1/catalog/proposals`, {
        method: "POST",
        headers: {
          accept: "application/json",
          authorization,
          "content-type": "application/json"
        },
        body: canonicalJson(envelope),
        redirect: "error",
        signal: AbortSignal.timeout(this.#timeoutMs)
      });
    } catch {
      throw new CatalogPublicationError("central_rejected", "Central Catalog is unavailable or timed out.");
    }
    const responseBody: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      const centralError = z.object({ error: z.string().optional(), message: z.string().optional() })
        .passthrough()
        .safeParse(responseBody);
      const detail = centralError.success
        ? centralError.data.message ?? centralError.data.error ?? `HTTP ${response.status}`
        : `HTTP ${response.status}`;
      throw new CatalogPublicationError("central_rejected", `Central Catalog rejected the proposal: ${detail}`);
    }
    const parsed = CentralProposalResponseSchema.safeParse(responseBody);
    if (!parsed.success) {
      throw new CatalogPublicationError("central_response_invalid", "Central Catalog returned an invalid proposal receipt.");
    }
    return parsed.data;
  }
}

export interface CatalogPublicationResult {
  snapshotId: string;
  centralProposalId: string;
  centralState: z.infer<typeof CatalogStateSchema>;
  envelopeSha256: string;
  replayed: boolean;
}

export class CatalogPublicationService {
  constructor(
    private readonly pool: DbPool,
    private readonly catalogApi: CatalogProposalApiClient
  ) {}

  async submit(finalStampProposalId: string, bodyInput: unknown, authorization: string): Promise<CatalogPublicationResult> {
    const proposalId = UuidSchema.parse(finalStampProposalId);
    const body = CatalogPublicationRequestSchema.parse(bodyInput);
    const client = await this.pool.connect();
    try {
      await client.query("BEGIN");
      await client.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", [proposalId]);
      const existing = await loadExistingSnapshot(client, proposalId);
      const publication = existing
        ? publicationFromExistingSnapshot(existing, body)
        : await buildPublication(client, proposalId, body);

      const central = await this.catalogApi.submit(publication.envelope, authorization);
      if (central.payloadSha256 !== publication.envelopeSha256) {
        throw new CatalogPublicationError(
          "central_response_invalid",
          "Central Catalog receipt does not match the submitted immutable envelope."
        );
      }

      const stored = existing ?? await sealSnapshot(client, publication, body.submittedByUserId);
      await recordSubmissionReceipt(client, stored, central, body.submittedByUserId);
      await client.query("COMMIT");
      return {
        snapshotId: stored.snapshotId,
        centralProposalId: central.id,
        centralState: central.state,
        envelopeSha256: publication.envelopeSha256,
        replayed: !central.created
      };
    } catch (error) {
      await client.query("ROLLBACK").catch(() => undefined);
      throw error;
    } finally {
      client.release();
    }
  }
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === "boolean" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new Error("Canonical JSON cannot encode a non-finite number.");
    }
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map(canonicalJson).join(",")}]`;
  }
  if (typeof value === "object" && value !== undefined) {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record).sort().filter((key) => record[key] !== undefined).map((key) => (
      `${JSON.stringify(key)}:${canonicalJson(record[key])}`
    )).join(",")}}`;
  }
  throw new Error("Canonical JSON cannot encode this value.");
}

function sha256(value: unknown): string {
  return createHash("sha256").update(canonicalJson(value)).digest("hex");
}

function extractedValue(payload: CandidatePayload, key: string): unknown {
  const field = (payload as unknown as Record<string, unknown>)[key];
  return typeof field === "object" && field !== null && !Array.isArray(field)
    ? (field as Record<string, unknown>).value
    : undefined;
}

function requiredString(value: unknown, description: string): string {
  if (typeof value !== "string" || !value.trim()) {
    throw new CatalogPublicationError("invalid_mapping", `${description} is missing from the reviewed candidate.`);
  }
  return value.trim();
}

function target(selection: CatalogPublicationRequest["selection"]): {
  targetCatalogEntityId?: string;
  baseCatalogVersion?: number;
} {
  return selection.targetCatalogEntityId === undefined
    ? {}
    : {
        targetCatalogEntityId: selection.targetCatalogEntityId,
        baseCatalogVersion: selection.baseCatalogVersion as number
      };
}

function catalogChange(
  candidateId: string,
  payload: CandidatePayload,
  selection: CatalogPublicationRequest["selection"]
): ClimbingIngestCatalogEnvelope["changes"][number] {
  const localRef = `candidate:${candidateId}`;
  const parent = selection.parentCatalogEntityId
    ? { kind: "CATALOG" as const, catalogEntityId: selection.parentCatalogEntityId }
    : undefined;
  const targetFields = target(selection);

  if (payload.entityType === "area") {
    if (selection.boulderCatalogEntityId) {
      throw new CatalogPublicationError("invalid_mapping", "Area publication does not accept a boulder mapping.");
    }
    return PlaceChangeSchema.parse({
      entityKind: "PLACE",
      localRef,
      ...targetFields,
      placeKind: "AREA",
      ...(parent ? { parent } : {}),
      name: requiredString(extractedValue(payload, "name"), "Area name"),
      aliases: [],
      visibility: selection.visibility
    });
  }

  if (payload.entityType === "crag" || payload.entityType === "sector") {
    if (!parent || selection.boulderCatalogEntityId) {
      throw new CatalogPublicationError(
        "invalid_mapping",
        `${payload.entityType === "crag" ? "Crag" : "Sector"} publication requires one parent Catalog entity and no boulder mapping.`
      );
    }
    return PlaceChangeSchema.parse({
      entityKind: "PLACE",
      localRef,
      ...targetFields,
      placeKind: payload.entityType === "crag" ? "CRAG" : "SECTOR",
      parent,
      name: requiredString(extractedValue(payload, "name"), "Place name"),
      aliases: [],
      visibility: selection.visibility
    });
  }

  if (payload.entityType === "boulder_problem") {
    if (!selection.boulderCatalogEntityId || selection.parentCatalogEntityId) {
      throw new CatalogPublicationError(
        "invalid_mapping",
        "Boulder-problem publication requires one boulder Catalog entity and no parent mapping."
      );
    }
    const grade = extractedValue(payload, "grade");
    const description = extractedValue(payload, "description");
    return ProblemChangeSchema.parse({
      entityKind: "PROBLEM",
      localRef,
      ...targetFields,
      boulder: { kind: "CATALOG", catalogEntityId: selection.boulderCatalogEntityId },
      name: requiredString(extractedValue(payload, "name"), "Boulder problem name"),
      gradeSystem: payload.gradeSystem,
      ...(typeof grade === "string" && grade.trim() ? { gradeValue: grade.trim() } : {}),
      ...(typeof description === "string" && description.trim() ? { description: description.trim() } : {}),
      visibility: selection.visibility
    });
  }

  throw new CatalogPublicationError(
    "unsupported_entity_type",
    `Reviewed ${payload.entityType} candidates cannot be represented by Catalog proposal schema version 1.`
  );
}

interface BuiltPublication {
  finalStampProposalId: string;
  finalDecisionId: string;
  candidateId: string;
  envelope: ClimbingIngestCatalogEnvelope;
  envelopeSha256: string;
  evidence: Record<string, unknown>;
  evidenceSha256: string;
}

async function buildPublication(
  client: QueryClient,
  finalStampProposalId: string,
  body: CatalogPublicationRequest
): Promise<BuiltPublication> {
  const result = await client.query(
    `
      SELECT
        p.id::text AS "finalStampProposalId",
        p.status AS "proposalStatus",
        p.finalized_at AS "finalizedAt",
        p.final_reviewer_id::text AS "finalReviewerId",
        p.proposed_decision_json AS "proposedDecision",
        p.safety_report_json AS "safetyReport",
        rd.id::text AS "finalDecisionId",
        rd.decision::text AS "finalDecision",
        rd.edited_payload AS "finalDecisionEditedPayload",
        rd.notes AS "finalDecisionNotes",
        c.id::text AS "candidateId",
        c.ingestion_run_id::text AS "ingestionRunId",
        c.source_document_id::text AS "sourceDocumentId",
        c.source_page_id::text AS "sourcePageId",
        c.entity_type::text AS "entityType",
        c.raw_payload AS "rawPayload",
        c.normalized_payload AS "normalizedPayload",
        c.source_citations AS "sourceCitations",
        c.review_state AS "candidateReviewState",
        d.original_filename AS "documentFilename",
        d.media_type AS "documentMediaType",
        d.sha256 AS "documentSha256",
        d.source_rights AS "documentSourceRights",
        d.created_at AS "documentCreatedAt",
        sp.page_number AS "pageNumber",
        sp.text_content AS "pageText",
        sp.artifact AS "pageArtifact",
        COALESCE((
          SELECT json_agg(json_build_object(
            'id', ea.id::text,
            'artifactType', ea.artifact_type,
            'extractorName', ea.extractor_name,
            'extractorVersion', ea.extractor_version,
            'payload', ea.payload,
            'confidence', ea.confidence::float,
            'createdAt', ea.created_at
          ) ORDER BY ea.created_at, ea.id)
          FROM extraction_artifacts ea
          WHERE ea.ingestion_run_id = c.ingestion_run_id
            AND (ea.source_page_id = c.source_page_id OR ea.source_page_id IS NULL)
        ), '[]'::json) AS artifacts
      FROM codex_candidate_decision_proposals p
      JOIN review_decisions rd ON rd.id = p.final_decision_id
      JOIN candidate_entities c ON c.id = p.candidate_entity_id
      JOIN source_documents d ON d.id = c.source_document_id
      LEFT JOIN source_pages sp ON sp.id = c.source_page_id
      WHERE p.id = $1
      FOR UPDATE OF p, rd, c, d
    `,
    [finalStampProposalId]
  );
  if (!result.rowCount) {
    throw new CatalogPublicationError("not_found", "Final-stamp proposal was not found.");
  }
  const row = FinalStampRowSchema.parse(result.rows[0]);
  if (
    row.proposalStatus !== "applied"
    || row.finalizedAt === null
    || row.finalReviewerId === null
    || !["approved", "edited"].includes(row.finalDecision)
    || row.candidateReviewState !== row.finalDecision
  ) {
    throw new CatalogPublicationError(
      "not_finalized",
      "Only a human-finalized approved or edited candidate can become a Catalog proposal."
    );
  }

  const reviewedPayload = CandidatePayloadSchema.parse(
    row.finalDecision === "edited" ? row.finalDecisionEditedPayload : row.rawPayload
  );
  if (reviewedPayload.entityType !== row.entityType) {
    throw new CatalogPublicationError("not_finalized", "Final reviewed payload changed the extraction entity type.");
  }

  const artifactEvidence = row.artifacts.map((artifact) => ({
    ...artifact,
    createdAt: artifact.createdAt.toISOString(),
    payloadSha256: sha256(artifact.payload)
  }));
  const evidenceBase = {
    schemaVersion: "climbing-ingest-catalog-snapshot-v1" as const,
    finalStamp: {
      proposalId: row.finalStampProposalId,
      finalizedAt: row.finalizedAt.toISOString(),
      finalReviewerId: row.finalReviewerId,
      finalDecisionId: row.finalDecisionId,
      finalDecision: row.finalDecision,
      notes: row.finalDecisionNotes,
      proposedDecision: row.proposedDecision,
      safetyReport: row.safetyReport
    },
    candidate: {
      id: row.candidateId,
      ingestionRunId: row.ingestionRunId,
      entityType: row.entityType,
      reviewedPayload,
      rawPayload: row.rawPayload,
      normalizedPayload: row.normalizedPayload,
      sourceCitations: row.sourceCitations
    },
    sourceDocument: {
      id: row.sourceDocumentId,
      filename: row.documentFilename,
      mediaType: row.documentMediaType,
      sha256: row.documentSha256,
      sourceRights: row.documentSourceRights,
      createdAt: row.documentCreatedAt.toISOString()
    },
    sourcePage: row.sourcePageId
      ? {
          id: row.sourcePageId,
          pageNumber: row.pageNumber,
          textSha256: sha256(row.pageText ?? ""),
          artifact: row.pageArtifact,
          artifactSha256: sha256(row.pageArtifact)
        }
      : null,
    extractionArtifacts: artifactEvidence,
    selection: body.selection
  };
  const evidenceSha256 = sha256(evidenceBase);
  const sourceVersion = `review:${row.finalStampProposalId}:sha256:${evidenceSha256}`;
  const idempotencyKey = `climbing-ingest:final-stamp:${row.finalStampProposalId}`;
  const envelope = ClimbingIngestCatalogEnvelopeSchema.parse({
    schemaVersion: 1,
    sourceSystem: "CLIMBING_INGEST",
    sourceRecordId: `candidate:${row.candidateId}`,
    sourceVersion,
    idempotencyKey,
    submittedByUserId: body.submittedByUserId,
    changes: [catalogChange(row.candidateId, reviewedPayload, body.selection)],
    provenance: [{
      kind: "SOURCE_DOCUMENT",
      reference: `sha256:${row.documentSha256}`,
      citation: canonicalJson({
        candidateId: row.candidateId,
        finalStampProposalId: row.finalStampProposalId,
        sourceDocumentId: row.sourceDocumentId,
        sourcePageId: row.sourcePageId,
        pageNumber: row.pageNumber,
        evidenceSha256
      }),
      observedAt: row.documentCreatedAt.toISOString()
    }]
  });
  return {
    finalStampProposalId: row.finalStampProposalId,
    finalDecisionId: row.finalDecisionId,
    candidateId: row.candidateId,
    envelope,
    envelopeSha256: sha256(envelope),
    evidence: evidenceBase,
    evidenceSha256
  };
}

async function loadExistingSnapshot(client: QueryClient, finalStampProposalId: string) {
  const result = await client.query(
    `
      SELECT
        s.id::text AS "snapshotId",
        s.submitted_by_topomare_user_id::text AS "submittedByUserId",
        s.envelope_json AS envelope,
        s.envelope_sha256 AS "envelopeSha256",
        s.evidence_json AS evidence,
        r.central_proposal_id::text AS "centralProposalId",
        r.central_state AS "centralState",
        r.central_payload_sha256 AS "centralPayloadSha256",
        r.central_created AS "centralCreated"
      FROM catalog_proposal_snapshots s
      LEFT JOIN catalog_proposal_submission_receipts r ON r.snapshot_id = s.id
      WHERE s.final_stamp_proposal_id = $1
      FOR UPDATE OF s
    `,
    [finalStampProposalId]
  );
  return result.rowCount ? ExistingSnapshotRowSchema.parse(result.rows[0]) : null;
}

function publicationFromExistingSnapshot(
  snapshot: z.infer<typeof ExistingSnapshotRowSchema>,
  body: CatalogPublicationRequest
): BuiltPublication {
  if (
    snapshot.submittedByUserId !== body.submittedByUserId
    || canonicalJson(snapshot.evidence.selection) !== canonicalJson(body.selection)
    || sha256(snapshot.envelope) !== snapshot.envelopeSha256
  ) {
    throw new CatalogPublicationError(
      "snapshot_conflict",
      "This final stamp is already sealed with a different publisher, selection, or envelope."
    );
  }
  return {
    finalStampProposalId: snapshot.envelope.idempotencyKey.replace("climbing-ingest:final-stamp:", ""),
    finalDecisionId: "00000000-0000-0000-0000-000000000000",
    candidateId: snapshot.envelope.sourceRecordId.replace("candidate:", ""),
    envelope: snapshot.envelope,
    envelopeSha256: snapshot.envelopeSha256,
    evidence: snapshot.evidence,
    evidenceSha256: snapshot.envelope.sourceVersion.split(":sha256:")[1] ?? ""
  };
}

async function sealSnapshot(
  client: QueryClient,
  publication: BuiltPublication,
  actorUserId: string
): Promise<z.infer<typeof ExistingSnapshotRowSchema>> {
  const inserted = await client.query(
    `
      INSERT INTO catalog_proposal_snapshots (
        final_stamp_proposal_id,
        final_decision_id,
        candidate_entity_id,
        submitted_by_topomare_user_id,
        source_version,
        idempotency_key,
        envelope_json,
        envelope_sha256,
        evidence_json,
        evidence_sha256
      ) VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9::jsonb, $10)
      RETURNING id::text AS "snapshotId"
    `,
    [
      publication.finalStampProposalId,
      publication.finalDecisionId,
      publication.candidateId,
      actorUserId,
      publication.envelope.sourceVersion,
      publication.envelope.idempotencyKey,
      canonicalJson(publication.envelope),
      publication.envelopeSha256,
      canonicalJson(publication.evidence),
      publication.evidenceSha256
    ]
  );
  const snapshotId = z.string().uuid().parse(inserted.rows[0]?.snapshotId);
  await client.query(
    `
      INSERT INTO catalog_proposal_audit_events (
        snapshot_id, actor_topomare_user_id, action, detail_json
      ) VALUES ($1, $2, 'catalog.snapshot.sealed', $3::jsonb)
    `,
    [snapshotId, actorUserId, JSON.stringify({
      envelopeSha256: publication.envelopeSha256,
      evidenceSha256: publication.evidenceSha256,
      sourceVersion: publication.envelope.sourceVersion
    })]
  );
  return ExistingSnapshotRowSchema.parse({
    snapshotId,
    submittedByUserId: actorUserId,
    envelope: publication.envelope,
    envelopeSha256: publication.envelopeSha256,
    evidence: publication.evidence,
    centralProposalId: null,
    centralState: null,
    centralPayloadSha256: null,
    centralCreated: null
  });
}

async function recordSubmissionReceipt(
  client: QueryClient,
  snapshot: z.infer<typeof ExistingSnapshotRowSchema>,
  central: CentralProposalResponse,
  actorUserId: string
): Promise<void> {
  if (snapshot.centralProposalId !== null) {
    if (
      snapshot.centralProposalId !== central.id
      || snapshot.centralPayloadSha256 !== central.payloadSha256
    ) {
      throw new CatalogPublicationError("snapshot_conflict", "Central Catalog replay does not match the immutable local receipt.");
    }
    return;
  }
  await client.query(
    `
      INSERT INTO catalog_proposal_submission_receipts (
        snapshot_id,
        central_proposal_id,
        central_state,
        central_payload_sha256,
        central_created
      ) VALUES ($1, $2, $3, $4, $5)
    `,
    [snapshot.snapshotId, central.id, central.state, central.payloadSha256, central.created]
  );
  await client.query(
    `
      INSERT INTO catalog_proposal_audit_events (
        snapshot_id, actor_topomare_user_id, action, detail_json
      ) VALUES ($1, $2, 'catalog.proposal.submitted', $3::jsonb)
    `,
    [snapshot.snapshotId, actorUserId, JSON.stringify({
      centralProposalId: central.id,
      centralState: central.state,
      payloadSha256: central.payloadSha256,
      centralCreated: central.created
    })]
  );
}

export const catalogPublicationInternals = {
  canonicalJson,
  sha256,
  catalogChange,
  buildPublication
};
