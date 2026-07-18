type ViteImportMeta = ImportMeta & {
  env?: {
    VITE_API_BASE_URL?: string;
    DEV?: boolean;
  };
};

const viteEnv = (import.meta as ViteImportMeta).env;
const API_BASE_URL = viteEnv?.VITE_API_BASE_URL ?? (viteEnv?.DEV ? "http://localhost:4100" : "");

export function apiUrl(path: string): string {
  return `${API_BASE_URL}${path}`;
}

export interface PaginationMeta {
  limit: number;
  offset: number;
  total: number;
}

export interface SourceDocument {
  id: string;
  originalFilename: string;
  mediaType: string;
  sha256: string;
  sourceRights: string;
  status: string;
  metadata?: Record<string, unknown>;
  originalAvailable: boolean;
  originalDeletedAt?: string | null;
  pageCount: number;
  candidateCount: number;
  createdAt: string;
  updatedAt: string;
  ingestionRuns: Array<{
    id: string;
    status: string;
    createdAt: string;
    startedAt?: string | null;
    completedAt?: string | null;
    errorMessage?: string | null;
  }>;
}

export interface RenderedTableCell {
  columnIndex: number;
  text: string;
  boundingBox?: Record<string, unknown>;
  confidence?: number | null;
}

export interface RenderedTableRow {
  rowIndex: number;
  text: string;
  boundingBox?: Record<string, unknown>;
  cells: RenderedTableCell[];
}

export interface RenderedPageTable {
  id?: string;
  renderedTableKey?: string;
  extractorName?: string;
  extractorVersion?: string | null;
  orientationDegrees?: number | null;
  tableIndex?: number | null;
  boundingBox?: Record<string, unknown>;
  rows: RenderedTableRow[];
  payload?: unknown;
  warnings?: string[];
  confidence?: number | null;
  createdAt?: string;
}

export interface SourcePage {
  id: string;
  sourceDocumentId: string;
  pageNumber: number;
  width?: number | null;
  height?: number | null;
  imageUrl?: string | null;
  textPreview: string;
  artifact: {
    parser?: string;
    mode?: string;
    confidence?: number;
    textBlocks?: unknown[];
    tables?: RenderedPageTable[];
    warnings?: string[];
  };
  renderedTables?: RenderedPageTable[];
  createdAt: string;
}

export interface PaginatedSourceDocuments {
  documents: SourceDocument[];
  pagination: PaginationMeta;
}

export interface PaginatedSourcePages {
  pages: SourcePage[];
  pagination: PaginationMeta;
}

export interface CandidateEntity {
  id: string;
  sourceDocumentId: string;
  sourcePageId?: string | null;
  entityType: string;
  displayName?: string | null;
  rawPayload: unknown;
  normalizedPayload: unknown;
  sourceCitations: unknown[];
  confidence?: number | null;
  reviewState: string;
  createdAt: string;
  updatedAt: string;
  sourceDocument: {
    id: string;
    originalFilename: string;
    mediaType: string;
    status: string;
  };
  sourcePage?: {
    id: string;
    pageNumber: number;
    imageUrl?: string | null;
    textPreview: string;
    artifact: SourcePage["artifact"];
    renderedTables?: RenderedPageTable[];
  } | null;
  reviewDecisions: Array<{
    id: string;
    decision: string;
    editedPayload?: unknown;
    notes?: string | null;
    createdAt: string;
    reviewer?: {
      id: string;
      displayName: string;
      email?: string | null;
    } | null;
  }>;
}

export interface CodexCandidateDecisionProposal {
  id: string;
  candidateId: string;
  status: string;
  requestedDecision: string;
  appliedDecision: string;
  proposedDecision: unknown;
  editedPayload?: unknown;
  rationale: string;
  checkedCitations: boolean;
  riskClass: string;
  requiresHuman: boolean;
  confidence?: number | null;
  safetyReport: unknown;
  reviewerName: string;
  reviewerEmail?: string | null;
  refusalAction?: string | null;
  refusalPrompt?: string | null;
  createdAt: string;
  finalizedAt?: string | null;
  candidate: CandidateEntity;
}

export interface PaginatedCodexCandidateDecisionProposals {
  proposals: CodexCandidateDecisionProposal[];
  pagination: PaginationMeta;
}

export interface StructuredExtractionResult {
  provider: string;
  model?: string;
  promptVersion: string;
  candidates: unknown[];
  confidence?: number;
  warnings: string[];
}

