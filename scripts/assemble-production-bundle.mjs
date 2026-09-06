#!/usr/bin/env node

import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { copyFile, mkdir, open, readFile, writeFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  releaseTargets,
  validateInventoryShape,
  validatePublicationIndex,
  validatePublicationReceipt
} from "./release-build-contract.mjs";
import { worktreeSourceIdentity } from "./lib/worktree-source-identity.mjs";

const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function fail(message) {
  throw new Error(`deployment bundle assembly failed: ${message}`);
}

function parseArguments() {
  const values = process.argv.slice(2);
  if (values.length !== 6 || values[0] !== "--inventory" || values[2] !== "--receipts"
      || values[4] !== "--output" || !values.slice(1).every((value, index) => (
        index % 2 === 1 || isAbsolute(value)
      ))) {
    fail("usage: --inventory /absolute/inventory.json --receipts /absolute/receipts --output /absolute/new-directory");
  }
  const output = resolve(values[5]);
  if (output === "/") fail("output directory is unsafe");
  return { inventory: resolve(values[1]), receipts: resolve(values[3]), output };
}

async function sha256(path) {
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const hash = createHash("sha256");
    for await (const chunk of handle.createReadStream()) hash.update(chunk);
    return hash.digest("hex");
  } finally {
    await handle.close().catch(() => undefined);
  }
}

async function copyTracked(source, target, mode = 0o600) {
  await copyFile(source, target, constants.COPYFILE_EXCL);
  const handle = await open(target, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const metadata = await handle.stat();
    if (!metadata.isFile() || metadata.size < 1) fail(`bundle input is empty: ${source}`);
  } finally {
    await handle.close();
  }
  await (await import("node:fs/promises")).chmod(target, mode);
}

async function main() {
  const input = parseArguments();
  const inventory = validateInventoryShape(JSON.parse(await readFile(input.inventory, "utf8")));
  const source = await worktreeSourceIdentity(repositoryRoot);
  if (source.commit !== inventory.source.commit || source.tree !== inventory.source.tree) {
    fail("inventory is not bound to the source tree used for bundle assembly");
  }
  const publicationIndexPath = join(input.receipts, "publication-index.json");
  const publicationIndex = validatePublicationIndex(
    JSON.parse(await readFile(publicationIndexPath, "utf8")),
    inventory
  );

  const receipts = [];
  for (const target of releaseTargets) {
    const name = `${target.role}.publication.json`;
    if (!publicationIndex.receipts.includes(name)) fail(`publication receipt is missing: ${target.role}`);
    const path = join(input.receipts, name);
    const receipt = JSON.parse(await readFile(path, "utf8"));
    const artifact = inventory.artifacts.find((candidate) => candidate.role === target.role);
    if (!artifact) fail(`inventory artifact is missing: ${target.role}`);
    validatePublicationReceipt(receipt, target, artifact, inventory.source);
    receipts.push({ name, path });
  }

  await mkdir(input.output, { mode: 0o700 });
  await mkdir(join(input.output, "publication"), { mode: 0o700 });
  await mkdir(join(input.output, "ops", "production"), { recursive: true, mode: 0o700 });
  await mkdir(join(input.output, "workers", "ingestion", "src", "climbing_ingest_worker"), {
    recursive: true,
    mode: 0o700
  });
  await copyTracked(input.inventory, join(input.output, "inventory.json"));
  await writeFile(join(input.output, "runtime-images.env"),
    `${inventory.artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`,
    { mode: 0o600, flag: "wx" });
  await copyTracked(publicationIndexPath, join(input.output, "publication-index.json"));
  for (const receipt of receipts) {
    await copyTracked(receipt.path, join(input.output, "publication", receipt.name));
  }
  for (const name of ["compose.yaml", "model-price-catalog.v1.json"]) {
    await copyTracked(
      join(repositoryRoot, "ops", "production", name),
      join(input.output, "ops", "production", name),
      0o644
    );
  }
  for (const name of [
    "provision-compute-egress.sh",
    "strongsidecar-compute-launcher",
    "strongsidecar-compute-ssh"
  ]) {
    await copyTracked(
      join(repositoryRoot, "ops", "production", name),
      join(input.output, "ops", "production", name),
      0o555
    );
  }
  await copyTracked(
    join(repositoryRoot, "workers", "ingestion", "src", "climbing_ingest_worker", "parser_version.py"),
    join(input.output, "workers", "ingestion", "src", "climbing_ingest_worker", "parser_version.py"),
    0o644
  );

  const manifestPaths = [
    "inventory.json",
    "runtime-images.env",
    "publication-index.json",
    ...receipts.map((receipt) => `publication/${receipt.name}`),
    "ops/production/compose.yaml",
    "ops/production/model-price-catalog.v1.json",
    "ops/production/provision-compute-egress.sh",
    "ops/production/strongsidecar-compute-launcher",
    "ops/production/strongsidecar-compute-ssh",
    "workers/ingestion/src/climbing_ingest_worker/parser_version.py"
  ];
  const hashes = [];
  for (const relativePath of manifestPaths) {
    hashes.push(`${await sha256(join(input.output, relativePath))}  ${relativePath}`);
  }
  await writeFile(join(input.output, "SHA256SUMS"), `${hashes.join("\n")}\n`, {
    mode: 0o600,
    flag: "wx"
  });
  await writeFile(join(input.output, "deployment-manifest.json"), `${JSON.stringify({
    schemaVersion: "rockingest.deployment-bundle.v1",
    source: inventory.source,
    inventorySha256: await sha256(join(input.output, "inventory.json")),
    fileCount: manifestPaths.length + 2,
    files: [...manifestPaths, "SHA256SUMS", "deployment-manifest.json"],
    signerIdentity: "https://github.com/Batestinha/rockingest/.github/workflows/release-deploy.yml@refs/heads/main"
  }, null, 2)}\n`, { mode: 0o600, flag: "wx" });
  process.stdout.write(`${input.output}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "bundle assembly failed"}\n`);
  process.exitCode = 1;
});
