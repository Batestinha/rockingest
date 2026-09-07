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
  sourceStatus: string | null;
  monitoringStatus: string | null;
  checkStatus: string | null;
  runStatus: string | null;
  codexQueuedCount: number;
  codexRunningCount: number;
  codexRateLimitedCount: number;
  codexFailedCount: number;
  codexSucceededCount: number;
  pageCount: number;
  candidateCount: number;
  awaitingFinalStampCount: number;
  finalStampedCount: number;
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
  if (row.codexFailedCount > 0 && row.codexSucceededCount === 0) return "failed";
  if (row.codexSucceededCount > 0 || row.awaitingFinalStampCount > 0 || row.finalStampedCount > 0) return "complete";
  if (parse === "complete" && row.candidateCount > 0) return "queued";
  return "not_started";
}

export function buildSourceWorkflowStatus(row: WorkflowStatusRow): SourceWorkflowStatus {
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
    submissionCount: nonnegative(row.submissionCount)
  };
  const capture = capturePhase(normalized);
  const parse = parsePhase(normalized);
  const codex = codexPhase(normalized, parse);
  const humanReview: WorkflowPhaseState = normalized.awaitingFinalStampCount > 0
    ? "awaiting_action"
    : normalized.finalStampedCount > 0
    ? "complete"
    : "not_started";
  const submission: WorkflowPhaseState = normalized.submissionCount > 0
    ? "complete"
    : normalized.finalStampedCount > 0
    ? "awaiting_action"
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
  } else if (submission === "awaiting_action") {
    currentActivity = "ready_to_submit";
    nextAction = "map_and_submit";
  } else if (submission === "complete") {
    currentActivity = "complete";
    nextAction = "inspect_receipt";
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
    phases: { capture, parse, codex, humanReview, submission },
    counts: {
      pages: normalized.pageCount,
      candidates: normalized.candidateCount,
      codexQueued: normalized.codexQueuedCount + normalized.codexRateLimitedCount,
      codexRunning: normalized.codexRunningCount,
      awaitingFinalStamp: normalized.awaitingFinalStampCount,
      finalStamped: normalized.finalStampedCount,
      submissions: normalized.submissionCount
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
