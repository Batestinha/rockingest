import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const manifest = JSON.parse(await readFile(
  new URL("../../ops/production/operator-recovery-release.2026-09-07.json", import.meta.url),
  "utf8"
));
const assembler = await readFile(
  new URL("../assemble-operator-recovery-release.mjs", import.meta.url),
  "utf8"
);

test("operator recovery is additive and waives only the outer bundle signature", () => {
  assert.equal(manifest.schemaVersion, "rockingest.operator-recovery-release.v1");
  assert.equal(manifest.outerBundleSignature, "waived-by-repository-owner");
  assert.equal(manifest.cutoverPhase, "subscription_additive");
  assert.equal(manifest.migrationCeiling, "027_workspace_and_codex_subscription.sql");
  assert.deepEqual([
    manifest.imageSource.buildGate,
    manifest.imageSource.vulnerabilityGate,
    manifest.imageSource.publicationGate,
    manifest.imageSource.imageSigningGate
  ], ["success", "success", "success", "success"]);
  assert.match(assembler, /outerBundleSignature: \{\s+status: "waived"/u);
  assert.match(assembler, /signaturesVerified: true/u);
  assert.doesNotMatch(assembler, /api_control_retirement/u);
});

test("operator recovery accepts exactly seven signed digest references", () => {
  assert.equal(manifest.artifacts.length, 7);
  assert.deepEqual(manifest.artifacts.map((artifact) => artifact.role), [
    "database", "api", "web", "gateway", "ingestion", "web-capture", "automation"
  ]);
  assert.equal(new Set(manifest.artifacts.map((artifact) => artifact.digest)).size, 7);
  for (const artifact of manifest.artifacts) {
    assert.match(artifact.digest, /^sha256:[a-f0-9]{64}$/u);
    assert.equal(artifact.reference.endsWith(`@${artifact.digest}`), true);
  }
  assert.match(assembler, /\/usr\/local\/bin\/cosign/u);
  assert.match(assembler, /--certificate-identity/u);
  assert.match(assembler, /--certificate-oidc-issuer/u);
  assert.match(assembler, /immutable source-tree tag differs/u);
});

test("operator recovery refuses runtime-code drift and unsynchronized source", () => {
  for (const path of manifest.allowedTargetChanges) {
    assert.doesNotMatch(path, /^(?:apps|db|packages|workers)\//u);
    assert.doesNotMatch(path, /^ops\/(?:caddy|database|images)\//u);
  }
  assert.ok(manifest.allowedTargetChanges.includes("ops/production/compose.yaml"));
  assert.ok(manifest.allowedTargetChanges.includes("ops/production/restricted-egress-firewall"));
  assert.match(assembler, /repository worktree must be clean/u);
  assert.match(assembler, /synchronized with origin\/main/u);
  assert.match(assembler, /configuration allowlist/u);
  assert.match(assembler, /merge-base/u);
});
