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

test("completion refuses an unowned native job before any database mutation", async () => {
  const database = { connect: async () => { throw new Error("unowned database access"); } } as unknown as Pool;
  await assert.rejects(succeedCodexJob(database, {id:"job",workload:"targeted_repair",resourceType:"ingestion_run",
    resourceId:"run",attemptCount:1,input:{task:"match_topo_labels"}}),/durable workflow claim/u);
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

test("auth recovery cannot mutate a native job without its workflow claim", async () => {
  const database = { connect: async () => { throw new Error("unowned database access"); } } as unknown as Pool;
  await assert.rejects(deferCodexJobForAuth(database,{id:"job",workload:"runtime_review",resourceType:"source_page",
    resourceId:"page",attemptCount:1,input:{}},new Error("login required")),/durable workflow claim/u);
});
