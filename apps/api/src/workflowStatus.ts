import type { SourceReviewReadiness } from "./reconciliationCoordinator.js";

export type EvidenceWorkflowReadiness = SourceReviewReadiness & { status: "current" | "truncated" | "unavailable" };
export type WorkflowPhaseState =
  | "not_started"
  | "queued"
  | "active"
  | "complete"
  | "failed"
  | "paused"
  | "awaiting_action"
  | "rate_limited";

export interface WorkflowStatusRow extends Record<string, unknown> {
  sourceId: string;
  sourceKind: "file" | "web";
  displayName: string;
  sourceUrl: string | null;
  documentId: string | null;
  latestDocumentId?: string | null;
  sourceStatus: string | null;
  monitoringStatus: string | null;
  checkStatus: string | null;
  runStatus: string | null;
  runId?: string | null;
  codexQueuedCount: number;
  codexRunningCount: number;
  codexRateLimitedCount: number;
  codexFailedCount: number;
  codexSucceededCount: number;
  pageCount: number;
  candidateCount: number;
  awaitingFinalStampCount: number;
  finalStampedCount: number;
  publishableFinalStampedCount?: number;
  submissionCount: number;
  createdAt: Date | string;
  updatedAt: Date | string;
  lastActivityAt: Date | string;
  nextScheduledAt: Date | string | null;
}

export interface SourceWorkflowStatus {
  sourceId: string;
  sourceKind: "file" | "web";
  displayName: string;
  sourceUrl: string | null;
  documentId: string | null;
  latestDocumentId: string | null;
  runId: string | null;
  evidenceReview?: EvidenceWorkflowReadiness;
  phases: {
    capture: WorkflowPhaseState;
    parse: WorkflowPhaseState;
    codex: WorkflowPhaseState;
    humanReview: WorkflowPhaseState;
    submission: WorkflowPhaseState;
  };
  counts: {
    pages: number;
    candidates: number;
    codexQueued: number;
    codexRunning: number;
    awaitingFinalStamp: number;
    finalStamped: number;
    submissions: number;
  };
  currentActivity: string;
  errorCode: string | null;
  nextAction: string;
  active: boolean;
  pollAfterMs: 5000 | 30000;
  timestamps: {
    createdAt: string;
    updatedAt: string;
    lastActivityAt: string;
    nextScheduledAt: string | null;
  };
}

function nonnegative(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.max(0, Math.trunc(parsed)) : 0;
}

function iso(value: Date | string): string {
  return value instanceof Date ? value.toISOString() : new Date(value).toISOString();
}

function capturePhase(row: WorkflowStatusRow): WorkflowPhaseState {
  if (row.sourceKind === "file") return "complete";
  if (row.monitoringStatus === "paused") return "paused";
  if (row.checkStatus === "processing") return "active";
  if (row.checkStatus === "queued" || row.checkStatus === null) return "queued";
  if (row.checkStatus === "failed") return "failed";
  return "complete";
}

function parsePhase(row: WorkflowStatusRow): WorkflowPhaseState {
  if (!row.documentId) return "not_started";
  if (row.runStatus === "queued") return "queued";
  if (row.runStatus === "processing") return "active";
  if (row.runStatus === "failed" || row.sourceStatus === "failed") return "failed";
  if (row.runStatus === "completed" || row.sourceStatus === "processed") return "complete";
  return "not_started";
}

function codexPhase(row: WorkflowStatusRow, parse: WorkflowPhaseState): WorkflowPhaseState {
  if (row.codexRunningCount > 0) return "active";
  if (row.codexRateLimitedCount > 0) return "rate_limited";
  if (row.codexQueuedCount > 0) return "queued";
  if (row.codexFailedCount > 0) return "failed";
  if (parse === "complete" && row.pageCount > 0 && row.codexSucceededCount >= row.pageCount) return "complete";
  if (parse === "complete" && row.pageCount > row.codexSucceededCount) return "queued";
  if (parse === "complete" && row.candidateCount > 0) return "queued";
  return "not_started";
}

