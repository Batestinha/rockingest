import { SIGNED_OUT_EVENT, loginUrl, observedFetch, resetLoginAttempt } from "./browser-auth.js";
import { z } from "zod";
import { MAX_SOURCE_UPLOAD_BYTES, SourceUploadStatusSchema, type SourceUploadStatus } from "@topomare/rockingest-core";
import { ClimbProposalListSchema, ClimbProposalDetailSchema, ClimbProposalDecisionReceiptSchema, ClimbProposalEditReceiptSchema,
  type ClimbProposalDecisionInput, type ClimbProposalEditInput } from "@topomare/rockingest-core";
import { SourceGroupDecisionResultSchema, type SourceGroupDecisionInput } from "@topomare/rockingest-core";
import { hashSourceUpload } from "./uploadManifest.js";
import {SourceClimbLedgerSchema,SourceOverviewV2Schema,FactWorkspaceSchema,FactEvidenceDetailSchema,FactDecisionInputSchema,SourceDefaultsSchema,ProcessingHistorySchema,ProcessingChangesSchema,ProcessingActivitySchema,
  ModelSettingsSchema,TaskRoutingInputSchema,SourceDefaultsInputSchema,RoutingPreviewSchema,ModelResultsSchema,
  NativeSettingsSchema,AgentConnectionInputSchema,SourceCategorySchema,SourceCategoryListSchema,
  SourceCategoryAssignmentSchema,type SourceCategoryInput} from '@topomare/rockingest-core';
import { CatalogReferenceCharacteristicSchema } from "./catalogReferences.js";

export const archiveWorkspace = typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('workspace') === 'archive';
const WORKSPACE = archiveWorkspace ? "/api/archive/v1" : "/api/workspace/v1";
export const MAX_UPLOAD_BYTES = MAX_SOURCE_UPLOAD_BYTES;
export const ACCEPTED_UPLOAD_TYPES = [
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
  "image/tiff",
  "image/bmp", "application/zip", "application/x-7z-compressed", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
] as const;

const UuidSchema = z.string().uuid();
const IsoDateSchema = z.string().datetime({ offset: true });
const NullableIsoDateSchema = IsoDateSchema.nullable();
const VisibilitySchema = z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]);
const PaginationSchema = z.object({
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  total: z.number().int().nonnegative()
}).strict();
const LooseRecordSchema = z.record(z.string(), z.unknown());

export const SessionSchema = z.object({
  authenticated: z.literal(true),
  user: z.object({ id: UuidSchema, displayName: z.string().min(1) }).strict()
}).strict();

export const SourceTopoSummarySchema=z.object({
  state:z.enum(['processing','failed','needs_attention','completed','review']),revisionId:UuidSchema.nullable(),
  revisionCurrent:z.boolean(),reviewStatus:z.enum(['approved','pending']),recordCount:z.number().int().nonnegative(),
  routeRows:z.number().int().nonnegative(),issueCount:z.number().int().nonnegative(),
  job:z.object({id:UuidSchema,state:z.enum(['queued','running','passes_complete','finalizing','succeeded','failed']),
    completedPages:z.number().int().nonnegative(),totalPages:z.number().int().positive(),errorCode:z.string().nullable()}).strict().nullable()
}).strict();
export const SourceQueueItemSchema = z.object({
  sourceId: UuidSchema, sourceKind: z.enum(["file","web"]), displayName: z.string(),
  sourceUrl: z.string().nullable(), documentId: UuidSchema.nullable(), cycleId: UuidSchema.nullable(),
  cycleState: z.string().nullable(), monitorState: z.string().nullable(),
  status: z.enum(["processing","needs_attention","review","completed","suspended","ended","failed","removed"]),
  snapshotCount: z.number().int().nonnegative(), createdAt: IsoDateSchema,
  topo:SourceTopoSummarySchema.nullable().optional(),
  activity:z.object({preparedPages:z.number().int().nonnegative(),totalPages:z.number().int().nonnegative().nullable(),
    runStatus:z.string().nullable(),aiReviewed:z.number().int().nonnegative(),aiRunning:z.number().int().nonnegative(),
    aiQueued:z.number().int().nonnegative(),aiRateLimited:z.number().int().nonnegative(),
    aiFailed:z.number().int().nonnegative()}).strict().nullable().optional()
}).strict();
export const SourceQueuePageSchema = z.object({items:z.array(SourceQueueItemSchema),total:z.number().int().nonnegative(),pollAfterMs:z.number()}).strict();
export const SourceSettingsSchema=z.object({
  readiness:z.object({status:z.enum(["ready","degraded","unknown"]),lastCheckedAt:NullableIsoDateSchema,
    errorCode:z.string().nullable()}).strict(),
  installed:z.object({accountFingerprint:z.string(),installedAt:IsoDateSchema}).strict().nullable()
}).strict();
export const SourceDetailSchema = z.object({
  source:z.object({kind:z.enum(["file","web"]),id:UuidSchema,displayName:z.string().optional(),documentId:UuidSchema.nullable(),
    currentDocumentId:UuidSchema.nullable(),monitorState:z.string().nullable(),snapshotStatus:z.string().nullable(),
    latestCheckStatus:z.string().nullable(),latestCheckError:z.string().nullable()}).strict(),
  cycle:z.object({id:UuidSchema,state:z.enum(["active","suspended","ended"]),runStatus:z.string(),createdAt:IsoDateSchema}).strict().nullable(),
  cycles:z.array(z.object({id:UuidSchema,state:z.enum(["active","suspended","ended"]),runStatus:z.string(),createdAt:IsoDateSchema}).strict()),
  currentCycleId:UuidSchema.nullable(),
  topo:SourceTopoSummarySchema.nullable().optional(),
  ingestion:z.object({completedPages:z.number().int().nonnegative(),totalPages:z.number().int().nonnegative().nullable(),
    checkpointAt:NullableIsoDateSchema}).strict().nullable().optional(),
  copyReady:z.boolean(),
  workflowBlockers:z.array(z.string()),
  issues:z.array(z.object({id:UuidSchema,pageId:UuidSchema.nullable(),candidateId:UuidSchema.nullable(),
    kind:z.string(),findingType:z.string().nullable(),rationale:z.string(),citedText:z.string().nullable(),
    evidence:z.unknown().nullable()}).strict()),
  coverageIssues:z.array(z.object({pageId:UuidSchema,tableKey:z.string(),rowIndex:z.number().int(),
    sourceText:z.string(),sourceName:z.string(),code:z.enum(["missing_route_row","duplicate_route_row","wrong_route_name",
      "wrong_route_grade","wrong_route_kind","missing_route_context","missing_route_columns"]),
    candidateIds:z.array(UuidSchema)}).strict()),
  revision:z.string().regex(/^[a-f0-9]{64}$/u).nullable(),
  pages:z.array(z.object({id:UuidSchema,pageNumber:z.number().int(),sourceUrl:z.string().nullable(),text:z.string(),imageUrl:z.string().nullable(),
    sourceTables:z.array(z.unknown()),
    evidenceSha256:z.string(),proposedOutputSha256:z.string(),decision:z.enum(["approved","sent_back","pending"]),feedbackPrompt:z.string().nullable(),
    decisionActorId:UuidSchema.nullable(),
    runtimeReview:z.object({jobId:UuidSchema,state:z.enum(['queued','running','rate_limited','succeeded','failed','cancelled']),
      errorCode:z.string().nullable(),retryable:z.boolean(),automaticRetry:z.boolean().default(false),
      automaticRetryPending:z.boolean().default(false)}).strict().nullable().optional(),
    topoFacts:z.array(z.object({key:z.string(),kind:z.string(),sourceUnitKey:z.string(),fields:LooseRecordSchema,
      citations:LooseRecordSchema,extraction:z.string()}).strict()).optional(),
    topoReview:z.object({visualStatus:z.enum(['verified','needs_correction','pending']),reviewerUserId:UuidSchema.nullable()}).strict().nullable().optional(),
    facts:z.array(z.object({id:UuidSchema,entityType:z.string(),displayName:z.string().nullable(),payload:z.unknown(),citations:z.unknown(),proposalStatus:z.string().nullable(),
      agentReview:z.object({status:z.string(),decision:z.string(),rationale:z.string(),checkedCitations:z.boolean(),riskClass:z.string(),requiresHuman:z.boolean()}).strict().nullable().optional(),
      requiredParentFactIds:z.array(UuidSchema)}).strict()),
    unresolvedFacts:z.array(z.object({id:UuidSchema,entityType:z.string(),displayName:z.string().nullable(),payload:z.unknown(),citations:z.unknown(),
      proposalStatus:z.string().nullable(),agentReview:z.object({status:z.string(),decision:z.string(),rationale:z.string(),checkedCitations:z.boolean(),riskClass:z.string(),requiresHuman:z.boolean()}).strict().nullable().optional()}).strict())}).strict()),
  timeline:z.array(z.object({id:UuidSchema,kind:z.string(),at:IsoDateSchema,details:z.unknown()}).strict()),
  snapshots:z.array(z.object({id:UuidSchema,documentId:UuidSchema.nullable(),capturedAt:IsoDateSchema,archiveSha256:z.string().nullable(),status:z.string(),purgeReason:z.string().nullable()}).strict()),
  snapshotTotal:z.number().int().nonnegative(),
  batches:z.array(z.object({id:UuidSchema,total:z.number().int(),succeeded:z.number().int()}).strict()),
  grouping:z.object({revision:z.number().int(),groups:z.unknown()}).strict().nullable().optional(),
  reviewSetSha256:z.string().nullable().optional(),readiness:z.object({ready:z.boolean(),
    processing:z.boolean(),blockers:z.array(z.string()),publishableCount:z.number().int().nonnegative()}).strict().nullable().optional(),
  purgeReceipt:z.object({reason:z.string(),deletion:z.unknown(),created_at:IsoDateSchema}).strict().nullable().optional()
  ,retired:z.object({id:UuidSchema,created_at:IsoDateSchema}).strict().nullable()
}).strict();
export type SourceQueueItem = z.infer<typeof SourceQueueItemSchema>;
export type SourceDetail = z.infer<typeof SourceDetailSchema>;
export type SourceSettingsStatus = z.infer<typeof SourceSettingsSchema>;

