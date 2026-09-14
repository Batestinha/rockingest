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
  validatePublicationReceipt,
  validateRetainedImageReceipt,
  validateLocalApiImageReceipt,
  validateLocalBrowserImageReceipt
} from "./release-build-contract.mjs";
import { LOCAL_INVENTORY_SCHEMA, localReleaseTargets, validateLocalImageReceipt } from "./lib/local-release-contract.mjs";
import { worktreeSourceIdentity } from "./lib/worktree-source-identity.mjs";

const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const sourceRepository = "https://github.com/Batestinha/rockingest";

function fail(message) {
  throw new Error(`deployment bundle assembly failed: ${message}`);
}

function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) =>
      `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function parseArguments() {
  const values = process.argv.slice(2);
  let localPrincipal;
  if (values.length === 8 && values[6] === "--retained-local-signer") {
    localPrincipal = values[7];
    if (!/^[a-z0-9][a-z0-9._-]{2,79}$/u.test(localPrincipal)) fail("invalid local signer principal");
    values.splice(6, 2);
  }
  if (values.length !== 6 || values[0] !== "--inventory" || values[2] !== "--receipts"
      || values[4] !== "--output" || !values.slice(1).every((value, index) => (
        index % 2 === 1 || isAbsolute(value)
      ))) {
    fail("usage: --inventory /absolute/inventory.json --receipts /absolute/receipts --output /absolute/new-directory");
  }
  const output = resolve(values[5]);
  if (output === "/") fail("output directory is unsafe");
  return { inventory: resolve(values[1]), receipts: resolve(values[3]), output, localPrincipal };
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
  const inventory = validateInventoryShape(JSON.parse(await readFile(input.inventory, "utf8")), { retainedLocal: Boolean(input.localPrincipal) });
  const isLocal = inventory.schemaVersion === LOCAL_INVENTORY_SCHEMA;
  if (isLocal && !input.localPrincipal) fail("local releases require the installed signer principal");
  const targets = isLocal ? localReleaseTargets(inventory.registry) : releaseTargets;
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
  for (const target of targets) {
    const name = `${target.role}.publication.json`;
    if (!publicationIndex.receipts.includes(name)) fail(`publication receipt is missing: ${target.role}`);
    const path = join(input.receipts, name);
    const receipt = JSON.parse(await readFile(path, "utf8"));
    const artifact = inventory.artifacts.find((candidate) => candidate.role === target.role);
    if (!artifact) fail(`inventory artifact is missing: ${target.role}`);
    if (isLocal) {
      validateLocalImageReceipt(receipt, inventory, target.role, input.localPrincipal);
    } else if (input.localPrincipal && receipt.schemaVersion === "rockingest.local-browser-image.v1") {
      validateLocalBrowserImageReceipt(receipt, target, artifact, inventory.source, input.localPrincipal);
    } else if (input.localPrincipal && receipt.schemaVersion === "rockingest.local-api-probe-image.v1") {
      validateLocalApiImageReceipt(receipt, target, artifact, inventory.source, input.localPrincipal);
    } else {
      (input.localPrincipal ? validateRetainedImageReceipt : validatePublicationReceipt)(receipt, target, artifact, inventory.source);
    }
    receipts.push({ name, path });
  }

  await mkdir(input.output, { mode: 0o700 });
  await mkdir(join(input.output, "publication"), { mode: 0o700 });
  await mkdir(join(input.output, "ops", "production"), { recursive: true, mode: 0o700 });
  await mkdir(join(input.output, "ops", "production", "systemd"), {
    recursive: true,
    mode: 0o700
  });
  await mkdir(join(input.output, "ops", "portability"), { recursive: true, mode: 0o700 });
  await mkdir(join(input.output, "workers", "ingestion", "src", "climbing_ingest_worker"), {
    recursive: true,
    mode: 0o700
  });
  await copyTracked(input.inventory, join(input.output, "inventory.json"));
  if (isLocal) {
    const verification = join(dirname(input.inventory), "verification.json");
    if (await sha256(verification) !== inventory.verificationSha256) fail("verification evidence changed");
    await copyTracked(verification, join(input.output, "verification.json"));
  }
  await writeFile(join(input.output, "runtime-images.env"),
    `${inventory.artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`,
    { mode: 0o600, flag: "wx" });
  await writeFile(join(input.output, ".topomare-source.json"), `${canonicalJson({
    schemaVersion: "topomare.staged-source.v1",
    service: "rockingest",
    repository: sourceRepository,
    commit: source.commit,
    tree: source.tree,
  })}\n`, { mode: 0o444, flag: "wx" });
  await copyTracked(publicationIndexPath, join(input.output, "publication-index.json"));
  for (const receipt of receipts) {
    await copyTracked(receipt.path, join(input.output, "publication", receipt.name));
  }
  for (const name of ["compose.yaml", "compose.heavy.yaml"]) {
    await copyTracked(
      join(repositoryRoot, "ops", "production", name),
      join(input.output, "ops", "production", name),
      0o644
    );
  }
  for (const name of ["runtime-configuration.v1.json", "volume-bindings.v1.json"]) {
    await copyTracked(
      join(repositoryRoot, "ops", "portability", name),
      join(input.output, "ops", "portability", name),
      0o644
    );
  }
  for (const name of [
    "provision-recovery-egress.sh",
    "provision-recovery-executor.sh",
    "recovery-executor-launcher",
    "recovery-executor-ssh",
    ...(isLocal ? ["local-recovery-image.py"] : [])
  ]) {
    await copyTracked(
      join(repositoryRoot, "ops", "production", name),
      join(input.output, "ops", "production", name),
      0o555
    );
  }
  for (const name of [
    "topomare-rockingest-recovery-executor-firewall.service",
    "topomare-rockingest-recovery-executor-ssh.service"
  ]) {
    await copyTracked(
      join(repositoryRoot, "ops", "production", "systemd", name),
      join(input.output, "ops", "production", "systemd", name),
      0o644
    );
  }
  await copyTracked(
    join(repositoryRoot, "workers", "ingestion", "src", "climbing_ingest_worker", "parser_version.py"),
    join(input.output, "workers", "ingestion", "src", "climbing_ingest_worker", "parser_version.py"),
    0o644
  );

  const manifestPaths = [
    ".topomare-source.json",
    "inventory.json",
    ...(isLocal ? ["verification.json", "ops/production/local-recovery-image.py"] : []),
    "runtime-images.env",
    "publication-index.json",
    ...receipts.map((receipt) => `publication/${receipt.name}`),
    "ops/production/compose.yaml",
    "ops/production/compose.heavy.yaml",
    "ops/production/provision-recovery-egress.sh",
    "ops/production/provision-recovery-executor.sh",
    "ops/production/recovery-executor-launcher",
    "ops/production/recovery-executor-ssh",
    "ops/production/systemd/topomare-rockingest-recovery-executor-firewall.service",
    "ops/production/systemd/topomare-rockingest-recovery-executor-ssh.service",
    "ops/portability/runtime-configuration.v1.json",
    "ops/portability/volume-bindings.v1.json",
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
    signerIdentity: input.localPrincipal ?? "https://github.com/Batestinha/rockingest/.github/workflows/release-deploy.yml@refs/heads/main"
  }, null, 2)}\n`, { mode: 0o600, flag: "wx" });
  process.stdout.write(`${input.output}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "bundle assembly failed"}\n`);
  process.exitCode = 1;
});
