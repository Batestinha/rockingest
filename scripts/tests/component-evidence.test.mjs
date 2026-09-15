import assert from "node:assert/strict";
import test from "node:test";
import { mkdtemp, writeFile, rm, symlink } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { componentCropRequirements, IMMUTABLE_SOURCE_STORAGE, stagingContainerArgs, validateControllerBinding } from "../../ops/local-release/component-evidence.mjs";

const registry = "127.0.0.1:5443/topomare";
const image = registry + "/rockingest-automation@sha256:" + "a".repeat(64);
const config = { registry, componentEvidence: { storageRoot: IMMUTABLE_SOURCE_STORAGE,
  controllerInventory: "/srv/topomare-data/release-authority/controllers/release/inventory.json",
  controllerInventorySha256: "b".repeat(64),
  controllerInventorySignature: "/srv/topomare-data/release-authority/controllers/release/inventory.sig",
  controllerImage: image } };
const inventory = { schemaVersion: "rockingest.oci-release-inventory.v4",
  source: { commit: "c".repeat(40), tree: "d".repeat(40) }, artifacts: [{ role: "automation", digest: "sha256:" + "a".repeat(64), reference: image }] };

test("staging image binds the authority-selected signed automation role", () => {
  assert.equal(validateControllerBinding(config, inventory), image);
  for (const mutate of [
    value => value.componentEvidence.storageRoot = "/tmp/candidate-storage",
    value => value.componentEvidence.controllerInventory = "/tmp/candidate/inventory.json",
    value => value.componentEvidence.controllerImage = image.replace("a".repeat(64), "e".repeat(64)),
    value => value.componentEvidence.controllerInventorySha256 = "missing",
  ]) {
    const changed = structuredClone(config); mutate(changed);
    assert.throws(() => validateControllerBinding(changed, inventory));
  }
  for (const changed of [
    { ...inventory, schemaVersion: "untrusted" },
    { ...inventory, artifacts: [...inventory.artifacts, ...inventory.artifacts] },
    { ...inventory, artifacts: [{ ...inventory.artifacts[0], role: "ingestion" }] },
    { ...inventory, source: { commit: "main", tree: "d".repeat(40) } },
  ]) assert.throws(() => validateControllerBinding(config, changed));
});

test("trusted staging has bounded resources, no network, and no candidate checkout or socket", () => {
  const args = stagingContainerArgs({ binding: config.componentEvidence, controllerImage: image, installedRoot: "/installed",
    destination: "/authority/staged", triggers: "/authority/triggers", protectedRoot: "/authority/protected", memoryMiB: 1400, owner: "fixture" });
  assert.ok(args.includes("--read-only"));
  assert.deepEqual(args.slice(args.indexOf("--network"), args.indexOf("--network") + 2), ["--network", "none"]);
  assert.deepEqual(args.slice(args.indexOf("--memory"), args.indexOf("--memory") + 2), ["--memory", "1400m"]);
  assert.ok(args.includes("type=bind,source=" + IMMUTABLE_SOURCE_STORAGE + ",target=/var/lib/rockingest/evidence,readonly"));
  assert.ok(args.includes("type=bind,source=/installed/workers/ingestion/src,target=/controller-worker,readonly"));
  assert.ok(args.includes("type=bind,source=/authority/triggers,target=/fixtures/triggers,readonly"));
  assert.doesNotMatch(args.join(" "), /docker.sock|target=\/source,|target=\/workspace,/u);
  assert.deepEqual(args.slice(-4), ["--entrypoint", "/bin/sleep", image, "infinity"]);
  assert.throws(() => stagingContainerArgs({ memoryMiB: 20000 }));
});

test("fixture discovery includes protected held-out crops, deduplicates only bytes, and rejects links and oversized geometry", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "component-crops-"));
  const fixture = { schemaVersion: "extraction-component-fixture.v1", partition: "held_out",
    sourceCrop: { sha256: "f".repeat(64), sourcePixelBox: [0, 0, 10, 20], storagePath: "/var/lib/rockingest/evidence/image.png" } };
  try {
    await writeFile(path.join(root, "a.json"), JSON.stringify(fixture));
    await writeFile(path.join(root, "b.json"), JSON.stringify({ ...fixture, partition: "trigger" }));
    const result = await componentCropRequirements([root]);
    assert.equal(result.fixtures.length, 2);
    assert.deepEqual(result.crops, [{ sha256: "f".repeat(64), name: "f".repeat(64) + ".png" }]);
    await symlink(path.join(root, "a.json"), path.join(root, "link.json"));
    await assert.rejects(componentCropRequirements([root]), /links/u);
    await rm(path.join(root, "link.json"));
    await writeFile(path.join(root, "a.json"), JSON.stringify({ ...fixture, sourceCrop: { ...fixture.sourceCrop, sourcePixelBox: [0, 0, 5000, 5000] } }));
    await assert.rejects(componentCropRequirements([root]), /pixel bounds/u);
  } finally { await rm(root, { recursive: true, force: true }); }
});