export function buildSourceWorkflowStatus(row: WorkflowStatusRow, evidenceReview?: EvidenceWorkflowReadiness): SourceWorkflowStatus {
  const normalized: WorkflowStatusRow = {
    ...row,
    codexQueuedCount: nonnegative(row.codexQueuedCount),
    codexRunningCount: nonnegative(row.codexRunningCount),
    codexRateLimitedCount: nonnegative(row.codexRateLimitedCount),
    codexFailedCount: nonnegative(row.codexFailedCount),
    codexSucceededCount: nonnegative(row.codexSucceededCount),
    pageCount: nonnegative(row.pageCount),
    candidateCount: nonnegative(row.candidateCount),
    awaitingFinalStampCount: nonnegative(row.awaitingFinalStampCount),
    finalStampedCount: nonnegative(row.finalStampedCount),
    publishableFinalStampedCount: nonnegative(row.publishableFinalStampedCount ?? row.finalStampedCount),
    submissionCount: nonnegative(row.submissionCount)
  };
  const capture = capturePhase(normalized);
  const parse = parsePhase(normalized);
  const codex = codexPhase(normalized, parse);
  const evidencePending = evidenceReview && (!evidenceReview.complete || evidenceReview.status !== "current");
  const humanReview: WorkflowPhaseState = normalized.awaitingFinalStampCount > 0 || evidencePending
    ? "awaiting_action"
    : normalized.finalStampedCount > 0 || (evidenceReview?.totalSubjects ?? 0) > 0
    ? "complete"
    : "not_started";
  const submission: WorkflowPhaseState = normalized.submissionCount < normalized.publishableFinalStampedCount! || (evidenceReview?.pendingPublication ?? 0) > 0
    ? "awaiting_action"
    : humanReview === "complete" && (!evidenceReview || evidenceReview.publicationComplete)
    ? "complete"
    : "not_started";

  let currentActivity = "waiting";
  let nextAction = "wait";
  let errorCode: string | null = null;
  if (capture === "paused") {
    currentActivity = "paused";
    nextAction = "resume_monitoring";
  } else if (capture === "failed") {
    currentActivity = "failed";
    nextAction = "retry_capture";
    errorCode = "web_capture_failed";
  } else if (capture === "queued") {
    currentActivity = "capture_queued";
  } else if (capture === "active") {
    currentActivity = "capturing";
  } else if (parse === "failed") {
    currentActivity = "failed";
    nextAction = "reingest";
    errorCode = "deterministic_ingestion_failed";
  } else if (parse === "queued" || parse === "active") {
    currentActivity = parse === "active" ? "parsing" : "parse_queued";
  } else if (codex === "failed") {
    currentActivity = "failed";
    nextAction = "inspect_codex_runtime";
    errorCode = "codex_job_failed";
  } else if (codex === "rate_limited") {
    currentActivity = "waiting_rate_limit";
    nextAction = "wait";
    errorCode = "codex_rate_limited";
  } else if (codex === "queued" || codex === "active") {
    currentActivity = codex === "active" ? "codex_review" : "codex_queued";
  } else if (humanReview === "awaiting_action") {
    currentActivity = "awaiting_final_stamp";
    nextAction = "final_stamp";
    if (evidenceReview?.status === "unavailable" || evidenceReview?.status === "truncated") {
      currentActivity = "evidence_readiness_incomplete"; nextAction = "inspect_evidence_queue";
    } else if ((evidenceReview?.pendingEvidenceImports ?? 0) > 0 || (evidenceReview?.uninterpretedEvidenceItems ?? 0) > 0) {
      currentActivity = "awaiting_source_interpretation"; nextAction = "review_source_evidence";
    } else if ((evidenceReview?.unclusteredCandidates ?? 0) > 0) {
      currentActivity = "awaiting_source_reconciliation"; nextAction = "reconcile_source_candidates";
    } else if ((evidenceReview?.stale ?? 0) > 0 || (evidenceReview?.blocked ?? 0) > 0) {
      currentActivity = "evidence_needs_review"; nextAction = "resolve_stale_or_blocked_evidence";
    }
  } else if (submission === "awaiting_action") {
    currentActivity = "ready_to_submit";
    nextAction = "map_and_submit";
  } else if (submission === "complete") {
    currentActivity = "complete";
    nextAction = normalized.submissionCount + (evidenceReview?.submitted ?? 0) > 0 ? "inspect_receipt" : "inspect_final_decisions";
  }

  const active = [capture, parse, codex].some((phase) => (
    phase === "queued" || phase === "active" || phase === "rate_limited"
  ));
  return {
    sourceId: normalized.sourceId,
    sourceKind: normalized.sourceKind,
    displayName: normalized.displayName,
    sourceUrl: normalized.sourceUrl,
    documentId: normalized.documentId,
    latestDocumentId: normalized.latestDocumentId ?? normalized.documentId,
    runId: normalized.runId ?? null,
    ...(evidenceReview ? { evidenceReview } : {}),
    phases: { capture, parse, codex, humanReview, submission },
    counts: {
      pages: normalized.pageCount,
      candidates: normalized.candidateCount,
      codexQueued: normalized.codexQueuedCount + normalized.codexRateLimitedCount,
      codexRunning: normalized.codexRunningCount,
      awaitingFinalStamp: normalized.awaitingFinalStampCount + (evidenceReview?.pending ?? 0) + (evidenceReview?.stale ?? 0) + (evidenceReview?.blocked ?? 0),
      finalStamped: normalized.finalStampedCount + (evidenceReview?.currentApproved ?? 0),
      submissions: normalized.submissionCount + (evidenceReview?.submitted ?? 0)
    },
    currentActivity,
    errorCode,
    nextAction,
    active,
    pollAfterMs: active ? 5000 : 30000,
    timestamps: {
      createdAt: iso(normalized.createdAt),
      updatedAt: iso(normalized.updatedAt),
      lastActivityAt: iso(normalized.lastActivityAt),
      nextScheduledAt: normalized.nextScheduledAt ? iso(normalized.nextScheduledAt) : null
    }
  };
}

export const workflowStatusInternals = { capturePhase, parsePhase, codexPhase, nonnegative };
