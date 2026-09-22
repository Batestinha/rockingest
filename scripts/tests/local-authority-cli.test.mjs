import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { coordinatedReleaseSigning, parseAuthorityArguments, rebasedReleaseFile,
  releaseManagerActivationArgs, validatedRollbackAdmissionWaiver } from "../../ops/local-release/authority.mjs";

const runId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const pageId = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const commit = "c".repeat(40);
const authority = fileURLToPath(new URL("../../ops/local-release/authority.mjs", import.meta.url));

test("local release consumption requires the host maintenance lease and bounded heavy slice", async () => {
  const launcher = await readFile(new URL("../../ops/local-release/launcher", import.meta.url), "utf8");
  const service = await readFile(new URL(
    "../../ops/local-release/topomare-rockingest-local-release.service", import.meta.url), "utf8");
  assert.match(launcher, /\/run\/topomare\/maintenance-jobs\/rockingest-local-release\.lease/u);
  assert.match(launcher, /topomare\.maintenance-job-lease\.v1/u);
  assert.match(service, /ConditionPathExists=\/run\/topomare\/maintenance-jobs\/rockingest-local-release\.lease/u);
  assert.match(service, /^Slice=topomare-work-heavy\.slice$/mu);
  assert.match(service, /^MemorySwapMax=0$/mu);
});

test("authority accepts only the exact retained-page operation and canonical positional UUIDs", () => {
  assert.deepEqual(parseAuthorityArguments(["promote-retained-assets", runId, pageId]), {
    action: "promote-retained-assets", runId, pageId,
  });
  for (const args of [[], ["promote-retained-assets"], ["promote-retained-assets", runId],
    ["promote-retained-assets", runId, pageId, "--image", "attacker:latest"],
    ["promote-retained-assets", runId, pageId, ""], ["promote-retained-assets", runId, pageId, "--timeout=999"],
    ["promote-retained-assets", runId.toUpperCase(), pageId], ["promote-retained-assets", runId, pageId.toUpperCase()],
    ["promote-retained-assets", runId.replaceAll("-", ""), pageId], ["promote-retained-assets", ` ${runId}`, pageId],
    ["promote-retained-assets", runId, `${pageId}\n`], ["promote-retained-assets", "$(id)", pageId],
    ["promote-retained-assets", "--help", pageId], ["promote-retained-assets", runId, null],
    ["promote-retained-assets", "--ingestion-run-id", runId, "--source-page-id", pageId],
    ["promote-retained-assets-other", runId, pageId]]) {
    assert.throws(() => parseAuthorityArguments(args), /usage: launcher/u, JSON.stringify(args));
  }
  for (const value of [null, undefined, {}, "promote-retained-assets"]) {
    assert.throws(() => parseAuthorityArguments(value), /usage: launcher/u);
  }
});

test("existing authority actions keep their exact commit and argument boundaries", () => {
  for (const action of ["consume", "stage-recovery"]) {
    assert.deepEqual(parseAuthorityArguments([action]), { action });
    for (const extra of ["", commit, runId]) assert.throws(() => parseAuthorityArguments([action, extra]), /usage: launcher/u);
  }
  for (const action of ["build", "release"]) {
    assert.deepEqual(parseAuthorityArguments([action, commit]), { action, commit });
    for (const args of [[action], [action, "main"], [action, commit.toUpperCase()], [action, commit, ""], [action, runId]]) {
      assert.throws(() => parseAuthorityArguments(args), /usage: launcher/u);
    }
  }
});

test("coordinated activation declares the exact Rockingest service scope", () => {
  assert.deepEqual(releaseManagerActivationArgs("/signed/release.json"), [
    "activate", "--profile", "/etc/topomare/host-profile.json",
    "--release", "/signed/release.json", "--services", "rockingest",
  ]);
});