export interface RuntimeSettingsResponse {
  settings: Array<{
    key: string;
    valueJson: unknown;
    sensitivity: "plain" | "secret";
    description?: string | null;
    importedFromEnvAt?: string | null;
    updatedAt: string;
  }>;
  effective: {
    automation: {
      safeModeEnabled: boolean;
      safeModeReason?: string;
      maxHostLoad1m: number;
      minAvailableMemoryMb: number;
    };
    llm: {
      provider: string;
      openAiModel: string;
      openAiPricing: {
        currency: string;
        inputCostPerMillionTokens?: number;
        cachedInputCostPerMillionTokens?: number;
        outputCostPerMillionTokens?: number;
      };
      monthlyBudgetEur: number;
      dailyBudgetEur: number;
      openAiApiKey?: string;
      geminiApiKey?: string;
      anthropicApiKey?: string;
    };
    worker: {
      llmAssistMode: string;
      llmMaxPagesPerRun: number;
      llmMaxTasksPerRun: number;
      llmMinDeterministicConfidence: number;
      llmRequestTimeoutSeconds: number;
      llmIncludeImages: boolean;
      llmReviewMode: string;
      llmReviewMaxPagesPerRun: number;
      llmReviewIncludeImages: boolean;
      llmReviewMinCandidateConfidence: number;
      llmReviewMinFindingSeverity: string;
      llmMaxSpendPerRunEur: number;
      llmMaxSpendPerDocumentEur: number;
      llmMaxSpendPerTextPageEur: number;
      llmMaxSpendPerImagePageEur: number;
      llmEstimatedTextTaskCostEur: number;
      llmEstimatedImageTaskCostEur: number;
      renderedTableExtractionEnabled: boolean;
      renderedTableMaxPagesPerRun: number;
      renderedTableMaxRotationsPerPage: number;
      renderedTableSparseTextLineThreshold: number;
    };
    autoPatch: {
      enabled: boolean;
      autoQueueEligible: boolean;
      autoMergeEnabled: boolean;
      localMergeEnabled: boolean;
      autoApproveLowRisk: boolean;
      openPr: boolean;
      shadowModeEnabled: boolean;
      maxRunsPerDay: number;
      allowedRiskLevel: string;
      provider: string;
      model: string;
      baseBranch: string;
      pollIntervalSeconds: number;
    };
  };
}

export interface TailscaleStatusResponse {
  state: "disabled" | "starting" | "needs_login" | "connected" | "error";
  loginUrl?: string | null;
  hostname?: string | null;
  tailnet?: string | null;
  tailscaleIp?: string | null;
  tailscaleUrl?: string | null;
  backendState?: string | null;
  serveTarget?: string | null;
  lastUpdatedAt?: string | null;
  errorMessage?: string | null;
}

export interface LlmUsageCostTotal {
  currency: string;
  amount: number;
}

export interface LlmUsageTaskSummary {
  task: string;
  provider: string;
  model?: string | null;
  currency?: string | null;
  requestCount: number;
  inputTokens: number;
  cachedInputTokens: number;
  outputTokens: number;
  reasoningTokens: number;
  totalTokens: number;
  estimatedCostAmount: number;
}

export interface LlmUsageSummaryResponse {
  summary: {
    requestCount: number;
    inputTokens: number;
    cachedInputTokens: number;
    outputTokens: number;
    reasoningTokens: number;
    totalTokens: number;
    firstEventAt?: string | null;
    lastEventAt?: string | null;
    estimatedCosts: LlmUsageCostTotal[];
  };
  byTask: LlmUsageTaskSummary[];
  recentEvents: Array<{
    id: string;
    ingestionRunId?: string | null;
    sourceDocumentId?: string | null;
    sourcePageId?: string | null;
    provider: string;
    model?: string | null;
    task: string;
    promptVersion?: string | null;
    responseId?: string | null;
    serviceTier?: string | null;
    inputTokens?: number | null;
    cachedInputTokens?: number | null;
    outputTokens?: number | null;
    reasoningTokens?: number | null;
    totalTokens?: number | null;
    estimatedCostAmount?: number | null;
    estimatedCostCurrency?: string | null;
    createdAt: string;
  }>;
}

export interface RuntimeReviewSummary {
  didWell?: string[];
  likelyWrong?: string[];
  overallAssessment?: string;
}

