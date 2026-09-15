import assert from "node:assert/strict";
import test from "node:test";
import type { Pool } from "pg";
import {
  codexErrorCode,
  codexRetryDelaySeconds,
  codexRepairTask,
  succeedCodexJob,
  deferCodexJobForAuth
} from "./codexJobQueue.js";

test("topo cursor continuation is committed atomically with its completed durable job", async () => {
  const calls: Array<{ statement: string; values: unknown[] }> = [];
  const database = { connect: async () => ({
    query: async (statement: string, values: unknown[] = []) => { calls.push({ statement, values }); return { rowCount: 1 }; },
    release() {}
  }) } as unknown as Pool;
  const job = { id: "11111111-1111-4111-8111-111111111111", workload: "targeted_repair" as const,
    resourceType: "ingestion_run", resourceId: "22222222-2222-4222-8222-222222222222", attemptCount: 1, input: { task: "match_topo_labels" } };
  const continuation = { task: "match_topo_labels", afterArtifactId: "33333333-3333-4333-8333-333333333333" };
  await succeedCodexJob(database, job, { artifactCount: 25 }, continuation);
  const insertIndex = calls.findIndex(call => call.statement.startsWith("INSERT INTO codex_jobs"));
  assert.ok(insertIndex > calls.findIndex(call => call.statement.startsWith("UPDATE codex_jobs")));
  assert.ok(insertIndex < calls.findIndex(call => call.statement === "COMMIT"));
  assert.deepEqual(calls[insertIndex]!.values, [job.resourceType, job.resourceId, continuation]);
  calls.length = 0;
  await assert.rejects(succeedCodexJob(database, job, {}, { ...continuation, afterArtifactId: "changed cursor" }), /Invalid bounded/u);
  assert.equal(calls.at(-1)?.statement, "ROLLBACK");
  assert.ok(!calls.some(call => call.statement === "COMMIT"));
});

test("targeted repair consumes its persisted task and rejects unknown actions", () => {
  const job = { id: "job", workload: "targeted_repair" as const, resourceType: "candidate", resourceId: "candidate", attemptCount: 1, input: { task: "match_topo_labels" } };
  assert.equal(codexRepairTask(job), "match_topo_labels");
  assert.throws(() => codexRepairTask({ ...job, input: {} }), /input_json task/u);
  assert.throws(() => codexRepairTask({ ...job, input: { task: "publish_without_review" } }), /allowlisted/u);
  assert.equal(codexRepairTask({ ...job, workload: "candidate_review" }), null);
});

test("Codex runtime errors collapse to bounded non-secret codes", () => {
  assert.equal(codexErrorCode(new Error("401 unauthorized token secret")), "codex_auth_unavailable");
  assert.equal(codexErrorCode(new Error("429 rate_limit_exceeded")), "subscription_rate_limited");
  assert.equal(codexErrorCode(new Error("process timed out")), "codex_timeout");
  assert.equal(codexErrorCode(new Error("arbitrary upstream text")), "codex_run_failed");
});

test("subscription backoff honors a bounded Retry-After", () => {
  assert.equal(codexRetryDelaySeconds(new Error("retry-after: 75"), 1), 75);
  assert.equal(codexRetryDelaySeconds(new Error("retry after 999999"), 1), 86_400);
  assert.equal(codexRetryDelaySeconds(new Error("limited"), 1), 15);
  assert.equal(codexRetryDelaySeconds(new Error("limited"), 100), 3_600);
});

test("an in-flight auth failure keeps the same durable job queued for retry", async () => {
  const calls: Array<{ statement: string; values: unknown[] }> = [];
  let released = false;
  const client = {
    async query(statement: string, values: unknown[] = []) {
      calls.push({ statement, values });
      return { rowCount: 1, rows: [] };
    },
    release() { released = true; }
  };
  const database = { async connect() { return client; } } as unknown as Pool;
  const retryAt = await deferCodexJobForAuth(database, {
    id: "11111111-1111-4111-8111-111111111111",
    workload: "runtime_review",
    resourceType: "source_page",
    resourceId: "22222222-2222-4222-8222-222222222222",
    attemptCount: 1,
    input: {}
  }, new Error("login required"));

  assert.equal(released, true);
  assert.ok(retryAt.getTime() > Date.now());
  assert.match(calls[1]?.statement ?? "", /SET state = 'queued'/u);
  assert.match(calls[1]?.statement ?? "", /last_error_code = 'codex_auth_unavailable'/u);
  assert.equal(calls.some(({ statement }) => /SET state = 'failed'/u.test(statement)), false);
  assert.equal(calls.filter(({ statement }) => /INSERT INTO codex_runtime_events/u.test(statement)).length, 2);
  assert.equal(calls.some(({ values }) => values.includes("auth_failure")), true);
  assert.equal(calls.some(({ values }) => values.includes("next_retry")), true);
  assert.equal(calls.flatMap(({ values }) => values).some((value) => String(value).includes("login required")), false);
});
