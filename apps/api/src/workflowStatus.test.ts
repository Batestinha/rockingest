import assert from "node:assert/strict";
import test from "node:test";
import { buildSourceWorkflowStatus, type WorkflowStatusRow } from "./workflowStatus.js";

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
  codexSucceededCount: 1,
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