export interface RuntimeReviewListItem {
  id: string;
  ingestionRunId?: string | null;
  sourceDocumentId: string;
  sourcePageId?: string | null;
  provider: string;
  model?: string | null;
  promptVersion: string;
  deterministicParserVersion: string;
  status: string;
  summary: RuntimeReviewSummary;
  deterministicCandidateCount: number;
  confidence?: number | null;
  warnings: string[];
  createdAt: string;
  updatedAt: string;
  sourceDocument: {
    id: string;
    originalFilename: string;
    mediaType: string;
    status: string;
  };
  sourcePage?: {
    id: string;
    pageNumber: number;
    imageUrl?: string | null;
    textPreview: string;
  } | null;
  findingCount: number;
  pendingFindingCount: number;
  feedbackCount: number;
  pendingFeedbackCount: number;
}

export interface RuntimeReviewFinding {
  id: string;
  reviewId: string;
  severity: "low" | "medium" | "high";
  findingType: string;
  entityType?: string | null;
  currentValue?: unknown;
  suggestedValue?: unknown;
  evidenceText: string;
  citation?: unknown;
  reason?: string | null;
  status: string;
  createdCandidateId?: string | null;
  acceptedAt?: string | null;
  rejectedAt?: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface DeterministicFeedbackItem {
  id: string;
  reviewId: string;
  component: string;
  problem: string;
  suggestedRule: string;
  evidenceText?: string | null;
  severity: "low" | "medium" | "high";
  evidenceCount: number;
  status: string;
  createdAt: string;
  updatedAt: string;
}

export interface RuntimeReviewPageCandidate {
  id: string;
  entityType: string;
  displayName?: string | null;
  rawPayload: unknown;
  normalizedPayload: unknown;
  sourceCitations: unknown[];
  confidence?: number | null;
  reviewState: string;
  extractionSource: string;
  parserVersion?: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface RuntimeReviewCodexAction {
  id: string;
  candidateId: string;
  entityType: string;
  candidateDisplayName?: string | null;
  status: string;
  requestedDecision: string;
  appliedDecision: string;
  proposedDecision: unknown;
  editedPayload?: unknown;
  rationale: string;
  checkedCitations: boolean;
  riskClass: string;
  requiresHuman: boolean;
  confidence?: number | null;
  safetyReport: unknown;
  reviewerName: string;
  reviewerEmail?: string | null;
  finalDecisionId?: string | null;
  refusalAction?: string | null;
  refusalPrompt?: string | null;
  createdAt: string;
  finalizedAt?: string | null;
  finalDecision?: {
    id: string;
    decision: string;
    editedPayload?: unknown;
    notes?: string | null;
    createdAt: string;
  } | null;
}

export interface RuntimeReviewDetail {
  review: RuntimeReviewListItem;
  findings: RuntimeReviewFinding[];
  feedback: DeterministicFeedbackItem[];
  pageExtraction: {
    candidates: RuntimeReviewPageCandidate[];
  };
  codexActions: RuntimeReviewCodexAction[];
}

export interface ParserGapEligibility {
  eligible: boolean;
  acceptedThreshold: number;
  sourceDocumentThreshold: number;
  maxRejected: number;
  reasons: string[];
}

export type ParserGapManualStatus = "collecting" | "eligible" | "merged" | "rejected" | "superseded";

export interface ParserGapListItem {
  id: string;
  status: string;
  component: string;
  gapKey: string;
  summary: string;
  parserVersion: string;
  severity: "low" | "medium" | "high";
  acceptedCount: number;
  rejectedCount: number;
  sourceDocumentCount: number;
  findingCount: number;
  feedbackCount: number;
  eligibility: ParserGapEligibility;
  branchName?: string | null;
  prUrl?: string | null;
  firstSeenAt?: string | null;
  lastSeenAt?: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface ParserGapEvidenceItem {
  id: string;
  sourceKind: "runtime_review_finding" | "deterministic_feedback";
  sourceId: string;
  reviewId: string;
  sourceDocumentId: string;
  sourcePageId?: string | null;
  parserVersion: string;
  component: string;
  gapKey: string;
  humanStatus: string;
  severity: "low" | "medium" | "high";
  findingType?: string | null;
  entityType?: string | null;
  evidenceText?: string | null;
  problem?: string | null;
  suggestedRule?: string | null;
  currentValue?: unknown;
  suggestedValue?: unknown;
  sourceFilename: string;
  pageNumber?: number | null;
  createdAt: string;
  updatedAt: string;
}

export interface AutoPatchRun {
  id: string;
  clusterId: string;
  baseBranch: string;
  branchName: string;
  baseSha?: string | null;
  commitSha?: string | null;
  status: string;
  riskLevel: "low" | "medium" | "high";
  triggerReason?: string | null;
  generatedTestPaths: string[];
  changedFilePaths: string[];
  testReport: unknown;
  evalReport: unknown;
  verificationReport: unknown;
  shadowReport: unknown;
  rollbackReport: unknown;
  rollbackCommitSha?: string | null;
  deploymentStatus: "not_requested" | "queued" | "running" | "deployed" | "failed";
  deploymentRequestedAt?: string | null;
  deploymentStartedAt?: string | null;
  deploymentCompletedAt?: string | null;
  deploymentCommitSha?: string | null;
  deploymentReport: unknown;
  parserVersionBefore?: string | null;
  parserVersionAfter?: string | null;
  approvedForAutoMerge: boolean;
  prUrl?: string | null;
  errorMessage?: string | null;
  startedAt?: string | null;
  completedAt?: string | null;
  rollbackRequestedAt?: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface AutoPatchMetrics {
  totals: {
    total: number;
    successful: number;
    failed: number;
    createdLastDay: number;
    completedLastDay: number;
    successRate: number;
    failureRate: number;
  };
  byStatus: Array<{ status: string; count: number }>;
  byRisk: Array<{ riskLevel: string; count: number }>;
}

export interface CodexImportSummary {
  schemaVersion: string;
  importedAt: string;
  results: Array<{
    candidateId?: string;
    campaignId?: string;
    status: string;
    requestedDecision?: string;
    appliedDecision?: string;
    decisionId?: string;
    proposalId?: string;
    blockReasons?: string[];
    error?: string;
  }>;
}

export interface ParserGapDetail {
  gap: ParserGapListItem;
  evidence: ParserGapEvidenceItem[];
  patchRuns: AutoPatchRun[];
}

export interface TrainingCampaignMetric {
  id?: string;
  campaignId?: string;
  iterationId?: string;
  sourceDocumentId: string;
  ingestionRunId?: string | null;
  status: string;
  pagesTotal: number;
  pagesReviewed: number;
  reviewFailures: number;
  highFindings: number;
  mediumCriticalFindings: number;
  totalCandidateCount: number;
  routeCandidateCount: number;
  duplicateCandidateCount: number;
  routeTablePagesWithoutRoutes: number;
  passed: boolean;
  metrics?: Record<string, unknown>;
  awaitingCodex?: boolean;
  parserClaimCount?: number;
  codexReviewedClaimCount?: number;
  codexTrustedClaimCount?: number;
  codexProposedCount?: number;
  codexAppliedCount?: number;
  codexRejectedCount?: number;
  codexNeedsContextCount?: number;
  codexRefusedCount?: number;
  codexBlockedCount?: number;
  codexFeedbackItems?: number;
  codexFeedbackItemsInserted?: number;
  unreviewedParserClaimCount?: number;
  untrustedParserClaimCount?: number;
  parserVersion?: string | null;
  originalFilename?: string;
}

export interface TrainingCampaignDocument {
  sourceDocumentId: string;
  status: string;
  latestIngestionRunId?: string | null;
  latestMetrics?: Record<string, unknown>;
  originalFilename: string;
  mediaType: string;
  documentStatus: string;
}

export interface TrainingCampaign {
  id: string;
  name: string;
  status: string;
  maxIterations: number;
  acceptanceCriteria: Record<string, unknown>;
  currentIterationId?: string | null;
  autoRunEnabled: boolean;
  autoAcceptFindings: boolean;
  pollIntervalSeconds: number;
  nextActionAt?: string | null;
  lastAutonomousRunAt?: string | null;
  autonomousError?: string | null;
  autonomousState?: Record<string, unknown>;
  documentCount: number;
  documents?: TrainingCampaignDocument[];
  iterations?: Array<{
    id: string;
    campaignId: string;
    iterationNumber: number;
    status: string;
    parserVersion?: string | null;
    summary?: Record<string, unknown>;
    startedAt?: string | null;
    completedAt?: string | null;
  }>;
  metrics?: TrainingCampaignMetric[];
}

export interface TrainingCampaignEvent {
  id: string;
  campaignId: string;
  iterationId?: string | null;
  sourceDocumentId?: string | null;
  ingestionRunId?: string | null;
  sourcePageId?: string | null;
  eventType: string;
  phase: string;
  status: string;
  message: string;
  payload: Record<string, unknown>;
  createdAt: string;
}

export interface TrainingCampaignHistoryItem {
  iterationId: string;
  iterationNumber: number;
  iterationStatus: string;
  ingestionRunId?: string | null;
  runStatus?: string | null;
  runCreatedAt?: string | null;
  runCompletedAt?: string | null;
  sourceDocumentId: string;
  originalFilename: string;
  sourcePageId?: string | null;
  pageNumber?: number | null;
  imageUrl?: string | null;
  textPreview: string;
  parser?: string | null;
  mode?: string | null;
  confidence?: number | null;
  warnings: string[];
  candidateCount: number;
  deterministicCandidateCount: number;
  assistedCandidateCount: number;
  runtimeReviewCount: number;
  pendingReviewCount: number;
  findingCount: number;
  pendingFindingCount: number;
  feedbackCount: number;
  pendingFeedbackCount: number;
  codexReviewedCount: number;
  codexTrustedCount: number;
  codexProposedCount: number;
  codexAppliedCount: number;
  codexBlockedCount: number;
  codexRefusedCount: number;
  latestReviewAt?: string | null;
}

export function parserGapsPath(input: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): string {
  const params = new URLSearchParams({ status: input.status ?? "eligible" });
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return `/api/parser-gaps?${params.toString()}`;
}

export function parserGapStatusPath(gapId: string): string {
  return `/api/parser-gaps/${encodeURIComponent(gapId)}/status`;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${body}`);
  }

  return (await response.json()) as T;
}

function paginationParams(input: { q?: string; limit?: number; offset?: number } = {}): URLSearchParams {
  const params = new URLSearchParams();
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return params;
}

export async function fetchDocumentsPage(input: {
  q?: string;
  runStatus?: "all" | "active" | "queued" | "processing" | "completed" | "failed" | "no_run";
  limit?: number;
  offset?: number;
} = {}): Promise<PaginatedSourceDocuments> {
  const params = paginationParams(input);
  if (input.runStatus) {
    params.set("runStatus", input.runStatus);
  }
  return requestJson(`/api/documents?${params.toString()}`);
}

export async function fetchDocuments(input: {
  q?: string;
  runStatus?: "all" | "active" | "queued" | "processing" | "completed" | "failed" | "no_run";
  limit?: number;
  offset?: number;
} = {}): Promise<SourceDocument[]> {
  const body = await fetchDocumentsPage(input);
  return body.documents;
}

export async function fetchDocumentPagesPage(documentId: string, input: {
  limit?: number;
  offset?: number;
} = {}): Promise<PaginatedSourcePages> {
  const params = paginationParams(input);
  return requestJson(`/api/documents/${documentId}/pages?${params.toString()}`);
}

export async function fetchDocumentPages(documentId: string, input: {
  limit?: number;
  offset?: number;
} = {}): Promise<SourcePage[]> {
  const body = await fetchDocumentPagesPage(documentId, input);
  return body.pages;
}

export async function uploadDocument(file: File): Promise<void> {
  const data = new FormData();
  data.append("file", file);
  await requestJson("/api/documents", {
    method: "POST",
    body: data
  });
}

export async function deleteDocument(input: {
  documentId: string;
  mode: "original_only" | "document_and_ingestion_data";
}): Promise<Record<string, unknown>> {
  return requestJson(`/api/documents/${input.documentId}`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: input.mode })
  });
}

export async function fetchCandidates(input: {
  state?: string;
  type?: string;
  extractionSource?: string;
  documentId?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<CandidateEntity[]> {
  const params = new URLSearchParams({
    state: input.state ?? "pending"
  });
  if (input.type) {
    params.set("type", input.type);
  }
  if (input.extractionSource) {
    params.set("extractionSource", input.extractionSource);
  }
  if (input.documentId) {
    params.set("documentId", input.documentId);
  }
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }

  const body = await requestJson<{ candidates: CandidateEntity[] }>(
    `/api/candidates?${params.toString()}`
  );
  return body.candidates;
}

export async function fetchCandidatesPage(input: {
  state?: string;
  type?: string;
  extractionSource?: string;
  documentId?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<{ candidates: CandidateEntity[]; pagination: PaginationMeta }> {
  const params = new URLSearchParams({
    state: input.state ?? "pending"
  });
  if (input.type) {
    params.set("type", input.type);
  }
  if (input.extractionSource) {
    params.set("extractionSource", input.extractionSource);
  }
  if (input.documentId) {
    params.set("documentId", input.documentId);
  }
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return requestJson(`/api/candidates?${params.toString()}`);
}

export async function fetchCodexCandidateReviewContexts(input: {
  state?: string;
  type?: string;
  documentId?: string;
  limit?: number;
} = {}): Promise<Record<string, unknown>> {
  const params = new URLSearchParams({ state: input.state ?? "pending" });
  if (input.type) {
    params.set("type", input.type);
  }
  if (input.documentId) {
    params.set("documentId", input.documentId);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  return requestJson(`/api/codex/candidate-review-contexts?${params.toString()}`);
}

export async function importCodexCandidateDecisions(payload: unknown): Promise<CodexImportSummary> {
  return requestJson("/api/codex/candidate-decisions/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export async function fetchCodexCandidateDecisionProposals(input: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<CodexCandidateDecisionProposal[]> {
  const body = await fetchCodexCandidateDecisionProposalsPage(input);
  return body.proposals;
}

export async function fetchCodexCandidateDecisionProposalsPage(input: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<PaginatedCodexCandidateDecisionProposals> {
  const params = new URLSearchParams({ status: input.status ?? "proposed" });
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return requestJson(`/api/codex/candidate-decision-proposals?${params.toString()}`);
}

export async function finalizeCodexCandidateDecisionProposal(input: {
  proposalId: string;
  action: "approve" | "refuse";
  reviewerName: string;
  reviewerEmail?: string;
  refusalAction?: "abort" | "send_back_to_campaign";
  refusalPrompt?: string;
}): Promise<Record<string, unknown>> {
  return requestJson(`/api/codex/candidate-decision-proposals/${input.proposalId}/finalize`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      action: input.action,
      reviewerName: input.reviewerName,
      reviewerEmail: input.reviewerEmail,
      refusalAction: input.refusalAction,
      refusalPrompt: input.refusalPrompt
    })
  });
}

export async function reviewCandidate(input: {
  candidateId: string;
  reviewerName: string;
  reviewerEmail?: string;
  decision: "approved" | "edited" | "rejected" | "needs_more_context" | "merged";
  editedPayload?: unknown;
  notes?: string;
}): Promise<void> {
  await requestJson(`/api/candidates/${input.candidateId}/review`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      reviewerName: input.reviewerName,
      reviewerEmail: input.reviewerEmail,
      decision: input.decision,
      editedPayload: input.editedPayload,
      notes: input.notes
    })
  });
}

export async function repairCandidate(input: {
  candidateId: string;
  includeImage?: boolean;
}): Promise<StructuredExtractionResult> {
  const body = await requestJson<{ result: StructuredExtractionResult }>(
    `/api/candidates/${input.candidateId}/repair`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        includeImage: input.includeImage ?? true
      })
    }
  );
  return body.result;
}

export async function extractSourcePage(input: {
  sourcePageId: string;
  task?: string;
  includeImage?: boolean;
  writeCandidates?: boolean;
}): Promise<{ result: StructuredExtractionResult; insertedCandidateIds: string[] }> {
  return requestJson(`/api/source-pages/${input.sourcePageId}/extract`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      task: input.task,
      includeImage: input.includeImage ?? true,
      writeCandidates: input.writeCandidates ?? false
    })
  });
}

export async function fetchRuntimeSettings(): Promise<RuntimeSettingsResponse> {
  return requestJson("/api/runtime-settings");
}

export async function fetchTailscaleStatus(): Promise<TailscaleStatusResponse> {
  return requestJson("/api/tailscale/status");
}

export async function updateRuntimeSetting(input: {
  key: string;
  value: unknown;
  sensitivity?: "plain" | "secret";
  description?: string;
}): Promise<RuntimeSettingsResponse["effective"]> {
  const body = await requestJson<{ effective: RuntimeSettingsResponse["effective"] }>(
    `/api/runtime-settings/${encodeURIComponent(input.key)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        value: input.value,
        sensitivity: input.sensitivity ?? "plain",
        description: input.description
      })
    }
  );
  return body.effective;
}

export async function fetchLlmUsageSummary(): Promise<LlmUsageSummaryResponse> {
  return requestJson("/api/llm-usage/summary");
}

export async function fetchRuntimeReviews(input: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<RuntimeReviewListItem[]> {
  const body = await fetchRuntimeReviewsPage(input);
  return body.reviews;
}

export async function fetchRuntimeReviewsPage(input: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<{ reviews: RuntimeReviewListItem[]; pagination: PaginationMeta }> {
  const params = new URLSearchParams({ status: input.status ?? "pending" });
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return requestJson(`/api/runtime-reviews?${params.toString()}`);
}

export async function fetchRuntimeReview(reviewId: string): Promise<RuntimeReviewDetail> {
  return requestJson(`/api/runtime-reviews/${reviewId}`);
}

export async function acceptRuntimeReviewFinding(input: {
  reviewId: string;
  findingId: string;
}): Promise<{ ok: boolean; createdCandidateId?: string | null }> {
  return requestJson(`/api/runtime-reviews/${input.reviewId}/findings/${input.findingId}/accept`, {
    method: "POST"
  });
}

export async function rejectRuntimeReviewFinding(input: { reviewId: string; findingId: string }): Promise<void> {
  await requestJson(`/api/runtime-reviews/${input.reviewId}/findings/${input.findingId}/reject`, {
    method: "POST"
  });
}

export async function updateDeterministicFeedbackStatus(input: {
  feedbackId: string;
  status: "pending" | "useful" | "ignored" | "implemented";
}): Promise<void> {
  await requestJson(`/api/deterministic-feedback/${input.feedbackId}/status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status: input.status })
  });
}

export async function fetchParserGaps(input: {
  status?: string;
  q?: string;
  limit?: number;
} = {}): Promise<ParserGapListItem[]> {
  const body = await fetchParserGapsPage(input);
  return body.gaps;
}

export async function fetchParserGapsPage(input: {
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<{ gaps: ParserGapListItem[]; pagination: PaginationMeta }> {
  const body = await requestJson<{ gaps: ParserGapListItem[]; pagination: PaginationMeta }>(parserGapsPath(input));
  return body;
}

export async function fetchParserGap(gapId: string): Promise<ParserGapDetail> {
  return requestJson(`/api/parser-gaps/${gapId}`);
}

export async function refreshParserGaps(): Promise<{ evidenceRows: number; clustersUpdated: number }> {
  return requestJson("/api/parser-gaps/refresh", { method: "POST" });
}

export async function updateParserGapStatus(input: {
  gapId: string;
  status: ParserGapManualStatus;
}): Promise<ParserGapListItem> {
  const body = await requestJson<{ gap: ParserGapListItem }>(parserGapStatusPath(input.gapId), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status: input.status })
  });
  return body.gap;
}

export async function createParserGapPatchRun(input: {
  gapId: string;
  baseBranch?: string;
  triggerReason?: string;
}): Promise<AutoPatchRun> {
  const body = await requestJson<{ run: AutoPatchRun }>(`/api/parser-gaps/${input.gapId}/patch-runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...(input.baseBranch ? { baseBranch: input.baseBranch } : {}),
      triggerReason: input.triggerReason
    })
  });
  return body.run;
}

