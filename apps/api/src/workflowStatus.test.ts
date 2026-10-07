import assert from "node:assert/strict";
import test from "node:test";
import { buildSourceWorkflowStatus, type WorkflowStatusRow } from "./workflowStatus.js";
import type { EvidenceWorkflowReadiness } from "./workflowStatus.js";

const base: WorkflowStatusRow = {
  sourceId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  sourceKind: "file",
  displayName: "guide.pdf",
  sourceUrl: null,
  documentId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  sourceStatus: "processed",
  monitoringStatus: null,
  checkStatus: null,
  runStatus: "completed",
  codexQueuedCount: 0,
  codexRunningCount: 0,
  codexRateLimitedCount: 0,
  codexFailedCount: 0,
  codexSucceededCount: 10,
  pageCount: 10,
  candidateCount: 4,
  awaitingFinalStampCount: 1,
  finalStampedCount: 0,
  submissionCount: 0,
  createdAt: "2026-09-07T10:00:00.000Z",
  updatedAt: "2026-09-07T10:01:00.000Z",
  lastActivityAt: "2026-09-07T10:02:00.000Z",
  nextScheduledAt: null
};

test("reports the complete five-phase source workflow and an explicit next action", () => {
  const status = buildSourceWorkflowStatus(base);
  assert.deepEqual(status.phases, {
    capture: "complete",
    parse: "complete",
    codex: "complete",
    humanReview: "awaiting_action",
    submission: "not_started"
  });
  assert.equal(status.currentActivity, "awaiting_final_stamp");
  assert.equal(status.nextAction, "final_stamp");
  assert.equal(status.pollAfterMs, 30000);
  assert.equal(status.errorCode, null);
});

test("uses five-second polling for active work and exposes only a sanitized failure code", () => {
  const active = buildSourceWorkflowStatus({ ...base, runStatus: "processing", codexSucceededCount: 0 });
  assert.equal(active.active, true);
  assert.equal(active.pollAfterMs, 5000);
  assert.equal(active.currentActivity, "parsing");

  const failed = buildSourceWorkflowStatus({
    ...base,
    sourceStatus: "failed",
    runStatus: "failed",
    codexSucceededCount: 0,
    awaitingFinalStampCount: 0
  });
  assert.equal(failed.errorCode, "deterministic_ingestion_failed");
  assert.equal(failed.nextAction, "reingest");
  assert.equal(JSON.stringify(failed).includes("raw"), false);
});

test("represents a paused monitored URL without erasing completed evidence", () => {
  const status = buildSourceWorkflowStatus({
    ...base,
    sourceId: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    sourceKind: "web",
    sourceUrl: "https://example.test/guide",
    monitoringStatus: "paused",
    checkStatus: "completed",
    nextScheduledAt: null
  });
  assert.equal(status.phases.capture, "paused");
  assert.equal(status.nextAction, "resume_monitoring");
  assert.equal(status.counts.pages, 10);
});

const ready: EvidenceWorkflowReadiness = { sourceDocumentId: base.documentId!, status: "current", totalSubjects: 2, checkedSubjects: 2, currentApproved: 2,
  pending: 0, stale: 0, blocked: 0, unclusteredCandidates: 0, truncated: false, complete: true, currentApprovedPublishable: 1, pendingPublication: 0,
  submitted: 1, publicationComplete: true, pendingEvidenceImports: 0, uninterpretedEvidenceItems: 0 };
test("a historical receipt cannot hide pending evidence imports or stale human reviews", () => {
  const row = { ...base, awaitingFinalStampCount: 0, finalStampedCount: 1, submissionCount: 1 };
  for (const incomplete of [
    { ...ready, pendingEvidenceImports: 1, complete: false, publicationComplete: false },
    { ...ready, uninterpretedEvidenceItems: 1, complete: false, publicationComplete: false },
    { ...ready, stale: 1, complete: false, publicationComplete: false },
    { ...ready, status: "unavailable" as const, complete: false, publicationComplete: false }
  ]) {
    const status = buildSourceWorkflowStatus(row, incomplete);
    assert.equal(status.phases.humanReview, "awaiting_action"); assert.notEqual(status.phases.submission, "complete"); assert.notEqual(status.currentActivity, "complete");
  }
  assert.equal(buildSourceWorkflowStatus(row, ready).phases.submission, "complete");
});
test("current reviewed evidence still waits for its own Catalog receipt", () => {
  const status = buildSourceWorkflowStatus({ ...base, awaitingFinalStampCount: 0, finalStampedCount: 1, submissionCount: 1 }, { ...ready, submitted: 0, pendingPublication: 1, publicationComplete: false });
  assert.equal(status.phases.humanReview, "complete"); assert.equal(status.phases.submission, "awaiting_action"); assert.equal(status.nextAction, "map_and_submit");
  assert.equal(status.counts.finalStamped, 3);
});

test("non-publishable final decisions complete review without demanding a Catalog submission", () => {
  const status = buildSourceWorkflowStatus({ ...base, awaitingFinalStampCount: 0, finalStampedCount: 2, publishableFinalStampedCount: 0 });
  assert.equal(status.counts.finalStamped, 2);
  assert.equal(status.phases.humanReview, "complete");
  assert.equal(status.phases.submission, "complete");
  assert.equal(status.nextAction, "inspect_final_decisions");
});

test("successful pages cannot hide one failed or missing required review",()=>{
  const failed=buildSourceWorkflowStatus({...base,codexSucceededCount:9,codexFailedCount:1});
  assert.equal(failed.phases.codex,"failed");
  assert.notEqual(failed.currentActivity,"complete");
  const missing=buildSourceWorkflowStatus({...base,codexSucceededCount:9});
  assert.equal(missing.phases.codex,"queued");
  assert.notEqual(missing.currentActivity,"complete");
});