function authorizationSchema(permissionKey: string) {
  return z.object({
    schemaVersion: z.literal(1),
    authorized: z.literal(true),
    applicationKey: z.literal("climbing-ingest"),
    permissionKey: z.literal(permissionKey),
    topomareUserId: UuidSchema,
    accountStatus: z.literal("ACTIVE")
  }).strict();
}

export const ReviewAuthorizationSchema = authorizationSchema("climbing_ingest.review");
export const ViewAuthorizationSchema = authorizationSchema("climbing_ingest.view");
export const OperationAuthorizationSchema = authorizationSchema("climbing_ingest.operate");
export const SubmissionAuthorizationSchema = authorizationSchema("climbing_ingest.submit");
export const ConfigurationAuthorizationSchema = authorizationSchema("climbing_ingest.configure");

export const WorkspaceSummarySchema = z.object({
  summary: z.object({
    fileSources: z.number().int().nonnegative(),
    webSources: z.number().int().nonnegative(),
    activeIngestionRuns: z.number().int().nonnegative(),
    activeWebChecks: z.number().int().nonnegative(),
    activeCodexJobs: z.number().int().nonnegative(),
    awaitingFinalStamp: z.number().int().nonnegative(),
    submissions: z.number().int().nonnegative(),
    failures: z.number().int().nonnegative()
  }).strict(),
  pollAfterMs: z.union([z.literal(5000), z.literal(30000)])
}).strict();

const WorkflowPhaseSchema = z.enum([
  "not_started", "queued", "active", "complete", "failed", "paused", "awaiting_action", "rate_limited"
]);
export const SourceWorkflowSchema = z.object({
  sourceId: UuidSchema,
  sourceKind: z.enum(["file", "web"]),
  displayName: z.string(),
  sourceUrl: z.string().nullable(),
  documentId: UuidSchema.nullable(),
  latestDocumentId: UuidSchema.nullable().optional(),
  runId: UuidSchema.nullable().optional(),
  evidenceReview: z.object({
    sourceDocumentId: UuidSchema, status: z.enum(["current", "truncated", "unavailable"]), totalSubjects: z.number().int().nonnegative(), checkedSubjects: z.number().int().nonnegative(),
    currentApproved: z.number().int().nonnegative(), pending: z.number().int().nonnegative(), stale: z.number().int().nonnegative(), blocked: z.number().int().nonnegative(),
    unclusteredCandidates: z.number().int().nonnegative(), truncated: z.boolean(), complete: z.boolean(), currentApprovedPublishable: z.number().int().nonnegative(),
    pendingPublication: z.number().int().nonnegative(), submitted: z.number().int().nonnegative(), publicationComplete: z.boolean(),
    pendingEvidenceImports: z.number().int().nonnegative(), uninterpretedEvidenceItems: z.number().int().nonnegative()
  }).strict().optional(),
  phases: z.object({
    capture: WorkflowPhaseSchema,
    parse: WorkflowPhaseSchema,
    codex: WorkflowPhaseSchema,
    humanReview: WorkflowPhaseSchema,
    submission: WorkflowPhaseSchema
  }).strict(),
  counts: z.object({
    pages: z.number().int().nonnegative(),
    candidates: z.number().int().nonnegative(),
    codexQueued: z.number().int().nonnegative(),
    codexRunning: z.number().int().nonnegative(),
    awaitingFinalStamp: z.number().int().nonnegative(),
    finalStamped: z.number().int().nonnegative(),
    submissions: z.number().int().nonnegative()
  }).strict(),
  currentActivity: z.string(),
  errorCode: z.string().nullable(),
  nextAction: z.string(),
  active: z.boolean(),
  pollAfterMs: z.union([z.literal(5000), z.literal(30000)]),
  timestamps: z.object({
    createdAt: IsoDateSchema,
    updatedAt: IsoDateSchema,
    lastActivityAt: IsoDateSchema,
    nextScheduledAt: NullableIsoDateSchema
  }).strict()
}).strict();
export const WorkflowStatusPageSchema = z.object({
  sources: z.array(SourceWorkflowSchema),
  active: z.boolean(),
  pollAfterMs: z.union([z.literal(5000), z.literal(30000)]),
  pagination: PaginationSchema
}).strict();

const IngestionRunSchema = z.object({
  id: UuidSchema,
  status: z.string(),
  createdAt: IsoDateSchema,
  startedAt: NullableIsoDateSchema.optional(),
  completedAt: NullableIsoDateSchema.optional(),
  errorMessage: z.string().nullable().optional()
}).passthrough();
export const SourceDocumentSchema = z.object({
  id: UuidSchema,
  originalFilename: z.string().min(1),
  mediaType: z.string().min(1),
  sha256: z.string().regex(/^[a-f0-9]{64}$/u),
  sourceRights: z.string(),
  sourceKind: z.string(),
  status: z.string(),
  originalAvailable: z.boolean().optional(),
  originalDeletedAt: z.string().nullable().optional(),
  pageCount: z.number().int().nonnegative().optional(),
  candidateCount: z.number().int().nonnegative().optional(),
  ingestionRuns: z.array(IngestionRunSchema).optional(),
  createdAt: IsoDateSchema,
  updatedAt: IsoDateSchema
}).passthrough();
export const DocumentPageSchema = z.object({
  id: UuidSchema,
  sourceDocumentId: UuidSchema,
  ingestionRunId: UuidSchema,
  pageNumber: z.number().int().positive(),
  sourceUrl: z.string().nullable().optional(),
  sourceTitle: z.string().nullable().optional(),
  imageUrl: z.string().nullable(),
  textPreview: z.string(),
  artifact: z.unknown(),
  renderedTables: z.array(z.unknown()),
  createdAt: IsoDateSchema
}).passthrough();
const DocumentListSchema = z.object({ documents: z.array(SourceDocumentSchema), pagination: PaginationSchema }).strict();
const DocumentPagesSchema = z.object({
  ingestionRun: IngestionRunSchema.nullable(),
  pages: z.array(DocumentPageSchema),
  pagination: PaginationSchema
}).strict();
const DocumentMutationSchema = z.object({
  document: SourceDocumentSchema,
  ingestionRun: IngestionRunSchema.nullable(),
  reusedExisting: z.boolean().optional()
}).passthrough();

