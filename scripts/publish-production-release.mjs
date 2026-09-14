#!/usr/bin/env node

import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { mkdir, open, readFile, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { reconcileImmutableTag } from "./lib/immutable-tag-publication.mjs";
import { releaseTargets, validateInventoryShape } from "./release-build-contract.mjs";
import { localReleaseTargets, validateLocalInventory, requireValue, validateLocalImageReceipt } from "./lib/local-release-contract.mjs";
import { readBoundedJson, atomicJson } from "./lib/release-journal.mjs";
import { worktreeSourceIdentity } from "./lib/worktree-source-identity.mjs";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function fail(message) {
  throw new Error(`production release publication failed: ${message}`);
}

function run(command, arguments_, { allowFailure = false } = {}) {
  const result = spawnSync(command, arguments_, {
    cwd: root, encoding: "utf8", maxBuffer: 16 * 1024 * 1024,
  });
  if (!allowFailure && (result.error || result.status !== 0)) {
    fail(`${command} failed${result.stderr ? `: ${result.stderr.trim()}` : ""}`);
  }
  return result;
}

function parseArguments() {
  const arguments_ = process.argv.slice(2);
  if (arguments_.length !== 4 || arguments_[0] !== "--inventory" ||
      arguments_[2] !== "--receipts" || !isAbsolute(arguments_[1]) ||
      !isAbsolute(arguments_[3]) || arguments_[3] === "/") {
    fail("usage: publish-production-release.mjs --inventory /absolute/inventory.json --receipts /absolute/new-directory");
  }
  return { inventoryPath: resolve(arguments_[1]), receiptPath: resolve(arguments_[3]) };
}

async function stableFile(path, expectedBytes, expectedSha256) {
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const before = await handle.stat();
    if (!before.isFile() || before.size !== expectedBytes || before.size < 1) {
      fail(`artifact size differs: ${path}`);
    }
    const hash = createHash("sha256");
    for await (const chunk of handle.createReadStream({ autoClose: false })) hash.update(chunk);
    const after = await handle.stat();
    if (before.dev !== after.dev || before.ino !== after.ino || before.size !== after.size ||
        before.mtimeMs !== after.mtimeMs || hash.digest("hex") !== expectedSha256) {
      fail(`artifact changed or differs: ${path}`);
    }
  } finally {
    await handle.close().catch(() => undefined);
  }
}

async function main() {
  const { inventoryPath, receiptPath } = parseArguments();
  const inventory = validateInventoryShape(JSON.parse(await readFile(inventoryPath, "utf8")));
  validateLocalInventory(inventory);
  const targets = localReleaseTargets(inventory.registry);
  const certificateDirectory = `/etc/docker/certs.d/${inventory.registry.split("/")[0]}`;
  const principal = process.env.ROCKINGEST_LOCAL_SIGNER;
  requireValue(/^[a-z0-9][a-z0-9._-]{2,79}$/u.test(principal ?? ""), "local signer principal is required");
  const source = await worktreeSourceIdentity(root);
  if (source.commit !== inventory.source.commit || source.tree !== inventory.source.tree) {
    fail("inventory is not bound to the current source snapshot");
  }
  run("skopeo", ["--version"]);
  await mkdir(receiptPath, { mode: 0o700, recursive: true });
  const receiptNames = [];
  for (let index = 0; index < targets.length; index += 1) {
    const target = targets[index];
    const artifact = inventory.artifacts[index];
    const immutableTag = `${target.repository}:rockingest-${inventory.source.tree}`;
    const inventoryRoot = dirname(inventoryPath);
    await stableFile(resolve(inventoryRoot, artifact.archive), artifact.archiveBytes,
      artifact.archiveSha256);
    await stableFile(resolve(inventoryRoot, artifact.metadata), artifact.metadataBytes,
      artifact.metadataSha256);
    const publishedDigest = reconcileImmutableTag({
      immutableTag,
      expectedDigest: artifact.digest,
      role: target.role,
      inspectTag: () => run("skopeo", ["inspect", "--cert-dir", certificateDirectory, "--format", "{{.Digest}}",
        `docker://${immutableTag}`], { allowFailure: true }),
      publishTag: () => run("skopeo", ["copy", "--dest-cert-dir", certificateDirectory, "--all", "--preserve-digests",
        `oci-archive:${resolve(inventoryRoot, artifact.archive)}`, `docker://${immutableTag}`]),
    });
    for (const [kind, attestation] of Object.entries(artifact.attestations)) {
      const inspected = run("skopeo", ["inspect", "--cert-dir", certificateDirectory, "--raw", `docker://${attestation.reference}`]);
      if (!inspected.stdout?.trim()) {
        fail(`${target.role} ${kind} attestation is absent or changed after publication`);
      }
    }
    const receiptName = `${target.role}.publication.json`;
    run("docker", ["pull", artifact.reference]);
    const inspected = JSON.parse(run("docker", ["image", "inspect", artifact.reference]).stdout);
    requireValue(inspected.length === 1 && inspected[0].Os === "linux" && inspected[0].Architecture === "amd64" &&
      inspected[0].RepoDigests.includes(artifact.reference) &&
      inspected[0].Config.Labels["org.opencontainers.image.revision"] === source.commit &&
      inspected[0].Config.Labels["de.topomare.source.tree"] === source.tree, "published image identity mismatched");
    const previous = await readBoundedJson(join(receiptPath, receiptName)).catch(error => {
      if (error.code === "ENOENT") return null; throw error;
    });
    if (previous) {
      validateLocalImageReceipt(previous, inventory, target.role, principal);
      requireValue(previous.imageId === inspected[0].Id, "retained image receipt changed");
    } else await atomicJson(join(receiptPath, receiptName), {
      schemaVersion: "rockingest.local-image.v1", verifiedAt: new Date().toISOString(), source,
      role: target.role, immutableReference: artifact.reference, digest: publishedDigest,
      imageId: inspected[0].Id, dockerfile: target.dockerfile, dockerfileSha256: artifact.dockerfileSha256,
      buildReceiptSha256: artifact.metadataSha256, signerPrincipal: principal,
    });
    receiptNames.push(receiptName);
  }
  await writeFile(join(receiptPath, "runtime-images.env"),
    `${inventory.artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`,
    { mode: 0o600 });
  await writeFile(join(receiptPath, "publication-index.json"), `${JSON.stringify({
    schemaVersion: "rockingest.oci-publication-index.v1",
    source: inventory.source,
    receipts: receiptNames,
  }, null, 2)}\n`, { mode: 0o600 });
  process.stdout.write(`${receiptPath}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "release publication failed"}\n`);
  process.exitCode = 1;
});