export async function cancelAutoPatchRun(runId: string): Promise<AutoPatchRun> {
  const body = await requestJson<{ run: AutoPatchRun }>(`/api/auto-patch-runs/${runId}/cancel`, {
    method: "POST"
  });
  return body.run;
}

export async function approveAutoPatchRunAutoMerge(runId: string): Promise<AutoPatchRun> {
  const body = await requestJson<{ run: AutoPatchRun }>(`/api/auto-patch-runs/${runId}/approve-auto-merge`, {
    method: "POST"
  });
  return body.run;
}

export async function requestAutoPatchRollback(runId: string): Promise<AutoPatchRun> {
  const body = await requestJson<{ run: AutoPatchRun }>(`/api/auto-patch-runs/${runId}/rollback`, {
    method: "POST"
  });
  return body.run;
}

export async function fetchAutoPatchMetrics(): Promise<AutoPatchMetrics> {
  return requestJson("/api/auto-patch-runs/metrics");
}

export async function fetchAutoPatchRuns(input: {
  status?: string;
  clusterId?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<AutoPatchRun[]> {
  const body = await fetchAutoPatchRunsPage(input);
  return body.runs;
}

export async function fetchAutoPatchRunsPage(input: {
  status?: string;
  clusterId?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<{ runs: AutoPatchRun[]; pagination: PaginationMeta }> {
  const params = new URLSearchParams({ status: input.status ?? "all" });
  if (input.clusterId) {
    params.set("clusterId", input.clusterId);
  }
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return requestJson(`/api/auto-patch-runs?${params.toString()}`);
}

export async function fetchCodexAcceptanceCriteriaContexts(input: {
  campaignId?: string;
  limit?: number;
} = {}): Promise<Record<string, unknown>> {
  const params = new URLSearchParams();
  if (input.campaignId) {
    params.set("campaignId", input.campaignId);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  const query = params.toString();
  return requestJson(`/api/codex/acceptance-criteria-contexts${query ? `?${query}` : ""}`);
}

export async function importCodexAcceptanceCriteriaProposals(payload: unknown): Promise<CodexImportSummary> {
  return requestJson("/api/codex/acceptance-criteria/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export async function fetchTrainingCampaigns(input: {
  q?: string;
  status?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<TrainingCampaign[]> {
  const body = await fetchTrainingCampaignsPage(input);
  return body.campaigns;
}

export async function fetchTrainingCampaignsPage(input: {
  q?: string;
  status?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<{ campaigns: TrainingCampaign[]; pagination: PaginationMeta }> {
  const params = new URLSearchParams({ status: input.status ?? "all" });
  if (input.q) {
    params.set("q", input.q);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  if (input.offset) {
    params.set("offset", String(input.offset));
  }
  return requestJson(`/api/training-campaigns?${params.toString()}`);
}

export async function fetchTrainingCampaign(campaignId: string): Promise<TrainingCampaign> {
  const body = await requestJson<{ campaign: TrainingCampaign }>(`/api/training-campaigns/${campaignId}`);
  return body.campaign;
}

export async function fetchTrainingCampaignActivity(input: {
  campaignId: string;
  after?: string;
  limit?: number;
}): Promise<TrainingCampaignEvent[]> {
  const params = new URLSearchParams();
  if (input.after) {
    params.set("after", input.after);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }
  const query = params.toString();
  const body = await requestJson<{ events: TrainingCampaignEvent[] }>(
    `/api/training-campaigns/${input.campaignId}/activity${query ? `?${query}` : ""}`
  );
  return body.events;
}

export async function fetchTrainingCampaignHistory(campaignId: string): Promise<TrainingCampaignHistoryItem[]> {
  const body = await requestJson<{ history: TrainingCampaignHistoryItem[] }>(`/api/training-campaigns/${campaignId}/history`);
  return body.history;
}

export async function createTrainingCampaign(input: {
  name: string;
  sourceDocumentIds: string[];
  maxIterations: number;
  autoRunEnabled: boolean;
  autoAcceptFindings: boolean;
  pollIntervalSeconds: number;
}): Promise<TrainingCampaign> {
  const body = await requestJson<{ campaign: TrainingCampaign }>("/api/training-campaigns", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: input.name,
      sourceDocumentIds: input.sourceDocumentIds,
      maxIterations: input.maxIterations,
      autoRunEnabled: input.autoRunEnabled,
      autoAcceptFindings: input.autoAcceptFindings,
      pollIntervalSeconds: input.pollIntervalSeconds,
      acceptanceCriteria: {}
    })
  });
  return body.campaign;
}

export async function startTrainingCampaign(campaignId: string): Promise<TrainingCampaign> {
  const body = await requestJson<{ campaign: TrainingCampaign }>(`/api/training-campaigns/${campaignId}/start`, {
    method: "POST"
  });
  return body.campaign;
}

export async function pauseTrainingCampaign(campaignId: string): Promise<TrainingCampaign> {
  const body = await requestJson<{ campaign: TrainingCampaign }>(`/api/training-campaigns/${campaignId}/pause`, {
    method: "POST"
  });
  return body.campaign;
}

export async function abortTrainingCampaign(campaignId: string, reason?: string): Promise<TrainingCampaign> {
  const body = await requestJson<{ campaign: TrainingCampaign }>(`/api/training-campaigns/${campaignId}/abort`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason })
  });
  return body.campaign;
}