const CaptureReceiptSchema = z.object({capture:z.object({id:UuidSchema,filename:z.string(),state:z.string()}).passthrough(),
  preparation:z.object({status:z.string(),recipeVersion:z.string()}).strict(),
  generation:z.object({id:UuidSchema,ordinal:z.number().int().positive(),
    state:z.enum(['provisional','testing_improvement','finalizing','final','needs_review','superseded'])}).strict().optional(),
  document:z.null(),ingestionRun:z.null(),verifiedSha256:z.string()}).strict();

export const WebSourceSchema = z.object({
  id: UuidSchema,
  displayName: z.string(),
  startUrl: z.string().url(),
  normalizedUrl: z.string().url(),
  monitoringStatus: z.enum(["active", "paused", "archived"]),
  checkIntervalMinutes: z.number().int().positive(),
  crawlConfig: LooseRecordSchema,
  sourceRights: z.string(),
  lastCheckedAt: NullableIsoDateSchema,
  nextCheckAt: NullableIsoDateSchema,
  latestCheckStatus: z.string().nullable().optional(),
  latestSnapshotStatus: z.string().nullable().optional(),
  latestSnapshotCapturedAt: NullableIsoDateSchema.optional(),
  latestSnapshotId: UuidSchema.nullable().optional(),
  checkCount: z.number().int().nonnegative().optional(),
  snapshotCount: z.number().int().nonnegative().optional(),
  changeCount: z.number().int().nonnegative().optional(),
  createdAt: IsoDateSchema,
  updatedAt: IsoDateSchema
}).passthrough();
const WebSourceListSchema = z.object({ webSources: z.array(WebSourceSchema), pagination: PaginationSchema }).strict();
const WebSourceMutationSchema = z.object({ webSource: WebSourceSchema }).passthrough();
const GenericItemSchema = LooseRecordSchema;
const HistorySchemas = {
  checks: z.object({ checks: z.array(GenericItemSchema), pagination: PaginationSchema }).strict(),
  snapshots: z.object({ snapshots: z.array(GenericItemSchema), pagination: PaginationSchema }).strict(),
  changes: z.object({ changes: z.array(GenericItemSchema), pagination: PaginationSchema }).strict()
};

const ReviewSourceDocumentSchema = z.object({
  id: UuidSchema,
  originalFilename: z.string().min(1),
  mediaType: z.string().min(1),
  status: z.string().min(1)
}).strict();
const ReviewSourcePageSchema = z.object({
  id: UuidSchema,
  pageNumber: z.number().int().positive(),
  imageUrl: z.string().nullable(),
  textPreview: z.string(),
  artifact: z.unknown()
}).strict();
const ReviewCandidateSchema = z.object({
  id: UuidSchema,
  sourceDocumentId: UuidSchema,
  sourcePageId: UuidSchema.nullable(),
  entityType: z.string().min(1),
  displayName: z.string().nullable(),
  rawPayload: z.unknown(),
  normalizedPayload: z.unknown(),
  sourceCitations: z.array(z.unknown()),
  confidence: z.number().nullable(),
  reviewState: z.string().min(1),
  sourceDocument: ReviewSourceDocumentSchema,
  sourcePage: ReviewSourcePageSchema.nullable()
}).strict();
export const ReviewProposalSchema = z.object({
  id: UuidSchema,
  candidateId: UuidSchema,
  status: z.enum(["proposed", "applied", "refused", "blocked"]),
  requestedDecision: z.string().min(1),
  appliedDecision: z.string().nullable(),
  proposedDecision: z.unknown(),
  editedPayload: z.unknown().nullable(),
  rationale: z.string(),
  checkedCitations: z.boolean(),
  riskClass: z.enum(["low", "medium", "high"]),
  requiresHuman: z.boolean(),
  confidence: z.number().nullable(),
  safetyReport: z.unknown(),
  reviewerName: z.string().min(1),
  refusalAction: z.string().nullable(),
  refusalPrompt: z.string().nullable(),
  createdAt: IsoDateSchema,
  finalizedAt: NullableIsoDateSchema,
  submissionReceipt: z.object({
    snapshotId: UuidSchema,
    centralProposalId: UuidSchema,
    centralState: z.enum(["SUBMITTED", "IN_REVIEW", "CHANGES_REQUESTED", "ACCEPTED", "REJECTED", "WITHDRAWN"]),
    envelopeSha256: z.string().regex(/^[a-f0-9]{64}$/u),
    centralPayloadSha256: z.string().regex(/^[a-f0-9]{64}$/u),
    centralCreated: z.boolean(),
    submittedAt: IsoDateSchema
  }).strict().nullable(),
  candidate: ReviewCandidateSchema
}).strict();
export const ReviewProposalPageSchema = z.object({ proposals: z.array(ReviewProposalSchema), pagination: PaginationSchema }).strict();

const CatalogBreadcrumbSchema = z.object({
  id: UuidSchema,
  entityKind: z.enum(["PLACE", "ROUTE"]),
  placeKind: z.enum(["REGION", "AREA", "CRAG", "SECTOR", "WALL", "BOULDER"]).optional(),
  name: z.string().min(1)
}).strict();
export const CatalogSearchResultSchema = z.object({
  id: UuidSchema,
  entityKind: z.enum(["PLACE", "PROBLEM", "ROUTE", "PITCH"]),
  placeKind: z.enum(["REGION", "AREA", "CRAG", "SECTOR", "WALL", "BOULDER"]).optional(),
  routeType:z.enum(["SPORT","MULTIPITCH"]).optional(),
  pitchNumber:z.number().int().min(1).max(1_000).optional(),
  lengthMetres:z.number().finite().positive().max(100_000).optional(),
  name: z.string().min(1),
  parentId: UuidSchema.optional(),
  ancestors: z.array(CatalogBreadcrumbSchema),
  gradeSystem: z.string().min(1).optional(),
  gradeValue: z.string().min(1).optional(),
  characteristics:z.array(CatalogReferenceCharacteristicSchema).max(32).optional(),
  summary: z.string().min(1).optional(),
  visibility: VisibilitySchema,
  version: z.number().int().positive(),
  updatedAt: IsoDateSchema,
  rank: z.number().nonnegative()
}).strict().refine(result=>(result.entityKind==="PLACE")===(result.placeKind!==undefined)&&
  (result.entityKind==="ROUTE")===(result.routeType!==undefined)&&
  (result.entityKind==="PITCH")===(result.pitchNumber!==undefined)&&
  (result.lengthMetres===undefined||["ROUTE","PITCH"].includes(result.entityKind)),"RockDB result fields must match its entity kind");
