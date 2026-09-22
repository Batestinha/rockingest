import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, writeFile, rm, symlink } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { LOCAL_CUTOVER_PHASE, LOCAL_MIGRATION_CEILING, localReleaseTargets, validateLocalInventory, validateLocalImageReceipt, sha256 } from "../lib/local-release-contract.mjs";
import { validateInventoryShape } from "../release-build-contract.mjs";
import { verifyBuildInputs } from "../local-build-inputs.mjs";
import { applicationRuntimeForInventory } from "../lib/release-activation.mjs";

function fixture() {
  const digest = `sha256:${"a".repeat(64)}`;
  const registry = "127.0.0.1:5443/topomare";
  return {
    schemaVersion: "rockingest.oci-release-inventory.v4", createdAt: "2026-09-14T12:00:00.000Z",
    source: { commit: "b".repeat(40), tree: "c".repeat(40) }, composeSha256: "d".repeat(64),
    codexCliVersion: "0.153.4", cutoverPhase: "local_parser_releases", migrationCeiling: "030_local_parser_releases.sql",
    providerContracts: { browserBoundaryVersion: 3, catalogProposalVersion: 1, platformCommit: "e".repeat(40), rockdbCommit: "f".repeat(40) },
    registry, verificationSha256: "0".repeat(64), artifacts: localReleaseTargets(registry).map(t => ({
      role: t.role, runtimeKey: t.runtimeKey, reference: `${t.repository}@${digest}`, digest,
      archive: `${t.role}.oci.tar`, archiveBytes: 123, archiveSha256: "1".repeat(64),
      metadata: `${t.role}.metadata.json`, metadataBytes: 100, metadataSha256: "2".repeat(64), dockerfileSha256: "3".repeat(64),
      attestations: Object.fromEntries(["sbom", "provenance"].map(kind => [kind, {
        digest, reference: `${t.repository}@${digest}`, subjectDigest: digest,
        predicateType: kind === "sbom" ? "https://spdx.dev/Document" : "https://slsa.dev/provenance/v1",
      }])),
    })),
  };
}
test("local inventory binds seven roles, source, evidence and immutable local images", () => {
  const v = fixture();
  assert.equal(validateLocalInventory(v), v);
  assert.equal(validateInventoryShape(v), v);
  for (const mutate of [
    x => x.registry = "ghcr.io/batestinha", x => x.registry = "foreign.test:5443/topomare",
    x => x.artifacts.pop(), x => x.artifacts.reverse(), x => x.source.commit = "main",
    x => x.verificationSha256 = "", x => x.migrationCeiling = "029_immutable_source_artifacts.sql",
    x => x.schemaVersion = "rockingest.oci-release-inventory.v3", x => x.extra = true,
    x => x.artifacts[0].reference = "127.0.0.1:5443/topomare/rockingest-database:latest",
    x => x.artifacts[0].archive = "../database.oci.tar", x => x.artifacts[0].metadataBytes = 0,
    x => x.artifacts[0].attestations.provenance.subjectDigest = `sha256:${"9".repeat(64)}`,
    x => x.artifacts[0].attestations.sbom.reference = `ghcr.io/foreign@${x.artifacts[0].digest}`,
  ]) { const changed = structuredClone(v); mutate(changed); assert.throws(() => validateLocalInventory(changed)); }
});
test("new host-only registry references preserve all seven digests and reject adjacent addresses", () => {
  const next = JSON.parse(JSON.stringify(fixture()).replaceAll("127.0.0.1:5443", "169.254.74.1:5055"));
  assert.equal(validateLocalInventory(next), next);
  for (const host of ["169.254.74.2", "192.168.8.163", "0.0.0.0", "169.254.74.1.foreign.test"]) {
    assert.throws(() => localReleaseTargets(`${host}:5055/topomare`));
  }
});
test("all seven locally built roles require exact build receipts and signer", () => {
  const inventory = fixture();
  for (const target of localReleaseTargets(inventory.registry)) {
    const artifact = inventory.artifacts.find(a => a.role === target.role);
    const receipt = { schemaVersion: "rockingest.local-image.v1", verifiedAt: inventory.createdAt,
      source: inventory.source, role: target.role, immutableReference: artifact.reference, digest: artifact.digest,
      imageId: artifact.digest, dockerfile: target.dockerfile, dockerfileSha256: artifact.dockerfileSha256,
      buildReceiptSha256: artifact.metadataSha256, signerPrincipal: "production-host-release" };
    assert.equal(validateLocalImageReceipt(receipt, inventory, target.role, receipt.signerPrincipal), receipt);
    for (const change of [{ signerPrincipal: "foreign" }, { buildReceiptSha256: "4".repeat(64) },
      { source: { ...receipt.source, tree: "5".repeat(40) } }, { dockerfile: "untrusted/Dockerfile" },
      { digest: `sha256:${"6".repeat(64)}` }, { imageId: "latest" }, { originalImageSignatureVerified: true }]) {
      assert.throws(() => validateLocalImageReceipt({ ...receipt, ...change }, inventory, target.role, receipt.signerPrincipal));
    }
  }
});
test("evidence review binds Catalog V2 to the current migration and preserves historical V4 V1 inventories", () => {
  const historical = fixture();
  assert.equal(validateInventoryShape(historical), historical);
  const next = structuredClone(historical);
  next.cutoverPhase = LOCAL_CUTOVER_PHASE; next.migrationCeiling = LOCAL_MIGRATION_CEILING;
  next.providerContracts.catalogProposalVersion = 2;
  assert.equal(next.cutoverPhase, "evidence_review");
  assert.equal(next.migrationCeiling, "044_ocr_processing_generations.sql");
  assert.equal(validateInventoryShape(next), next);
  for (const mutate of [
    value => { value.providerContracts.catalogProposalVersion = 1; },
    value => { value.migrationCeiling = "030_local_parser_releases.sql"; },
    value => { value.cutoverPhase = "local_parser_releases"; },
    value => { value.schemaVersion = "rockingest.oci-release-inventory.v3"; },
    value => { value.providerContracts.browserBoundaryVersion = 4; },
  ]) { const changed = structuredClone(next); mutate(changed); assert.throws(() => validateInventoryShape(changed)); }
  const rewritten = structuredClone(historical); rewritten.providerContracts.catalogProposalVersion = 2;
  assert.throws(() => validateInventoryShape(rewritten), /providers_invalid/u);
});
test("coordinated runtime binds the exact verified application phase and migration ceiling", () => {
  const old = fixture();
  assert.deepEqual(applicationRuntimeForInventory(old), { cutoverPhase: "local_parser_releases", migrationCeiling: "030_local_parser_releases.sql" });
  const next = { ...old, cutoverPhase: "evidence_review", migrationCeiling: "039_codex_account_login.sql", providerContracts: { ...old.providerContracts, catalogProposalVersion: 2 } };
  assert.deepEqual(applicationRuntimeForInventory(next), { cutoverPhase: "evidence_review", migrationCeiling: "039_codex_account_login.sql" });
  for (const change of [value => value.migrationCeiling = "030_local_parser_releases.sql", value => value.cutoverPhase = "unknown", value => value.providerContracts.catalogProposalVersion = 1,
    value => value.artifacts[0].reference = "169.254.74.1:5055/topomare/rockingest-database:latest"]) {
    const invalid = structuredClone(next); change(invalid); assert.throws(() => applicationRuntimeForInventory(invalid));
  }
});
test("migration 039 authority can validate the running migration 038 inventory during handoff", () => {
  const running = fixture();
  running.cutoverPhase = "evidence_review";
  running.migrationCeiling = "038_priority_ingestion_checkpoints.sql";
  running.providerContracts.catalogProposalVersion = 2;
  assert.deepEqual(applicationRuntimeForInventory(running), {
    cutoverPhase: "evidence_review",
    migrationCeiling: "038_priority_ingestion_checkpoints.sql",
  });
  for (const ceiling of ["037_codex_parser_review.sql", "040_future.sql"]) {
    const invalid = structuredClone(running);
    invalid.migrationCeiling = ceiling;
    assert.throws(() => applicationRuntimeForInventory(invalid), /runtime_invalid/u);
  }
});
test("retained build inputs reject missing, changed and indirect archives", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "rockingest-inputs-"));
  const manifest = { schemaVersion: "rockingest.build-inputs.v1", files: [{ name: "test.tar.gz", sha256: sha256("locked") }] };
  try {
    await assert.rejects(verifyBuildInputs(dir, manifest));
    await writeFile(path.join(dir, "test.tar.gz"), "locked");
    assert.equal(await verifyBuildInputs(dir, manifest), true);
    await writeFile(path.join(dir, "test.tar.gz"), "changed");
    await assert.rejects(verifyBuildInputs(dir, manifest), /changed build input/u);
    await rm(path.join(dir, "test.tar.gz"));
    await writeFile(path.join(dir, "target"), "locked");
    await symlink("target", path.join(dir, "test.tar.gz"));
    await assert.rejects(verifyBuildInputs(dir, manifest));
  } finally { await rm(dir, { recursive: true, force: true }); }
});
