#!/usr/bin/env node

import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { mkdir, open, readFile, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { releaseTargets, validateInventoryShape } from "./release-build-contract.mjs";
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
  const source = await worktreeSourceIdentity(root);
  if (source.commit !== inventory.source.commit || source.tree !== inventory.source.tree) {
    fail("inventory is not bound to the current source snapshot");
  }
  run("skopeo", ["--version"]);
  await mkdir(receiptPath, { mode: 0o700 });
  const receiptNames = [];
  for (let index = 0; index < releaseTargets.length; index += 1) {
    const target = releaseTargets[index];
    const artifact = inventory.artifacts[index];
    const immutableTag = `${target.repository}:rockingest-${inventory.source.tree}`;
    const preflight = run("skopeo", ["inspect", `docker://${immutableTag}`], { allowFailure: true });
    if (preflight.status === 0) fail(`${immutableTag} already exists; refusing overwrite`);
    if (!/manifest unknown|not found|name unknown/iu.test(preflight.stderr ?? "")) {
      fail(`could not prove ${immutableTag} is absent`);
    }
    const inventoryRoot = dirname(inventoryPath);
    await stableFile(resolve(inventoryRoot, artifact.archive), artifact.archiveBytes,
      artifact.archiveSha256);
    await stableFile(resolve(inventoryRoot, artifact.metadata), artifact.metadataBytes,
      artifact.metadataSha256);
    run("skopeo", ["copy", "--all", "--preserve-digests",
      `oci-archive:${resolve(inventoryRoot, artifact.archive)}`, `docker://${immutableTag}`]);
    const publishedDigest = run("skopeo", ["inspect", "--format", "{{.Digest}}",
      `docker://${immutableTag}`]).stdout.trim();
    if (publishedDigest !== artifact.digest) fail(`${target.role} registry digest changed`);
    for (const [kind, attestation] of Object.entries(artifact.attestations)) {
      const inspected = run("skopeo", ["inspect", "--raw", `docker://${attestation.reference}`]);
      if (!inspected.stdout?.trim()) {
        fail(`${target.role} ${kind} attestation is absent or changed after publication`);
      }
    }
    const receiptName = `${target.role}.publication.json`;
    await writeFile(join(receiptPath, receiptName), `${JSON.stringify({
      schemaVersion: "rockingest.oci-publication-receipt.v1",
      publishedAt: new Date().toISOString(),
      source: inventory.source,
      role: target.role,
      immutableTag,
      immutableReference: artifact.reference,
      digest: publishedDigest,
      attestations: artifact.attestations,
      attestationsVerified: true,
    }, null, 2)}\n`, { mode: 0o600, flag: "wx" });
    receiptNames.push(receiptName);
  }
  await writeFile(join(receiptPath, "runtime-images.env"),
    `${inventory.artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`,
    { mode: 0o600, flag: "wx" });
  await writeFile(join(receiptPath, "publication-index.json"), `${JSON.stringify({
    schemaVersion: "rockingest.oci-publication-index.v1",
    source: inventory.source,
    receipts: receiptNames,
  }, null, 2)}\n`, { mode: 0o600, flag: "wx" });
  process.stdout.write(`${receiptPath}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "release publication failed"}\n`);
  process.exitCode = 1;
});