const CatalogSearchPageSchema = z.object({
  results: z.array(CatalogSearchResultSchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative()
}).strict();
const CatalogSubmissionSchema = z.object({
  snapshotId: UuidSchema,
  centralProposalId: UuidSchema,
  centralState: z.enum(["SUBMITTED", "IN_REVIEW", "CHANGES_REQUESTED", "ACCEPTED", "REJECTED", "WITHDRAWN"]),
  envelopeSha256: z.string().regex(/^[a-f0-9]{64}$/u),
  replayed: z.boolean()
}).strict();

export const FinalStampMutationSchema = z.discriminatedUnion("action", [
  z.object({
    proposalId: UuidSchema,
    action: z.literal("approve"),
    result: z.object({
      status: z.enum(["applied", "blocked"]),
      appliedDecision: z.string().nullable().optional()
    }).passthrough()
  }).strict(),
  z.object({
    proposalId: UuidSchema,
    action: z.literal("refuse"),
    refusalAction: z.enum(["abort", "send_back_to_campaign"]),
    decisionId: UuidSchema,
    appliedDecision: z.enum(["rejected", "needs_more_context"])
  }).strict()
]);

export const CodexRuntimeSchema = z.object({
  auth: z.object({
    status: z.enum(["ready", "degraded", "unknown"]),
    lastCheckedAt: NullableIsoDateSchema,
    errorCode: z.string().nullable()
  }).strict(),
  lastSuccessfulRunAt: NullableIsoDateSchema,
  oldestBacklogAt: NullableIsoDateSchema,
  currentWorkload: z.object({ workload: z.string(), jobId: UuidSchema, startedAt: IsoDateSchema }).passthrough().nullable(),
  rateLimitWaitUntil: NullableIsoDateSchema,
  hostPressurePaused: z.boolean(),
  backlog: z.number().int().nonnegative()
}).strict();
export const CodexAuthSessionSchema = z.object({
  id: UuidSchema,
  status: z.enum(["queued", "running", "awaiting_user", "succeeded", "failed", "expired", "cancelled"]),
  verificationUri: z.string().url().nullable(),
  userCode: z.string().nullable(),
  accountFingerprint: z.string().nullable(),
  errorCode: z.string().nullable(),
  requestedAt: IsoDateSchema,
  startedAt: NullableIsoDateSchema,
  expiresAt: NullableIsoDateSchema,
  completedAt: NullableIsoDateSchema,
  updatedAt: IsoDateSchema
}).strict();
export const CodexAuthStatusSchema = z.object({
  session: CodexAuthSessionSchema.nullable(),
  installed: z.object({
    accountFingerprint: z.string(),
    installedAt: IsoDateSchema
  }).strict().nullable(),
  canStart: z.boolean()
}).strict();
export const RuntimeReviewSchema = z.object({
  id: UuidSchema,
  status: z.string(),
  model: z.string().nullable().optional(),
  promptVersion: z.string().optional(),
  deterministicParserVersion: z.string().optional(),
  findingCount: z.number().int().nonnegative().optional(),
  pendingFindingCount: z.number().int().nonnegative().optional(),
  feedbackCount: z.number().int().nonnegative().optional(),
  pendingFeedbackCount: z.number().int().nonnegative().optional(),
  sourceDocument: z.object({ id: UuidSchema, originalFilename: z.string(), mediaType: z.string(), status: z.string() }).strict(),
  createdAt: IsoDateSchema,
  updatedAt: IsoDateSchema
}).passthrough();
const RuntimeReviewListSchema = z.object({ reviews: z.array(RuntimeReviewSchema), pagination: PaginationSchema }).strict();
const RuntimeReviewDetailSchema = z.object({
  review: RuntimeReviewSchema,
  findings: z.array(GenericItemSchema),
  feedback: z.array(GenericItemSchema),
  pageExtraction: z.object({ candidates: z.array(GenericItemSchema) }).strict(),
  codexActions: z.array(GenericItemSchema)
}).strict();
export const ParserGapSchema = z.object({
  id: UuidSchema,
  status: z.string(),
  component: z.string(),
  gapKey: z.string(),
  summary: z.string(),
  parserVersion: z.string(),
  severity: z.string(),
  acceptedCount: z.number().int().nonnegative(),
  rejectedCount: z.number().int().nonnegative(),
  sourceDocumentCount: z.number().int().nonnegative(),
  findingCount: z.number().int().nonnegative(),
  feedbackCount: z.number().int().nonnegative(),
  eligibility: z.unknown(),
  updatedAt: IsoDateSchema
}).passthrough();
const ParserGapListSchema = z.object({ gaps: z.array(ParserGapSchema), pagination: PaginationSchema }).strict();
export const CampaignSchema = z.object({
  id: UuidSchema,
  name: z.string(),
  status: z.string(),
  maxIterations: z.number().int().positive(),
  autoRunEnabled: z.boolean(),
  autoAcceptFindings: z.boolean(),
  pollIntervalSeconds: z.number().int().positive(),
  documentCount: z.number().int().nonnegative().optional(),
  nextActionAt: NullableIsoDateSchema.optional(),
  autonomousError: z.string().nullable().optional(),
  updatedAt: IsoDateSchema
}).passthrough();
const CampaignListSchema = z.object({ campaigns: z.array(CampaignSchema), pagination: PaginationSchema }).strict();
export const PatchRunSchema = z.object({
  id: UuidSchema,
  clusterId: UuidSchema,
  status: z.string(),
  riskLevel: z.enum(["low", "medium", "high"]),
  branchName: z.string(),
  triggerReason: z.string().nullable().optional(),
  prUrl: z.string().nullable().optional(),
  errorMessage: z.string().nullable().optional(),
  approvedForAutoMerge: z.boolean().optional(),
  candidateTree: z.string().nullable().optional(),
  localReleaseId: z.string().nullable().optional(),
  localEligibility: z.record(z.unknown()).optional(),
  localReleaseReport: z.record(z.unknown()).optional(),
  localRollbacks: z.array(z.object({ id: z.string(), status: z.string(), report: z.record(z.unknown()),
    requestedAt: z.string(), completedAt: z.string().nullable() })).default([]),
  createdAt: IsoDateSchema,
  updatedAt: IsoDateSchema
}).passthrough();
const PatchRunListSchema = z.object({ runs: z.array(PatchRunSchema), pagination: PaginationSchema }).strict();
export const AuditPageSchema = z.object({
  events: z.array(z.object({
    id: UuidSchema,
    topomareUserId: UuidSchema,
    action: z.string(),
    resourceType: z.string(),
    resourceId: z.string(),
    details: z.unknown(),
    occurredAt: IsoDateSchema
  }).strict()),
  pagination: z.object({ limit: z.number().int().positive(), offset: z.number().int().nonnegative() }).passthrough()
}).strict();
export const SettingsPageSchema = z.object({
  settings: z.array(z.object({ key: z.string(), value: z.unknown(), description: z.string(), updatedAt: NullableIsoDateSchema }).strict()),
  allowlistedKeys: z.array(z.string())
}).strict();

export type Session = z.infer<typeof SessionSchema>;
export type WorkspaceAccess = { view: boolean; review: boolean; operate: boolean; submit: boolean; configure: boolean };
export type WorkspaceSummary = z.infer<typeof WorkspaceSummarySchema>;
export type SourceWorkflow = z.infer<typeof SourceWorkflowSchema>;
export type SourceDocument = z.infer<typeof SourceDocumentSchema>;
export type DocumentPage = z.infer<typeof DocumentPageSchema>;
export type WebSource = z.infer<typeof WebSourceSchema>;
export type ReviewProposal = z.infer<typeof ReviewProposalSchema>;
export type CatalogSearchResult = z.infer<typeof CatalogSearchResultSchema>;
export type CatalogSubmission = z.infer<typeof CatalogSubmissionSchema>;
export type FinalStampMutation = z.infer<typeof FinalStampMutationSchema>;
export type Visibility = z.infer<typeof VisibilitySchema>;
export type CodexRuntime = z.infer<typeof CodexRuntimeSchema>;
export type CodexAuthStatus = z.infer<typeof CodexAuthStatusSchema>;
export type RuntimeReview = z.infer<typeof RuntimeReviewSchema>;
export type ParserGap = z.infer<typeof ParserGapSchema>;
export type Campaign = z.infer<typeof CampaignSchema>;
export type PatchRun = z.infer<typeof PatchRunSchema>;

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message); }
}

function csrfToken(): string {
  const matches = document.cookie.split(";").flatMap((part) => {
    const trimmed = part.trim();
    const separator = trimmed.indexOf("=");
    if (separator <= 0 || trimmed.slice(0, separator) !== "__Host-topomare-csrf") return [];
    try { return [decodeURIComponent(trimmed.slice(separator + 1))]; } catch { return []; }
  });
  if (matches.length !== 1 || !matches[0]) throw new ApiError(403, "csrf_cookie_missing", "The browser session CSRF cookie is missing.");
  return matches[0];
}

function apiError(status: number, body: unknown): ApiError {
  const parsed = z.object({ error: z.string().optional(), message: z.string().optional(), code: z.string().optional() }).passthrough().safeParse(body);
  const code = parsed.success ? parsed.data.code ?? parsed.data.error ?? "request_failed" : "request_failed";
  const message = parsed.success ? parsed.data.message ?? parsed.data.error ?? `HTTP ${status}` : `HTTP ${status}`;
  return new ApiError(status, code, message);
}

