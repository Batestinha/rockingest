import { createHash } from "node:crypto";
import { CandidatePayloadSchema, type CandidatePayload } from "@topomare/rockingest-core";
import { z } from "zod";
import {
  ClimbingIngestCatalogEnvelopeSchema,
  PlaceChangeSchema,
  ProblemChangeSchema,
  ROCKDB_CATALOG_PROPOSALS_V1_PATH,
  type ClimbingIngestCatalogEnvelope
} from "./rockdbProposalContract.js";
export {
  ClimbingIngestCatalogEnvelopeSchema,
  ROCKDB_CATALOG_PROPOSAL_CONTRACT,
  ROCKDB_CATALOG_PROPOSALS_V1_PATH,
  type ClimbingIngestCatalogEnvelope
} from "./rockdbProposalContract.js";
import {
  requireBrowserMutationCsrf,
  requireTopomareIdentityMatch,
  TopomareBrowserError,
  type TopomareBrowserRequestContext,
  type TopomareBrowserUpstream,
  TopomareSubmissionAuthorizationSchema
} from "./topomareBrowser.js";

const UuidSchema = z.string().uuid();
const Sha256Schema = z.string().regex(/^[a-f0-9]{64}$/u);
const StableIdentifierSchema = z
  .string()
  .min(1)
  .max(255)
  .regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]*$/u);
const CanonicalUtcTimestampSchema = z
  .string()
  .datetime({ offset: true })
  .regex(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$/u);
const VisibilitySchema = z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]);
const SourceKindSchema = z.enum(["file_upload", "web_snapshot"]);
const CatalogStateSchema = z.enum([
  "SUBMITTED",
  "IN_REVIEW",
  "CHANGES_REQUESTED",
  "ACCEPTED",
  "REJECTED",
  "WITHDRAWN"
]);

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
  selection: CatalogPublicationSelectionSchema
}).strict();

export type CatalogPublicationRequest = z.infer<typeof CatalogPublicationRequestSchema>;

const CentralProposalResponseSchema = z.object({
  id: UuidSchema,
  state: CatalogStateSchema,
  payloadSha256: Sha256Schema,
  created: z.boolean()
}).strict();

export const CentralCatalogSubmissionAuthorizationSchema = TopomareSubmissionAuthorizationSchema;

export type CentralProposalResponse = z.infer<typeof CentralProposalResponseSchema>;
export type CentralCatalogSubmissionAuthorization = z.infer<typeof CentralCatalogSubmissionAuthorizationSchema>;

const ArtifactSchema = z.object({
  id: UuidSchema,
  artifactType: z.string().min(1),
  extractorName: z.string().min(1),
  extractorVersion: z.string().nullable(),
  payload: z.unknown(),
  confidence: z.number().nullable(),
  createdAt: z.coerce.date()
}).strict();

const WebSnapshotRowSchema = z.object({
  id: UuidSchema,
  webSourceId: UuidSchema,
  webSourceCheckId: UuidSchema,
  status: z.enum(["completed", "partial"]),
  manifestSha256: Sha256Schema,
  archiveSha256: Sha256Schema,
  capturedAt: CanonicalUtcTimestampSchema,
  metadata: z.unknown()
}).strict();

const WebSnapshotPageRowSchema = z.object({
  id: UuidSchema,
  webPageVersionId: UuidSchema,
  pageKey: z.string().trim().min(1).max(500),
  sourceUrl: z.string().url().max(2_000),
  sourceTitle: z.string().max(1_000).nullable(),
  contentSha256: Sha256Schema,
  semanticSha256: Sha256Schema,
  changeFingerprintSha256: Sha256Schema,
  capturedAt: CanonicalUtcTimestampSchema
}).strict();

const FinalStampRowSchema = z.object({
  finalStampProposalId: UuidSchema,
  proposalStatus: z.string(),
  finalizedAt: CanonicalUtcTimestampSchema.nullable(),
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
  documentStoragePath: z.string().min(1),
  documentSourceRights: z.string().min(1),
  documentSourceKind: SourceKindSchema,
  documentCapturedAt: CanonicalUtcTimestampSchema,
  documentCreatedAt: CanonicalUtcTimestampSchema,
  documentMetadata: z.unknown(),
  webSnapshot: WebSnapshotRowSchema.nullable(),
  webSnapshotPage: WebSnapshotPageRowSchema.nullable(),
  pageNumber: z.number().int().positive().nullable(),
  pageText: z.string().nullable(),
  pageArtifact: z.unknown().nullable(),
  artifacts: z.array(ArtifactSchema)
}).strict();

