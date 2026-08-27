import assert from "node:assert/strict";
import test from "node:test";
import { releaseTargets, validateInventoryShape } from "../release-build-contract.mjs";

test("release build covers every core Rockingest production image", () => {
  assert.deepEqual(releaseTargets.map((target) => target.role),
    ["database", "api", "web", "gateway", "ingestion", "web-capture"]);
  assert.equal(new Set(releaseTargets.map((target) => target.runtimeKey)).size,
    releaseTargets.length);
  assert.equal(releaseTargets.some((target) => target.role === "auto-patch"), false);
});

test("release inventory is exact and digest-bound", () => {
  const artifacts = releaseTargets.map((target, index) => ({
    role: target.role,
    runtimeKey: target.runtimeKey,
    reference: `${target.repository}@sha256:${String(index + 1).repeat(64).slice(0, 64)}`,
    digest: `sha256:${String(index + 1).repeat(64).slice(0, 64)}`,
    archive: `${target.role}.oci.tar`,
    archiveBytes: 1,
    archiveSha256: "a".repeat(64),
    metadata: `${target.role}.metadata.json`,
    metadataBytes: 2,
    metadataSha256: "b".repeat(64),
  }));
  const inventory = {
    schemaVersion: "rockingest.oci-release-inventory.v1",
    source: { commit: "c".repeat(40), tree: "d".repeat(40) },
    artifacts,
  };
  assert.doesNotThrow(() => validateInventoryShape(inventory));
  assert.throws(() => validateInventoryShape({ ...inventory, artifacts: artifacts.slice(0, -1) }),
    /inventory_artifacts_invalid/u);
  const changed = structuredClone(inventory);
  changed.artifacts[4].reference = `${releaseTargets[4].repository}@sha256:${"f".repeat(64)}`;
  assert.throws(() => validateInventoryShape(changed), /inventory_artifact_invalid:ingestion/u);
});