export async function requestJson<T>(url: string, schema: z.ZodType<T, z.ZodTypeDef, unknown>, init?: RequestInit): Promise<T> {
  const response = await observedFetch(url, { credentials: "same-origin", cache: "no-store", ...init });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw apiError(response.status, body);
  const parsed = schema.safeParse(body);
  if (!parsed.success) throw new ApiError(502, "invalid_response", "The server returned an invalid response.");
  return parsed.data;
}

export async function mutationJson<T>(method: "POST" | "PUT" | "PATCH" | "DELETE", url: string, schema: z.ZodType<T, z.ZodTypeDef, unknown>, body: unknown): Promise<T> {
  return requestJson(url, schema, {
    method,
    headers: { "content-type": "application/json", "x-topomare-csrf": csrfToken() },
    body: JSON.stringify(body)
  });
}

function queryString(input: Record<string, string | number | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(input)) if (value !== undefined && value !== "") query.set(key, String(value));
  return query.toString();
}

export type UploadPhase = "checking source" | "uploading" | "verifying source";
const ResumeSchema = z.object({ uploadId: z.string().uuid().optional(), requestId: z.string().uuid(), manifestSha256: z.string().regex(/^[a-f0-9]{64}$/u) }).strict();
function resumeKey(file: File): string { return `rockingest.upload.v1:${JSON.stringify([file.name, file.size, file.lastModified])}`; }
function clearUploadResume(file: File) { try { localStorage.removeItem(resumeKey(file)); } catch { /* Transfer still works without browser persistence. */ } }

export async function cancelDocumentUpload(file: File, uploadId?: string): Promise<void> {
  if (!uploadId) {
    try {
      const saved = ResumeSchema.safeParse(JSON.parse(localStorage.getItem(resumeKey(file)) ?? "null"));
      if (saved.success) uploadId = saved.data.uploadId;
    } catch { /* No persisted session. */ }
  }
  if (uploadId) await mutationJson("POST", `${WORKSPACE}/uploads/${uploadId}/cancel`, SourceUploadStatusSchema, {});
  clearUploadResume(file);
}

export async function uploadDocument(file: File, onProgress: (percentage: number) => void = () => undefined,
  options: { batchId?: string; contentHint?: string; signal?: AbortSignal; onPhase?: (phase: UploadPhase, session?: SourceUploadStatus) => void } = {}
): Promise<z.infer<typeof CaptureReceiptSchema>> {
  if (file.size > MAX_UPLOAD_BYTES) throw new ApiError(413, "file_too_large", "Files must be 10 GB (10,000,000,000 bytes) or smaller.");
  if (!file.size) throw new ApiError(400, "empty_upload", "Source files must not be empty.");
  const extension = file.name.split(".").at(-1)?.toLowerCase() ?? "";
  const mediaType = ({ pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", tif: "image/tiff", tiff: "image/tiff", bmp: "image/bmp", docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", zip: "application/zip", "7z": "application/x-7z-compressed" } as Record<string, string>)[extension];
  if (!mediaType) throw new ApiError(415, "unsupported_format", "Use PDF, DOCX, ZIP, 7Z, PNG, JPEG, WebP, TIFF, or BMP.");
  options.onPhase?.("checking source");
  const { manifest, manifestSha256 } = await hashSourceUpload(file, mediaType, onProgress, options.signal);
  let resume: z.infer<typeof ResumeSchema> = { requestId: crypto.randomUUID(), manifestSha256 };
  try {
    const found = ResumeSchema.safeParse(JSON.parse(localStorage.getItem(resumeKey(file)) ?? "null"));
    if (found.success && found.data.manifestSha256 === manifestSha256) resume = found.data;
  } catch { /* Missing or invalid persistence starts a fresh verified transfer. */ }
  const save = () => { try { localStorage.setItem(resumeKey(file), JSON.stringify(resume)); } catch { /* Optional persistence. */ } };
  save();
  let session: SourceUploadStatus | undefined;
  if (resume.uploadId) {
    try { session = await requestJson(`${WORKSPACE}/uploads/${resume.uploadId}`, SourceUploadStatusSchema, { signal: options.signal ?? null }); }
    catch (error) { if (!(error instanceof ApiError && [404, 410].includes(error.status))) throw error; }
  }
  if (!session || ["cancelled", "expired"].includes(session.status)) {
    if (resume.uploadId || session) resume = { requestId: crypto.randomUUID(), manifestSha256 };
    save();
    session = await requestJson(`${WORKSPACE}/uploads`, SourceUploadStatusSchema, { method: "POST", signal: options.signal ?? null,
      headers: { "content-type": "application/json", "x-topomare-csrf": csrfToken() }, body: JSON.stringify({ requestId: resume.requestId, manifest, ...(options.batchId?{batchId:options.batchId}:{}),contentHint:options.contentHint??"auto" }) });
    resume.uploadId = session.uploadId;
    save();
  }
  if (session.manifestSha256 !== manifestSha256 || session.sizeBytes !== file.size) throw new ApiError(409, "resume_source_changed", "The selected source does not match this upload session.");
  options.onPhase?.("uploading", session);
  onProgress(Math.floor(session.committedBytes / file.size * 100));
  while (session.status === "active" && session.committedBytes < file.size) {
    options.signal?.throwIfAborted();
    const offset = session.committedBytes;
    const chunk = file.slice(offset, Math.min(offset + manifest.chunkSizeBytes, file.size), "application/octet-stream");
    const next: SourceUploadStatus = await requestJson(`${WORKSPACE}/uploads/${session.uploadId}/chunks/${offset}`, SourceUploadStatusSchema,
      { method: "PUT", signal: options.signal ?? null, headers: { "content-type": "application/octet-stream", "x-topomare-csrf": csrfToken(),
        "x-upload-sha256": manifest.chunkSha256s[offset / manifest.chunkSizeBytes]! }, body: chunk });
    if (next.uploadId !== session.uploadId || next.manifestSha256 !== manifestSha256 || next.committedBytes !== offset + chunk.size) {
      throw new ApiError(502, "invalid_upload_checkpoint", "The server returned an invalid upload checkpoint.");
    }
    session = next;
    options.onPhase?.("uploading", session);
    onProgress(Math.floor(session.committedBytes / file.size * 100));
  }
  options.onPhase?.("verifying source", session);
  const result = await requestJson(`${WORKSPACE}/uploads/${session.uploadId}/complete`, CaptureReceiptSchema,
    { method: "POST", signal: options.signal ?? null, headers: { "content-type": "application/json", "x-topomare-csrf": csrfToken() }, body: "{}" });
  clearUploadResume(file);
  onProgress(100);
  return result;
}

const OkSchema = z.object({ ok: z.literal(true) }).passthrough();
const EntityMutationSchema = z.object({}).passthrough();