const ExistingSnapshotRowSchema = z.object({
  snapshotId: UuidSchema,
  finalStampProposalId: UuidSchema,
  finalDecisionId: UuidSchema,
  candidateId: UuidSchema,
  submittedByUserId: UuidSchema,
  sourceVersion: StableIdentifierSchema,
  idempotencyKey: StableIdentifierSchema,
  ingestionRunId: UuidSchema,
  sourcePageId: UuidSchema.nullable(),
  sourceDocumentId: UuidSchema,
  sourceDocumentKind: SourceKindSchema,
  sourceDocumentSha256: Sha256Schema,
  sourceDocumentCapturedAt: CanonicalUtcTimestampSchema,
  webSnapshotId: UuidSchema.nullable(),
  webSnapshotManifestSha256: Sha256Schema.nullable(),
  webSnapshotArchiveSha256: Sha256Schema.nullable(),
  webSnapshotPageId: UuidSchema.nullable(),
  webPageVersionId: UuidSchema.nullable(),
  envelope: ClimbingIngestCatalogEnvelopeSchema,
  envelopeCanonicalJson: z.string().min(1),
  envelopeSha256: Sha256Schema,
  evidence: z.object({
    schemaVersion: z.literal("climbing-ingest-catalog-snapshot-v1"),
    finalStamp: z.object({
      proposalId: UuidSchema,
      finalDecisionId: UuidSchema
    }).passthrough(),
    candidate: z.object({
      id: UuidSchema,
      ingestionRunId: UuidSchema
    }).passthrough(),
    sourceDocument: z.object({
      id: UuidSchema,
      sourceKind: SourceKindSchema,
      sha256: Sha256Schema,
      capturedAt: CanonicalUtcTimestampSchema
    }).passthrough(),
    webSnapshot: z.object({
      id: UuidSchema,
      manifestSha256: Sha256Schema,
      archiveSha256: Sha256Schema
    }).passthrough().nullable(),
    webSnapshotPage: z.object({
      id: UuidSchema,
      webPageVersionId: UuidSchema
    }).passthrough().nullable(),
    sourcePage: z.object({ id: UuidSchema }).passthrough().nullable(),
    selection: CatalogPublicationSelectionSchema
  }).passthrough(),
  evidenceCanonicalJson: z.string().min(1),
  evidenceSha256: Sha256Schema,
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

export class CatalogPublicationError extends Error {
  constructor(
    readonly code:
      | "not_found"
      | "not_finalized"
      | "unsupported_entity_type"
      | "invalid_mapping"
      | "snapshot_conflict"
      | "authentication_required"
      | "permission_denied"
      | "central_rejected"
      | "central_response_invalid",
    message: string
  ) {
    super(message);
    this.name = "CatalogPublicationError";
  }
}

export class CatalogProposalApiClient {
  constructor(
    private readonly platform: TopomareBrowserUpstream,
    private readonly rockdb: TopomareBrowserUpstream
  ) {}

  async authorizeSubmission(
    context: TopomareBrowserRequestContext
  ): Promise<CentralCatalogSubmissionAuthorization> {
    try {
      const session = await this.platform.requireSession(context);
      const projection = await this.platform.requireSubmissionAuthorization(context);
      requireTopomareIdentityMatch(session, projection);
      return projection;
    } catch (error) {
      if (error instanceof TopomareBrowserError && error.statusCode === 401) {
        throw new CatalogPublicationError("authentication_required", "Platform rejected the browser session.");
      }
      if (error instanceof TopomareBrowserError && error.statusCode === 403) {
        throw new CatalogPublicationError(
          "permission_denied",
          "Platform denied climbing_ingest.submit for this browser session."
        );
      }
      if (error instanceof TopomareBrowserError && error.code === "central_response_invalid") {
        throw new CatalogPublicationError(
          "central_response_invalid",
          "Platform returned an invalid Rockingest submission authorization."
        );
      }
      throw new CatalogPublicationError(
        "central_rejected",
        "Platform account authorization is unavailable or timed out."
      );
    }
  }

  async submit(
    envelopeInput: ClimbingIngestCatalogEnvelope,
    context: TopomareBrowserRequestContext
  ): Promise<CentralProposalResponse> {
    const envelope = ClimbingIngestCatalogEnvelopeSchema.parse(envelopeInput);
    requireBrowserMutationCsrf(context);

    let response: Response;
    try {
      response = await this.rockdb.fetch({
        method: "POST",
        pathAndQuery: ROCKDB_CATALOG_PROPOSALS_V1_PATH,
        context,
        body: canonicalJson(envelope),
        contentType: "application/json"
      });
    } catch (error) {
      if (error instanceof TopomareBrowserError && error.statusCode === 401) {
        throw new CatalogPublicationError("authentication_required", "RockDB rejected the browser session.");
      }
      if (error instanceof TopomareBrowserError && error.statusCode === 403) {
        throw new CatalogPublicationError("permission_denied", "RockDB denied Catalog proposal submission.");
      }
      throw new CatalogPublicationError("central_rejected", "RockDB is unavailable or timed out.");
    }
    const responseBody: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      const centralError = z.object({ error: z.string().optional(), message: z.string().optional() })
        .passthrough()
        .safeParse(responseBody);
      const detail = centralError.success
        ? centralError.data.message ?? centralError.data.error ?? `HTTP ${response.status}`
        : `HTTP ${response.status}`;
      throw new CatalogPublicationError("central_rejected", `RockDB rejected the proposal: ${detail}`);
    }
    const parsed = CentralProposalResponseSchema.safeParse(responseBody);
    if (!parsed.success) {
      throw new CatalogPublicationError("central_response_invalid", "RockDB returned an invalid proposal receipt.");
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

  /**
   * The shared Central contract retains the same-origin proposal mapping, but
   * the browser must never be able to author an ingest envelope. Permit that
   * mapping only as an exact, already-receipted replay of evidence sealed by
   * this service. Initial submission and lost-response reconciliation always
   * use submit(), which also records the local immutable receipt.
   */
  async exactReceiptedReplayBody(
    envelopeInput: unknown,
    browserContext: TopomareBrowserRequestContext
  ): Promise<string | null> {
    requireBrowserMutationCsrf(browserContext);
    const authorizationProjection = await this.catalogApi.authorizeSubmission(browserContext);
    const parsed = ClimbingIngestCatalogEnvelopeSchema.safeParse(envelopeInput);
    if (!parsed.success || parsed.data.submittedByUserId !== authorizationProjection.topomareUserId) {
      return null;
    }
    const envelopeCanonicalJson = canonicalJson(parsed.data);
    const client = await this.pool.connect();
    try {
      const result = await client.query(
        `
          SELECT 1
          FROM catalog_proposal_snapshots snapshot
          JOIN catalog_proposal_submission_receipts receipt
            ON receipt.snapshot_id = snapshot.id
          WHERE snapshot.submitted_by_topomare_user_id = $1
            AND snapshot.idempotency_key = $2
            AND snapshot.source_version = $3
            AND snapshot.envelope_canonical_json = $4
            AND snapshot.envelope_sha256 = $5
            AND snapshot.envelope_json = $4::jsonb
          LIMIT 1
        `,
        [
          authorizationProjection.topomareUserId,
          parsed.data.idempotencyKey,
          parsed.data.sourceVersion,
          envelopeCanonicalJson,
          sha256Utf8(envelopeCanonicalJson)
        ]
      );
      return result.rowCount === 1 ? envelopeCanonicalJson : null;
    } finally {
      client.release();
    }
  }

  async seal(proposalId: string, bodyInput: unknown, context: TopomareBrowserRequestContext, expectedActor: string) {
    UuidSchema.parse(proposalId);
    const body = CatalogPublicationRequestSchema.parse(bodyInput);
    requireBrowserMutationCsrf(context);
    const actor = await this.catalogApi.authorizeSubmission(context);
    if (actor.topomareUserId !== expectedActor) throw new CatalogPublicationError('central_response_invalid','Platform identity changed');
    const client = await this.pool.connect();
    try {
      await client.query('BEGIN');
      await client.query('SELECT pg_advisory_xact_lock(hashtextextended($1,0))',[proposalId]);
      const existing = await loadExistingSnapshot(client,proposalId);
      const publication = existing ? publicationFromExistingSnapshot(existing,proposalId,body,expectedActor)
        : await buildPublication(client,proposalId,body,expectedActor);
      const sealed = existing ?? await sealSnapshot(client,publication,expectedActor);
      await client.query('COMMIT');
      return {snapshotId:sealed.snapshotId,envelopeSha256:publication.envelopeSha256};
    } catch(error) { await client.query('ROLLBACK'); throw error; } finally { client.release(); }
  }

  async submit(
    finalStampProposalId: string,
    bodyInput: unknown,
    browserContext: TopomareBrowserRequestContext,
    expectedActorUserId?: string
  ): Promise<CatalogPublicationResult> {
    const proposalId = UuidSchema.parse(finalStampProposalId);
    const body = CatalogPublicationRequestSchema.parse(bodyInput);
    requireBrowserMutationCsrf(browserContext);
    // Resolve both identity and effective submit permission before acquiring any
    // local lock or sealing immutable evidence. The request body cannot author
    // the Topomare actor identity.
    const authorizationProjection = await this.catalogApi.authorizeSubmission(browserContext);
    const actorUserId = authorizationProjection.topomareUserId;
    if (expectedActorUserId !== undefined && actorUserId !== expectedActorUserId) {
      throw new CatalogPublicationError(
        "central_response_invalid",
        "Platform returned inconsistent Rockingest submission identities during one request."
      );
    }
    const client = await this.pool.connect();
    let transactionOpen = false;
    let advisoryLockHeld = false;
    try {
      await client.query("SELECT pg_advisory_lock(hashtextextended($1, 0))", [proposalId]);
      advisoryLockHeld = true;

      await client.query("BEGIN");
      transactionOpen = true;
      const existing = await loadExistingSnapshot(client, proposalId);
      const publication = existing
        ? publicationFromExistingSnapshot(existing, proposalId, body, actorUserId)
        : await buildPublication(client, proposalId, body, actorUserId);
      const sealed = existing ?? await sealSnapshot(client, publication, actorUserId);
      await client.query("COMMIT");
      transactionOpen = false;

      const central = await this.catalogApi.submit(publication.envelope, browserContext);
      if (central.payloadSha256 !== publication.envelopeSha256) {
        throw new CatalogPublicationError(
          "central_response_invalid",
          "RockDB receipt does not match the submitted immutable envelope."
        );
      }

      await client.query("BEGIN");
      transactionOpen = true;
      const stored = await loadExistingSnapshot(client, proposalId);
      if (stored === null || stored.snapshotId !== sealed.snapshotId) {
        throw new CatalogPublicationError("snapshot_conflict", "The sealed Catalog snapshot disappeared before receipt recording.");
      }
      const replayedPublication = publicationFromExistingSnapshot(stored, proposalId, body, actorUserId);
      if (replayedPublication.envelopeSha256 !== publication.envelopeSha256) {
        throw new CatalogPublicationError("snapshot_conflict", "The sealed Catalog envelope changed before receipt recording.");
      }
      await recordSubmissionReceipt(client, stored, central, actorUserId);
      await client.query("COMMIT");
      transactionOpen = false;
      return {
        snapshotId: stored.snapshotId,
        centralProposalId: central.id,
        centralState: central.state,
        envelopeSha256: publication.envelopeSha256,
        replayed: !central.created
      };
    } catch (error) {
      if (transactionOpen) {
        await client.query("ROLLBACK").catch(() => undefined);
      }
      throw error;
    } finally {
      if (advisoryLockHeld) {
        await client.query("SELECT pg_advisory_unlock(hashtextextended($1, 0))", [proposalId]).catch(() => undefined);
      }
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

function sha256Utf8(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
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
  sourceBinding: {
    ingestionRunId: string;
    sourcePageId: string | null;
    sourceDocumentId: string;
    sourceDocumentKind: z.infer<typeof SourceKindSchema>;
    sourceDocumentSha256: string;
    sourceDocumentCapturedAt: string;
    webSnapshotId: string | null;
    webSnapshotManifestSha256: string | null;
    webSnapshotArchiveSha256: string | null;
    webSnapshotPageId: string | null;
    webPageVersionId: string | null;
  };
}

async function buildPublication(
  client: QueryClient,
  finalStampProposalId: string,
  body: CatalogPublicationRequest,
  actorUserId: string
): Promise<BuiltPublication> {
  const result = await client.query(
    `
      SELECT
        p.id::text AS "finalStampProposalId",
        p.status AS "proposalStatus",
        to_char(p.finalized_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS "finalizedAt",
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
        d.storage_path AS "documentStoragePath",
        d.source_rights AS "documentSourceRights",
        d.source_kind AS "documentSourceKind",
        to_char(d.captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS "documentCapturedAt",
        to_char(d.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS "documentCreatedAt",
        d.metadata AS "documentMetadata",
        CASE WHEN ws.id IS NULL THEN NULL ELSE json_build_object(
          'id', ws.id::text,
          'webSourceId', ws.web_source_id::text,
          'webSourceCheckId', ws.web_source_check_id::text,
          'status', ws.status,
          'manifestSha256', ws.manifest_sha256,
          'archiveSha256', ws.archive_sha256,
          'capturedAt', to_char(ws.captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
          'metadata', ws.metadata_json
        ) END AS "webSnapshot",
        CASE WHEN wsp.id IS NULL THEN NULL ELSE json_build_object(
          'id', wsp.id::text,
          'webPageVersionId', wpv.id::text,
          'pageKey', wsp.page_key,
          'sourceUrl', wsp.source_url,
          'sourceTitle', wsp.source_title,
          'contentSha256', wpv.content_sha256,
          'semanticSha256', wpv.semantic_sha256,
          'changeFingerprintSha256', wpv.change_fingerprint_sha256,
          'capturedAt', to_char(wpv.captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
        ) END AS "webSnapshotPage",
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
      LEFT JOIN web_snapshots ws ON ws.source_document_id = d.id
      LEFT JOIN web_snapshot_pages wsp ON wsp.id = sp.web_snapshot_page_id
      LEFT JOIN web_page_versions wpv ON wpv.id = wsp.web_page_version_id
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
    typeof row.documentMetadata === "object"
    && row.documentMetadata !== null
    && !Array.isArray(row.documentMetadata)
    && Object.hasOwn(row.documentMetadata, "originalDeletedAt")
  ) {
    throw new CatalogPublicationError("not_finalized", "The immutable source bytes were deleted before Catalog sealing.");
  }
  if (row.documentSourceKind === "file_upload") {
    if (row.webSnapshot !== null || row.webSnapshotPage !== null) {
      throw new CatalogPublicationError("not_finalized", "File-upload evidence cannot be bound to a web snapshot.");
    }
  } else {
    if (
      row.webSnapshot === null
      || row.webSnapshot.archiveSha256 !== row.documentSha256
      || row.webSnapshot.capturedAt !== row.documentCapturedAt
      || (row.sourcePageId !== null && row.webSnapshotPage === null)
    ) {
      throw new CatalogPublicationError(
        "not_finalized",
        "Web-snapshot evidence is incomplete or does not match the immutable source document."
      );
    }
  }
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
    createdAt: artifact.createdAt.toISOString()
  }));
  const evidenceBase = {
    schemaVersion: "climbing-ingest-catalog-snapshot-v1" as const,
    finalStamp: {
      proposalId: row.finalStampProposalId,
      finalizedAt: row.finalizedAt,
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
      storagePath: row.documentStoragePath,
      sourceRights: row.documentSourceRights,
      sourceKind: row.documentSourceKind,
      capturedAt: row.documentCapturedAt,
      createdAt: row.documentCreatedAt
    },
    webSnapshot: row.webSnapshot
      ? {
          id: row.webSnapshot.id,
          webSourceId: row.webSnapshot.webSourceId,
          webSourceCheckId: row.webSnapshot.webSourceCheckId,
          status: row.webSnapshot.status,
          manifestSha256: row.webSnapshot.manifestSha256,
          archiveSha256: row.webSnapshot.archiveSha256,
          capturedAt: row.webSnapshot.capturedAt,
          metadata: row.webSnapshot.metadata
        }
      : null,
    webSnapshotPage: row.webSnapshotPage
      ? {
          id: row.webSnapshotPage.id,
          webPageVersionId: row.webSnapshotPage.webPageVersionId,
          pageKey: row.webSnapshotPage.pageKey,
          sourceUrl: row.webSnapshotPage.sourceUrl,
          sourceTitle: row.webSnapshotPage.sourceTitle,
          contentSha256: row.webSnapshotPage.contentSha256,
          semanticSha256: row.webSnapshotPage.semanticSha256,
          changeFingerprintSha256: row.webSnapshotPage.changeFingerprintSha256,
          capturedAt: row.webSnapshotPage.capturedAt
        }
      : null,
    sourcePage: row.sourcePageId
      ? {
          id: row.sourcePageId,
          pageNumber: row.pageNumber,
          textSha256: sha256(row.pageText ?? ""),
          artifact: row.pageArtifact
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
    submittedByUserId: actorUserId,
    changes: [catalogChange(row.candidateId, reviewedPayload, body.selection)],
    provenance: [{
      kind: "SOURCE_DOCUMENT",
      reference: `sha256:${row.documentSha256}`,
      citation: canonicalJson({
        candidateId: row.candidateId,
        finalStampProposalId: row.finalStampProposalId,
        sourceDocumentId: row.sourceDocumentId,
        sourceKind: row.documentSourceKind,
        sourceCapturedAt: row.documentCapturedAt,
        sourcePageId: row.sourcePageId,
        pageNumber: row.pageNumber,
        webSnapshotId: row.webSnapshot?.id ?? null,
        webSnapshotManifestSha256: row.webSnapshot?.manifestSha256 ?? null,
        webSnapshotArchiveSha256: row.webSnapshot?.archiveSha256 ?? null,
        webSnapshotPageId: row.webSnapshotPage?.id ?? null,
        webPageVersionId: row.webSnapshotPage?.webPageVersionId ?? null,
        evidenceSha256
      }),
      observedAt: row.documentCapturedAt
    }]
  });
  return {
    finalStampProposalId: row.finalStampProposalId,
    finalDecisionId: row.finalDecisionId,
    candidateId: row.candidateId,
    envelope,
    envelopeSha256: sha256(envelope),
    evidence: evidenceBase,
    evidenceSha256,
    sourceBinding: {
      ingestionRunId: row.ingestionRunId,
      sourcePageId: row.sourcePageId,
      sourceDocumentId: row.sourceDocumentId,
      sourceDocumentKind: row.documentSourceKind,
      sourceDocumentSha256: row.documentSha256,
      sourceDocumentCapturedAt: row.documentCapturedAt,
      webSnapshotId: row.webSnapshot?.id ?? null,
      webSnapshotManifestSha256: row.webSnapshot?.manifestSha256 ?? null,
      webSnapshotArchiveSha256: row.webSnapshot?.archiveSha256 ?? null,
      webSnapshotPageId: row.webSnapshotPage?.id ?? null,
      webPageVersionId: row.webSnapshotPage?.webPageVersionId ?? null
    }
  };
}

async function loadExistingSnapshot(client: QueryClient, finalStampProposalId: string) {
  const result = await client.query(
    `
      SELECT
        s.id::text AS "snapshotId",
        s.final_stamp_proposal_id::text AS "finalStampProposalId",
        s.final_decision_id::text AS "finalDecisionId",
        s.candidate_entity_id::text AS "candidateId",
        s.submitted_by_topomare_user_id::text AS "submittedByUserId",
        s.source_version AS "sourceVersion",
        s.idempotency_key AS "idempotencyKey",
        s.ingestion_run_id::text AS "ingestionRunId",
        s.source_page_id::text AS "sourcePageId",
        s.source_document_id::text AS "sourceDocumentId",
        s.source_document_kind AS "sourceDocumentKind",
        s.source_document_sha256 AS "sourceDocumentSha256",
        to_char(s.source_document_captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS "sourceDocumentCapturedAt",
        s.web_snapshot_id::text AS "webSnapshotId",
        s.web_snapshot_manifest_sha256 AS "webSnapshotManifestSha256",
        s.web_snapshot_archive_sha256 AS "webSnapshotArchiveSha256",
        s.web_snapshot_page_id::text AS "webSnapshotPageId",
        s.web_page_version_id::text AS "webPageVersionId",
        s.envelope_json AS envelope,
        s.envelope_canonical_json AS "envelopeCanonicalJson",
        s.envelope_sha256 AS "envelopeSha256",
        s.evidence_json AS evidence,
        s.evidence_canonical_json AS "evidenceCanonicalJson",
        s.evidence_sha256 AS "evidenceSha256",
        r.central_proposal_id::text AS "centralProposalId",
        r.central_state AS "centralState",
        r.central_payload_sha256 AS "centralPayloadSha256",
        r.central_created AS "centralCreated"
      FROM catalog_proposal_snapshots s
      LEFT JOIN catalog_proposal_submission_receipts r ON r.snapshot_id = s.id
      WHERE s.final_stamp_proposal_id = $1
    `,
    [finalStampProposalId]
  );
  return result.rowCount ? ExistingSnapshotRowSchema.parse(result.rows[0]) : null;
}

function publicationFromExistingSnapshot(
  snapshot: z.infer<typeof ExistingSnapshotRowSchema>,
  requestedFinalStampProposalId: string,
  body: CatalogPublicationRequest,
  actorUserId: string
): BuiltPublication {
  const expectedIdempotencyKey = `climbing-ingest:final-stamp:${requestedFinalStampProposalId}`;
  const expectedSourceVersion = `review:${requestedFinalStampProposalId}:sha256:${snapshot.evidenceSha256}`;
  let citationInput: unknown = null;
  try {
    citationInput = JSON.parse(snapshot.envelope.provenance[0]?.citation ?? "null");
  } catch {
    citationInput = null;
  }
  const citation = z.object({
    candidateId: UuidSchema,
    finalStampProposalId: UuidSchema,
    sourceDocumentId: UuidSchema,
    sourceKind: SourceKindSchema,
    sourceCapturedAt: CanonicalUtcTimestampSchema,
    sourcePageId: UuidSchema.nullable(),
    pageNumber: z.number().int().positive().nullable(),
    webSnapshotId: UuidSchema.nullable(),
    webSnapshotManifestSha256: Sha256Schema.nullable(),
    webSnapshotArchiveSha256: Sha256Schema.nullable(),
    webSnapshotPageId: UuidSchema.nullable(),
    webPageVersionId: UuidSchema.nullable(),
    evidenceSha256: Sha256Schema
  }).strict().safeParse(citationInput);
  if (
    snapshot.finalStampProposalId !== requestedFinalStampProposalId
    || snapshot.submittedByUserId !== actorUserId
    || snapshot.idempotencyKey !== expectedIdempotencyKey
    || snapshot.sourceVersion !== expectedSourceVersion
    || canonicalJson(snapshot.evidence.selection) !== canonicalJson(body.selection)
    || canonicalJson(snapshot.envelope) !== snapshot.envelopeCanonicalJson
    || canonicalJson(snapshot.evidence) !== snapshot.evidenceCanonicalJson
    || sha256Utf8(snapshot.envelopeCanonicalJson) !== snapshot.envelopeSha256
    || sha256Utf8(snapshot.evidenceCanonicalJson) !== snapshot.evidenceSha256
    || snapshot.envelope.submittedByUserId !== actorUserId
    || snapshot.envelope.idempotencyKey !== expectedIdempotencyKey
    || snapshot.envelope.sourceVersion !== expectedSourceVersion
    || snapshot.envelope.sourceRecordId !== `candidate:${snapshot.candidateId}`
    || snapshot.evidence.finalStamp.proposalId !== requestedFinalStampProposalId
    || snapshot.evidence.finalStamp.finalDecisionId !== snapshot.finalDecisionId
    || snapshot.evidence.candidate.id !== snapshot.candidateId
    || snapshot.evidence.candidate.ingestionRunId !== snapshot.ingestionRunId
    || snapshot.evidence.sourcePage?.id !== (snapshot.sourcePageId ?? undefined)
    || snapshot.evidence.sourceDocument.id !== snapshot.sourceDocumentId
    || snapshot.evidence.sourceDocument.sourceKind !== snapshot.sourceDocumentKind
    || snapshot.evidence.sourceDocument.sha256 !== snapshot.sourceDocumentSha256
    || snapshot.evidence.sourceDocument.capturedAt !== snapshot.sourceDocumentCapturedAt
    || snapshot.evidence.webSnapshot?.id !== (snapshot.webSnapshotId ?? undefined)
    || snapshot.evidence.webSnapshot?.manifestSha256 !== (snapshot.webSnapshotManifestSha256 ?? undefined)
    || snapshot.evidence.webSnapshot?.archiveSha256 !== (snapshot.webSnapshotArchiveSha256 ?? undefined)
    || snapshot.evidence.webSnapshotPage?.id !== (snapshot.webSnapshotPageId ?? undefined)
    || snapshot.evidence.webSnapshotPage?.webPageVersionId !== (snapshot.webPageVersionId ?? undefined)
    || !citation.success
    || citation.data.candidateId !== snapshot.candidateId
    || citation.data.finalStampProposalId !== requestedFinalStampProposalId
    || citation.data.sourceDocumentId !== snapshot.sourceDocumentId
    || citation.data.sourceKind !== snapshot.sourceDocumentKind
    || citation.data.sourceCapturedAt !== snapshot.sourceDocumentCapturedAt
    || citation.data.sourcePageId !== snapshot.sourcePageId
    || citation.data.webSnapshotId !== snapshot.webSnapshotId
    || citation.data.webSnapshotManifestSha256 !== snapshot.webSnapshotManifestSha256
    || citation.data.webSnapshotArchiveSha256 !== snapshot.webSnapshotArchiveSha256
    || citation.data.webSnapshotPageId !== snapshot.webSnapshotPageId
    || citation.data.webPageVersionId !== snapshot.webPageVersionId
    || citation.data.evidenceSha256 !== snapshot.evidenceSha256
  ) {
    throw new CatalogPublicationError(
      "snapshot_conflict",
      "This final stamp is already sealed with a different publisher, selection, or envelope."
    );
  }
  return {
    finalStampProposalId: snapshot.finalStampProposalId,
    finalDecisionId: snapshot.finalDecisionId,
    candidateId: snapshot.candidateId,
    envelope: snapshot.envelope,
    envelopeSha256: snapshot.envelopeSha256,
    evidence: snapshot.evidence,
    evidenceSha256: snapshot.evidenceSha256,
    sourceBinding: {
      ingestionRunId: snapshot.ingestionRunId,
      sourcePageId: snapshot.sourcePageId,
      sourceDocumentId: snapshot.sourceDocumentId,
      sourceDocumentKind: snapshot.sourceDocumentKind,
      sourceDocumentSha256: snapshot.sourceDocumentSha256,
      sourceDocumentCapturedAt: snapshot.sourceDocumentCapturedAt,
      webSnapshotId: snapshot.webSnapshotId,
      webSnapshotManifestSha256: snapshot.webSnapshotManifestSha256,
      webSnapshotArchiveSha256: snapshot.webSnapshotArchiveSha256,
      webSnapshotPageId: snapshot.webSnapshotPageId,
      webPageVersionId: snapshot.webPageVersionId
    }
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
        ingestion_run_id,
        source_page_id,
        source_document_id,
        source_document_kind,
        source_document_sha256,
        source_document_captured_at,
        web_snapshot_id,
        web_snapshot_manifest_sha256,
        web_snapshot_archive_sha256,
        web_snapshot_page_id,
        web_page_version_id,
        submitted_by_topomare_user_id,
        source_version,
        idempotency_key,
        envelope_json,
        envelope_canonical_json,
        envelope_sha256,
        evidence_json,
        evidence_canonical_json,
        evidence_sha256
      ) VALUES (
        $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
        $13, $14, $15, $16, $17, $18::jsonb, $19, $20, $21::jsonb, $22, $23
      )
      RETURNING id::text AS "snapshotId"
    `,
    [
      publication.finalStampProposalId,
      publication.finalDecisionId,
      publication.candidateId,
      publication.sourceBinding.ingestionRunId,
      publication.sourceBinding.sourcePageId,
      publication.sourceBinding.sourceDocumentId,
      publication.sourceBinding.sourceDocumentKind,
      publication.sourceBinding.sourceDocumentSha256,
      publication.sourceBinding.sourceDocumentCapturedAt,
      publication.sourceBinding.webSnapshotId,
      publication.sourceBinding.webSnapshotManifestSha256,
      publication.sourceBinding.webSnapshotArchiveSha256,
      publication.sourceBinding.webSnapshotPageId,
      publication.sourceBinding.webPageVersionId,
      actorUserId,
      publication.envelope.sourceVersion,
      publication.envelope.idempotencyKey,
      canonicalJson(publication.envelope),
      canonicalJson(publication.envelope),
      publication.envelopeSha256,
      canonicalJson(publication.evidence),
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
    finalStampProposalId: publication.finalStampProposalId,
    finalDecisionId: publication.finalDecisionId,
    candidateId: publication.candidateId,
    submittedByUserId: actorUserId,
    sourceVersion: publication.envelope.sourceVersion,
    idempotencyKey: publication.envelope.idempotencyKey,
    ...publication.sourceBinding,
    envelope: publication.envelope,
    envelopeCanonicalJson: canonicalJson(publication.envelope),
    envelopeSha256: publication.envelopeSha256,
    evidence: publication.evidence,
    evidenceCanonicalJson: canonicalJson(publication.evidence),
    evidenceSha256: publication.evidenceSha256,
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
      throw new CatalogPublicationError("snapshot_conflict", "RockDB replay does not match the immutable local receipt.");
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
  buildPublication,
  sealSnapshot
};
