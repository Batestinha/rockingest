import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import { runPromotion, atomicJson, readBoundedJson } from "../lib/release-journal.mjs";

for (const phase of ["verified", "promoting", "promoted", "deploying", "deployed"]) {
  test(`promotion resumes after interruption at ${phase}`, async () => {
    let head = "base", saved, interrupted = false, merges = 0, verifications = 0, deployments = 0;
    const job = { phase: "queued", request: { baseCommit: "base", candidateCommit: "candidate" } };
    const actions = {
      async save(value) {
        saved = structuredClone(value);
        if (value.phase === phase && !interrupted) {
          interrupted = true;
          throw Object.assign(new Error("process stopped"), { simulatedProcessExit: true });
        }
      },
      async head() { return head; },
      async checkBase() { assert.equal(head, "base"); },
      async checkCancellation() {},
      async verify() { verifications++; return { artifact: "verified" }; },
      async merge() { merges++; head = "candidate"; },
      async recordMerged() {},
      async deploy() { deployments++; },
      async rollback() { assert.fail("healthy release rolled back"); },
      async reject() { assert.fail("healthy release rejected"); },
    };
    await assert.rejects(runPromotion(job, actions), /process stopped/u);
    assert.equal((await runPromotion(saved, actions)).phase, "deployed");
    assert.equal(merges, 1); assert.equal(verifications, 1); assert.equal(deployments, 1);
  });
}
test("a crash after the Git CAS resumes without a second merge", async () => {
  let head = "base", saved, merges = 0;
  const actions = {
    async save(value) { saved = structuredClone(value); }, async head() { return head; },
    async checkBase() {}, async checkCancellation() {}, async verify() { return {}; },
    async merge() {
      merges++; head = "candidate";
      throw Object.assign(new Error("power lost"), { simulatedProcessExit: true });
    },
    async recordMerged() {}, async deploy() {}, async reject() { assert.fail(); }, async rollback() { assert.fail(); },
  };
  await assert.rejects(runPromotion({ phase: "queued", request: { baseCommit: "base", candidateCommit: "candidate" } }, actions));
  assert.equal(saved.phase, "promoting");
  assert.equal((await runPromotion(saved, actions)).phase, "deployed"); assert.equal(merges, 1);
});
test("failed health rolls back, while admission deferral preserves the job", async () => {
  let rolledBack = false, saved;
  const job = { phase: "deploying", request: { baseCommit: "base", candidateCommit: "candidate" } };
  const actions = { async head() { return "candidate"; }, async save(v) { saved = structuredClone(v); },
    async deploy() { throw Object.assign(new Error("busy"), { exitCode: 75 }); },
    async rollback() { rolledBack = true; }, async reject() { assert.fail(); } };
  await assert.rejects(runPromotion(job, actions), /busy/u);
  assert.equal(rolledBack, false); assert.equal(job.phase, "deploying");
  actions.deploy = async () => { throw new Error("unhealthy"); };
  assert.equal((await runPromotion(job, actions)).phase, "rolled_back");
  assert.equal(rolledBack, true); assert.equal(saved.error, "unhealthy");
});
test("journal records are durable, bounded and reject symlinks", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "release-journal-"));
  try {
    const file = path.join(root, "journal.json");
    await atomicJson(file, { phase: "verified" });
    assert.deepEqual(await readBoundedJson(file), { phase: "verified" });
    await assert.rejects(readBoundedJson(file, 3), /oversized/u);
    await symlink(file, path.join(root, "link")); await assert.rejects(readBoundedJson(path.join(root, "link")));
    await writeFile(file, "{"); await assert.rejects(readBoundedJson(file));
  } finally { await rm(root, { recursive: true, force: true }); }
});