const SignInNoticeSchema=z.object({email:z.boolean(),whatsapp:z.boolean()}).strict();
export type SignInNotice=z.infer<typeof SignInNoticeSchema>;
export const ingestApi = {
  capturedPages:(id:string,q='',offset=0)=>requestJson(`${WORKSPACE}/sources/${id}/captured?${queryString({q,offset})}`,
    z.object({items:z.array(z.object({id:UuidSchema,pageNumber:z.number(),title:z.string(),text:z.string(),sourceUrl:z.string().nullable(),
      sha256:z.string(),imageUrl:z.string().nullable(),capturedAt:z.string()})),total:z.number()})),
  discoveredPdfs:(id:string)=>requestJson(`${WORKSPACE}/sources/${id}/pdf-links`,z.object({items:z.array(z.object({id:UuidSchema,url:z.string(),
    label:z.string(),decision:z.enum(['pending','ingest','ignore']),sourceId:UuidSchema.nullable(),monitorMinutes:z.number().nullable(),
    referrers:z.array(z.object({url:z.string(),label:z.string()}))}))})),
  choosePdf:(id:string,decision:'ingest'|'ignore',monitorMinutes:number|null=null)=>mutationJson('POST',`${WORKSPACE}/pdf-links/${id}/decision`,
    z.object({id:UuidSchema,decision:z.string(),sourceId:UuidSchema.nullable()}),{decision,monitorMinutes}),
  sourcesOverview:(q='',offset=0,section?:'processing'|'ready_for_review'|'reviewed',category='all')=>requestJson(`${WORKSPACE}/sources-overview/v2?${queryString({q,offset,limit:30,...(section?{section}:{}),...(!archiveWorkspace?{categories:1,...(category!=='all'?{category}:{})}:{}),reviewPageProgress:1,processingDetails:1,interpretation:'v3',reviewedPages:1,humanReview:1,lifecycle:1,captureDetails:1,bookGroups:1})}`,SourceOverviewV2Schema,{signal:AbortSignal.timeout(45_000)}),
  sourceCategories:()=>requestJson(`${WORKSPACE}/source-categories`,SourceCategoryListSchema),
  saveSourceCategory:(id:string,input:SourceCategoryInput)=>mutationJson('PUT',`${WORKSPACE}/source-categories/${id}`,SourceCategorySchema,input),
  sourceCategoryAssignments:(sourceId:string)=>requestJson(`${WORKSPACE}/sources/${sourceId}/categories`,SourceCategoryAssignmentSchema),
  assignSourceCategories:(sourceId:string,categoryIds:string[],expectedCategoryIds:string[])=>mutationJson('PUT',`${WORKSPACE}/sources/${sourceId}/categories`,SourceCategoryAssignmentSchema,{categoryIds,expectedCategoryIds}),
  decideSourceGroups:(input:SourceGroupDecisionInput)=>mutationJson('POST',`${WORKSPACE}/source-groups/decisions`,SourceGroupDecisionResultSchema,input),
  processingActivity:(sourceId?:string,signal?:AbortSignal)=>requestJson(`${WORKSPACE}/processing-activity?${queryString({sourceId})}`,ProcessingActivitySchema,signal?{signal}:{}),
  processingHistory:(sourceId:string,documentId:string,offset=0,category='all')=>requestJson(`${WORKSPACE}/sources/${sourceId}/processing-history?${queryString({documentId,offset,category})}`,ProcessingHistorySchema),
  processingChanges:(sourceId:string,entryId:string)=>requestJson(`${WORKSPACE}/sources/${sourceId}/processing-history/${entryId}`,ProcessingChangesSchema),
  sourceClimbLedger:(id:string,documentId:string,sector:string|undefined,offset:number,signal:AbortSignal)=>requestJson(`${WORKSPACE}/sources/${id}/climb-ledger?${queryString({documentId,sector,offset})}`,SourceClimbLedgerSchema,{signal}),
  sourceFacts:(id:string,documentId?:string,language?:string)=>requestJson(`${WORKSPACE}/sources/${id}/facts?${queryString({documentId,language,guidebook:1,scope:'summary-v2',modes:1})}`,FactWorkspaceSchema),
  sourceFactEvidence:(id:string,subjectKeys:string[],documentId?:string,language?:string)=>requestJson(`${WORKSPACE}/sources/${id}/facts?${queryString({documentId,language,guidebook:1,subjects:subjectKeys.join(',')})}`,FactEvidenceDetailSchema),
  sourceAutoPublish:(id:string,enabled:boolean)=>mutationJson('PUT',`${WORKSPACE}/sources/${id}/auto-publish`,z.object({enabled:z.boolean()}).strict(),{enabled}),

  // Human review of climb import proposals (engine climb_proposal_review).
  climbProposals:(id:string,input:{state?:'awaiting_review'|'approved'|'sent_back';sector?:string|undefined;offset?:number})=>
    requestJson(`${WORKSPACE}/sources/${id}/climb-proposals?${queryString(input)}`,ClimbProposalListSchema),
  climbProposal:(proposalId:string)=>requestJson(`${WORKSPACE}/climb-proposals/${proposalId}`,ClimbProposalDetailSchema),
  climbProposalMediaUrl:(proposalId:string,assetId:string)=>`${WORKSPACE}/climb-proposals/${proposalId}/media/${assetId}`,
  decideClimbProposals:(id:string,input:ClimbProposalDecisionInput)=>mutationJson('POST',`${WORKSPACE}/sources/${id}/climb-proposals/decisions`,
    ClimbProposalDecisionReceiptSchema,input),
  editClimbProposal:(id:string,proposalId:string,input:ClimbProposalEditInput)=>mutationJson('POST',
    `${WORKSPACE}/sources/${id}/climb-proposals/${proposalId}/edits`,ClimbProposalEditReceiptSchema,input),
  factDecisions:(id:string,input:z.infer<typeof FactDecisionInputSchema>)=>mutationJson('POST',`${WORKSPACE}/sources/${id}/fact-decisions`,
    z.object({decisionIds:z.array(UuidSchema),deliveryIds:z.array(UuidSchema),feedbackId:UuidSchema.nullable().optional()}).strict(),input),
  sourceLabel:(id:string,displayName:string,edition:string|null,publicationDate?:string)=>mutationJson('PATCH',`${WORKSPACE}/sources/${id}/label`,z.object({id:UuidSchema}).strict(),{requestId:crypto.randomUUID(),displayName,edition,...(publicationDate?{publicationDate}:{})}),
  sourceDefaults:()=>requestJson(`${WORKSPACE}/source-defaults`,SourceDefaultsSchema),
  modelSettings:()=>requestJson(`${WORKSPACE}/model-settings`,ModelSettingsSchema),
  saveTaskRouting:(input:z.infer<typeof TaskRoutingInputSchema>)=>mutationJson('PUT',`${WORKSPACE}/task-routing`,z.object({revision:z.number(),checksQueued:z.boolean()}),input),
  saveSourceDefaults:(input:z.infer<typeof SourceDefaultsInputSchema>)=>mutationJson('PUT',`${WORKSPACE}/source-defaults`,z.object({revision:z.number()}),input),
  routingPreview:()=>requestJson(`${WORKSPACE}/routing-preview`,z.object({previews:z.array(RoutingPreviewSchema)})),
  modelResults:(input:{task?:string;accountId?:string;model?:string;offset?:number})=>requestJson(`${WORKSPACE}/model-results?${queryString(input)}`,ModelResultsSchema),
  checkAgentAccess:(id:string,input:{model:string;reasoningSettings:z.infer<typeof NativeSettingsSchema>;needsVision:boolean})=>mutationJson('POST',`${WORKSPACE}/agent-connections/${id}/test`,z.object({testId:UuidSchema,state:z.string(),model:z.string(),errorCode:z.string().nullable()}),input),
  createAgentConnection:(input:z.infer<typeof AgentConnectionInputSchema>)=>mutationJson('POST',`${WORKSPACE}/agent-connections`,z.object({id:UuidSchema}).strict(),input),
  updateAgentConnection:(id:string,input:{name?:string;enabled?:boolean;accountEmail?:string;expectedRevision?:number})=>mutationJson('PATCH',`${WORKSPACE}/agent-connections/${id}`,z.object({id:UuidSchema}).strict(),input),
  removeAgentConnection:(id:string,expectedRevision:number)=>mutationJson('DELETE',`${WORKSPACE}/agent-connections/${id}`,
    z.object({id:UuidSchema,state:z.literal('removed'),revision:z.number().int()}).strict(),{expectedRevision,confirmConnectionId:id}),
  agentConnectionTest:(id:string,testId:string)=>requestJson(`${WORKSPACE}/agent-connections/${id}/tests/${testId}`,
    z.object({testId:UuidSchema,model:z.string(),reasoningSettings:NativeSettingsSchema.nullable(),state:z.enum(['queued','running','succeeded','failed','cancelled']),errorCode:z.string().nullable(),createdAt:z.string()}).strict()),
  refreshAgentModelCatalog:(id:string)=>mutationJson('POST',`${WORKSPACE}/agent-connections/${id}/model-catalog/refresh`,
    z.object({state:z.enum(['ready','stale','refreshing']),modelCount:z.number().int(),errorCode:z.string().nullable()}).strict(),{}),
  disconnectAgentConnection:(id:string,expectedRevision:number)=>mutationJson('POST',`${WORKSPACE}/agent-connections/${id}/disconnect`,
    z.object({id:UuidSchema,state:z.literal('disconnected'),revision:z.number().int()}).strict(),{expectedRevision}),
  agentLogin:(id:string)=>mutationJson('POST',`${WORKSPACE}/agent-connections/${id}/login`,z.object({state:z.string(),sessionId:UuidSchema}).strict(),{}),
  agentLoginStatus:(id:string)=>requestJson(`${WORKSPACE}/agent-connections/${id}/login`,z.object({state:z.string(),sessionId:UuidSchema.nullable(),verificationUri:z.string().nullable(),userCode:z.string().nullable(),needsCode:z.boolean(),errorCode:z.string().nullable()}).strict()),
  agentLoginCode:(id:string,code:string)=>mutationJson('POST',`${WORKSPACE}/agent-connections/${id}/login/code`,z.object({state:z.string()}).strict(),{code}),
  agentNotifications:(id:string)=>requestJson(`${WORKSPACE}/agent-connections/${id}/notifications`,SignInNoticeSchema),
  setAgentNotifications:(id:string,value:SignInNotice)=>mutationJson('PUT',`${WORKSPACE}/agent-connections/${id}/notifications`,SignInNoticeSchema,value),
  agentUnavailableNotifications:()=>requestJson(`${WORKSPACE}/notification-preferences/ai-agent-unavailable`,SignInNoticeSchema),
  setAgentUnavailableNotifications:(value:SignInNotice)=>mutationJson('PUT',`${WORKSPACE}/notification-preferences/ai-agent-unavailable`,SignInNoticeSchema,value),
  cancelAgentLogin:(id:string,sessionId:string)=>mutationJson('POST',`${WORKSPACE}/agent-connections/${id}/login/${sessionId}/cancel`,z.object({state:z.literal('cancelled')}).strict(),{}),
  session: () => requestJson("/api/v1/auth/session", SessionSchema, { signal: AbortSignal.timeout(10_000) }),
  viewAuthorization: () => requestJson("/api/v1/integrations/climbing-ingest/view-authorization", ViewAuthorizationSchema),
  reviewAuthorization: () => requestJson("/api/v1/integrations/climbing-ingest/review-authorization", ReviewAuthorizationSchema),
  operationAuthorization: () => requestJson("/api/v1/integrations/climbing-ingest/operation-authorization", OperationAuthorizationSchema),
  submissionAuthorization: () => requestJson("/api/v1/integrations/climbing-ingest/submission-authorization", SubmissionAuthorizationSchema),
  configurationAuthorization: () => requestJson("/api/v1/integrations/climbing-ingest/configuration-authorization", ConfigurationAuthorizationSchema),
  sourceQueue: (q="",status="all",limit=30,offset=0) => requestJson(`${WORKSPACE}/source-queue/v2?${queryString({q,status,limit,offset})}`,SourceQueuePageSchema),
  sourceSettings: () => requestJson(`${WORKSPACE}/source-settings`,SourceSettingsSchema),
  sourceDetail: (id:string,documentId?:string,cycleId?:string,snapshotOffset=0) => requestJson(`${WORKSPACE}/sources/${encodeURIComponent(id)}/detail?${queryString({documentId,cycleId,snapshotOffset})}`,SourceDetailSchema),
  sourceControl: (id:string,input:{requestId:string;expectedRevision:string;action:"suspend"|"continue"|"end"}) => mutationJson("POST",`${WORKSPACE}/sources/${encodeURIComponent(id)}/control`,z.object({state:z.string()}).passthrough(),input),
  removeSource: (id:string,input:{requestId:string;expectedRevision:string;confirmSourceId:string}) => mutationJson("POST",`${WORKSPACE}/sources/${encodeURIComponent(id)}/remove`,z.object({id:UuidSchema,sourceId:UuidSchema}).strict(),input),
  sourceMonitoring:(id:string)=>requestJson(`${WORKSPACE}/sources/${id}/monitoring`,z.object({url:z.string().nullable(),minutes:z.number().nullable(),scope:z.string(),retired:z.boolean()}).strict()),
  saveSourceMonitoring:(id:string,minutes:number|null)=>mutationJson('PUT',`${WORKSPACE}/sources/${id}/monitoring`,z.object({ok:z.boolean()}).strict(),{minutes}),
  pageDecision: (id:string,pageId:string,input:{requestId:string;expectedRevision:string;evidenceSha256:string;proposedOutputSha256:string;decision:"approved"|"sent_back";feedbackPrompt?:string}) => mutationJson("POST",`${WORKSPACE}/sources/${encodeURIComponent(id)}/pages/${encodeURIComponent(pageId)}/decision`,z.object({id:UuidSchema,decision:z.string(),publication:z.object({state:z.string(),code:z.string().optional(),blockers:z.array(z.string()).optional()}).passthrough().optional()}).passthrough(),input),
  retrySourceRuntimeReview:(id:string,pageId:string,input:{requestId:string;expectedRevision:string;jobId:string})=>mutationJson('POST',`${WORKSPACE}/sources/${encodeURIComponent(id)}/pages/${encodeURIComponent(pageId)}/runtime-review-retry`,z.object({jobId:UuidSchema,previousJobId:UuidSchema,pageId:UuidSchema,state:z.literal('queued')}).strict(),input),
  retrySourceBatch: (id:string,batchId:string,expectedRevision:string) => mutationJson("POST",`${WORKSPACE}/sources/${encodeURIComponent(id)}/batches/${encodeURIComponent(batchId)}/retry`,z.object({id:UuidSchema,attempts:z.array(z.unknown())}).passthrough(),{requestId:crypto.randomUUID(),expectedRevision}),
  regroupSource: (id:string,input:{requestId:string;expectedRevision:string;groups:Array<{id:string;memberIds:string[];
    parents?:Array<{factId:string;catalogEntityId:string;catalogVersion:number}>;
    targets?:Array<{factId:string;catalogEntityId:string;baseCatalogVersion:number}>}>}) => mutationJson("POST",`${WORKSPACE}/sources/${encodeURIComponent(id)}/groups`,z.object({revision:z.number(),groups:z.unknown(),
    publication:z.object({state:z.string(),code:z.string().optional(),blockers:z.array(z.string()).optional()}).passthrough().optional()}).passthrough(),input),
  automationControl: () => requestJson(`${WORKSPACE}/automation-control`,z.object({state:z.enum(["active","suspended"]),revision:z.coerce.number().int()}).strict()),
  changeAutomation: (input:{requestId:string;expectedRevision:number;action:"suspend"|"continue"|"end_all"}) => mutationJson("POST",`${WORKSPACE}/automation-control`,z.object({state:z.enum(["active","suspended"]),revision:z.number().int()}).strict(),input),
  summary: () => requestJson(`${WORKSPACE}/summary`, WorkspaceSummarySchema),
  workflowStatus: (limit = 100, offset = 0, sourceId?: string, reviewOnly = false, documentId?: string) => requestJson(`${WORKSPACE}/${reviewOnly ? "review/" : ""}workflow-status?${queryString({ limit, offset, sourceId, documentId })}`, WorkflowStatusPageSchema),
  documents: (input: { q?: string; runStatus?: string; limit?: number; offset?: number } = {}) => requestJson(`${WORKSPACE}/documents?${queryString({ limit: 100, offset: 0, ...input })}`, DocumentListSchema),
  documentPages: (documentId: string, offset = 0, runId?: string, limit = 200) => requestJson(`${WORKSPACE}/documents/${encodeURIComponent(documentId)}/pages?${queryString({ limit, offset, runId })}`, DocumentPagesSchema),
  reingestDocument: (documentId: string) => mutationJson("POST", `${WORKSPACE}/documents/${encodeURIComponent(documentId)}/reingest`, DocumentMutationSchema, {}),
  webSources: () => requestJson(`${WORKSPACE}/web-sources?limit=100&offset=0`, WebSourceListSchema),
  webSource: (id: string) => requestJson(`${WORKSPACE}/web-sources/${encodeURIComponent(id)}`, WebSourceMutationSchema),
  createWebSource: (input: { displayName?: string; startUrl: string; sourceRights?: string; checkIntervalMinutes?: number; scope?: 'website'|'section'|'page' }) => mutationJson(
    "POST", `${WORKSPACE}/web-sources`, z.object({ webSource: WebSourceSchema, check: GenericItemSchema.nullable() }).strict(),
    { displayName:input.displayName,startUrl:input.startUrl,sourceRights:input.sourceRights,monitoringStatus: "active",
      ...(input.checkIntervalMinutes===undefined?{}:{checkIntervalMinutes:input.checkIntervalMinutes}),
      ...(input.scope===undefined?{}:{crawlConfig:{scope:input.scope,discoveryMode:input.scope==='page'?'single':'sitemap'}}),enqueueInitialCheck:true }
  ),
  updateWebSource: (id: string, input: { monitoringStatus?: "active" | "paused"; checkIntervalMinutes?: number; crawlConfig?: Record<string,unknown> }) => mutationJson("PATCH", `${WORKSPACE}/web-sources/${encodeURIComponent(id)}`, WebSourceMutationSchema, input),
  checkWebSource: (id: string) => mutationJson("POST", `${WORKSPACE}/web-sources/${encodeURIComponent(id)}/checks`, EntityMutationSchema, {}),
  webSourceChecks: (id: string) => requestJson(`${WORKSPACE}/web-sources/${encodeURIComponent(id)}/checks?limit=100&offset=0`, HistorySchemas.checks),
  webSourceSnapshots: (id: string) => requestJson(`${WORKSPACE}/web-sources/${encodeURIComponent(id)}/snapshots?limit=100&offset=0`, HistorySchemas.snapshots),
  webSourceChanges: (id: string) => requestJson(`${WORKSPACE}/web-sources/${encodeURIComponent(id)}/changes?limit=100&offset=0`, HistorySchemas.changes),
  reviewWebChange: (sourceId: string, changeId: string, input: { decision: "approved" | "rejected" | "needs_context"; notes?: string; riskClass?: "low" | "medium" | "high"; safetySensitive?: boolean }) => mutationJson("POST", `${WORKSPACE}/web-sources/${encodeURIComponent(sourceId)}/changes/${encodeURIComponent(changeId)}/review`, EntityMutationSchema, input),
  proposals: (input: { status: string; query: string; limit: number; offset: number; sourceDocumentId?: string; sourceId?: string }) => requestJson(`${WORKSPACE}/review/proposals?${queryString({ status: input.status, q: input.query.trim() || undefined, limit: input.limit, offset: input.offset, sourceDocumentId: input.sourceDocumentId, sourceId: input.sourceId })}`, ReviewProposalPageSchema),
  finalize: (proposalId: string, body: { action: "approve" | "refuse"; refusalAction?: "abort" | "send_back_to_campaign"; refusalPrompt?: string }) => mutationJson("POST", `${WORKSPACE}/review/proposals/${encodeURIComponent(proposalId)}/final-stamp`, FinalStampMutationSchema, body),
  submit: (proposalId: string, selection: { visibility: Visibility; targetCatalogEntityId?: string; baseCatalogVersion?: number; parentCatalogEntityId?: string; boulderCatalogEntityId?: string }) => mutationJson("POST", `${WORKSPACE}/review/proposals/${encodeURIComponent(proposalId)}/submit`, CatalogSubmissionSchema, { selection }),
  catalogSearch: (input: { query: string; entityKind?: "PLACE" | "PROBLEM" | "ROUTE" | "PITCH"; placeKind?: "REGION" | "AREA" | "CRAG" | "SECTOR" | "WALL" | "BOULDER" }) => requestJson(`${WORKSPACE}/catalog/search?${queryString({ q: input.query.trim(), sort: "RELEVANCE", direction: "DESC", limit: 20, offset: 0, entityKind: input.entityKind, placeKind: input.placeKind })}`, CatalogSearchPageSchema),
  codexRuntime: () => requestJson(`${WORKSPACE}/operations/codex-runtime`, CodexRuntimeSchema),
  codexAuth: () => requestJson(`${WORKSPACE}/operations/codex-auth`, CodexAuthStatusSchema),
  startCodexLogin: () => mutationJson("POST", `${WORKSPACE}/operations/codex-auth/sessions`, z.object({ session: CodexAuthSessionSchema }).strict(), {}),
  cancelCodexLogin: (id: string) => mutationJson("POST", `${WORKSPACE}/operations/codex-auth/sessions/${encodeURIComponent(id)}/cancel`, z.object({ session: CodexAuthSessionSchema }).strict(), {}),
  runtimeReviews: () => requestJson(`${WORKSPACE}/operations/runtime-reviews?status=all&limit=100&offset=0`, RuntimeReviewListSchema),
  runtimeReview: (id: string) => requestJson(`${WORKSPACE}/operations/runtime-reviews/${encodeURIComponent(id)}`, RuntimeReviewDetailSchema),
  decideRuntimeFinding: (reviewId: string, findingId: string, decision: "accept" | "reject") => mutationJson("POST", `${WORKSPACE}/operations/runtime-reviews/${encodeURIComponent(reviewId)}/findings/${encodeURIComponent(findingId)}/${decision}`, OkSchema, {}),
  updateDeterministicFeedback: (id: string, status: "pending" | "useful" | "ignored" | "implemented") => mutationJson("POST", `${WORKSPACE}/operations/deterministic-feedback/${encodeURIComponent(id)}/status`, OkSchema, { status }),
  parserGaps: () => requestJson(`${WORKSPACE}/operations/parser-gaps?status=all&limit=100&offset=0`, ParserGapListSchema),
  refreshParserGaps: () => mutationJson("POST", `${WORKSPACE}/operations/parser-gaps/refresh`, EntityMutationSchema, {}),
  setParserGapStatus: (id: string, status: "collecting" | "eligible" | "merged" | "rejected" | "superseded") => mutationJson("POST", `${WORKSPACE}/operations/parser-gaps/${encodeURIComponent(id)}/status`, EntityMutationSchema, { status }),
  createPatchRun: (id: string) => mutationJson("POST", `${WORKSPACE}/operations/parser-gaps/${encodeURIComponent(id)}/patch-runs`, EntityMutationSchema, {}),
  campaigns: () => requestJson(`${WORKSPACE}/operations/campaigns?status=all&limit=100&offset=0`, CampaignListSchema),
  createCampaign: (input: { name: string; sourceDocumentIds: string[]; maxIterations: number }) => mutationJson("POST", `${WORKSPACE}/operations/campaigns`, EntityMutationSchema, { ...input, acceptanceCriteria: {}, autoRunEnabled: false, autoAcceptFindings: false, pollIntervalSeconds: 60 }),
  campaignAction: (id: string, action: "start" | "pause" | "abort" | "run-iteration" | "evaluate", body: unknown = {}) => mutationJson("POST", `${WORKSPACE}/operations/campaigns/${encodeURIComponent(id)}/${action}`, EntityMutationSchema, body),
  patchRuns: () => requestJson(`${WORKSPACE}/operations/patch-runs?status=all&limit=100&offset=0`, PatchRunListSchema),
  patchRun: (id: string) => requestJson(`${WORKSPACE}/operations/patch-runs/${encodeURIComponent(id)}`, z.object({ run: PatchRunSchema }).strict()),
  patchRunAction: (id: string, action: "rollback" | "cancel") => mutationJson("POST", `${WORKSPACE}/operations/patch-runs/${encodeURIComponent(id)}/${action}`, EntityMutationSchema, {}),
  audit: () => requestJson(`${WORKSPACE}/operations/audit?limit=100&offset=0`, AuditPageSchema),
  settings: () => requestJson(`${WORKSPACE}/operations/settings`, SettingsPageSchema),
  updateSetting: (key: string, value: unknown) => mutationJson("PUT", `${WORKSPACE}/operations/settings/${encodeURIComponent(key)}`, EntityMutationSchema, { value }),
  logout: async () => {
    const response = await fetch("/api/v1/auth/logout/workspace", { method: "POST", credentials: "same-origin", cache: "no-store", headers: { "x-topomare-csrf": csrfToken() } });
    if (!response.ok) throw new ApiError(response.status, "logout_failed", `Logout failed with HTTP ${response.status}.`);
    const body = z.object({ logoutUrl: z.string().url() }).strict().parse(await response.json());
    window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    window.location.assign(body.logoutUrl);
  }
};

export function beginLogin(): void {
  resetLoginAttempt();
  window.location.assign(loginUrl("/api"));
}