test("rebased activation preserves coordinated signing policy in an isolated directory", () => {
  const signing = { method: "ssh-verify-blob", principal: "production-host-release",
    namespace: "topomare-local-release-v1", allowedSignersSha256: "a".repeat(64),
    bundleFile: "signatures/release.sig" };
  const signer = { principal: signing.principal, namespace: signing.namespace,
    allowedSignersSha256: signing.allowedSignersSha256 };
  assert.deepEqual(coordinatedReleaseSigning({ signing }, signer), signing);
  assert.notEqual(coordinatedReleaseSigning({ signing }, signer), signing);
  assert.equal(rebasedReleaseFile("/signed/attempt", "b".repeat(16)),
    `/signed/attempt/release-set-rebased-${"b".repeat(16)}/release.json`);
  for (const changed of [
    { ...signer, principal: "foreign" },
    { ...signer, namespace: "foreign" },
    { ...signer, allowedSignersSha256: "c".repeat(64) },
  ]) assert.throws(() => coordinatedReleaseSigning({ signing }, changed), /configured local signer/u);
  for (const values of [["relative", "b".repeat(16)], ["/signed/attempt", "short"],
    ["/signed/attempt", "B".repeat(16)]]) {
    assert.throws(() => rebasedReleaseFile(...values), /invalid coordinated release rebase path/u);
  }
});

test("actual CLI rejects malformed input before configuration or host admission", () => {
  for (const args of [[], ["unknown"], ["promote-retained-assets"], ["promote-retained-assets", runId],
    ["promote-retained-assets", runId, pageId, "--image=attacker:latest"],
    ["promote-retained-assets", runId.toUpperCase(), pageId], ["promote-retained-assets", runId, `${pageId}\n`],
    ["consume", ""], ["release", "main"]]) {
    const result = spawnSync(process.execPath, [authority, ...args], { encoding: "utf8", timeout: 5000, maxBuffer: 16 * 1024 });
    assert.equal(result.error, undefined, JSON.stringify(args));
    assert.equal(result.status, 1, JSON.stringify(args));
    assert.equal(result.stdout, "");
    assert.match(result.stderr, /^usage: launcher /u);
    assert.doesNotMatch(result.stderr, /requires Linux root|local-release\.json|systemctl|Docker|docker/u);
  }
});

test("authority stages the signed envelope from a regular file", async () => {
  const source = await readFile(authority, "utf8");
  assert.ok(source.includes('restricted-deploy < "$1"'));
  assert.match(source, /"rockingest-stage-local", built\.envelope/u);
  assert.ok(!source.includes('{ input: await readFile(built.envelope)'));
});

test("rollback admission waiver is exact and candidate-bound", () => {
  const waiver = { schemaVersion: "rockingest.rollback-admission-waiver.v1", targetCommit: commit,
    approvalId: "user-waive-rollback-admission", approvalSha256: "a".repeat(64),
    requestedAt: "2026-09-22T13:45:00.000Z" };
  assert.deepEqual(validatedRollbackAdmissionWaiver({ rollbackAdmissionWaiver: waiver }, commit), waiver);
  assert.equal(validatedRollbackAdmissionWaiver({}, commit), null);
  assert.throws(() => validatedRollbackAdmissionWaiver({ rollbackAdmissionWaiver: waiver }, "d".repeat(40)),
    /invalid rollback admission waiver/u);
  assert.throws(() => validatedRollbackAdmissionWaiver({ rollbackAdmissionWaiver: { ...waiver, extra: true } }, commit),
    /invalid rollback admission waiver/u);
});

test("rollback waiver also excludes recovery receipt archival", async () => {
  const source = await readFile(authority, "utf8");
  assert.match(source,
    /if \(!rollbackWaiver\) \{\s+execute\("python3", \[path\.join\(installedRoot, "ops\/local-release\/artifact-recovery\.py"\), "receipts"/u);
  assert.match(source,
    /\{ \.\.\.state, status: "succeeded", previousReleaseFile: priorFile, releaseFile, receiptSha256 \}/u);
});
