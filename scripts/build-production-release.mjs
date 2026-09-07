#!/usr/bin/env node

import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { mkdir, open, readFile, stat, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  codexCliVersion,
  releaseCutoverPhases,
  releaseSchemaVersion,
  releaseTargets
} from "./release-build-contract.mjs";
import { readOciArchiveAttestations } from "./lib/oci-attestations.mjs";
import { worktreeSourceIdentity } from "./lib/worktree-source-identity.mjs";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function fail(message) {
  throw new Error(`production release build failed: ${message}`);
}

function run(command, arguments_, { capture = false } = {}) {
  const result = spawnSync(command, arguments_, {
    cwd: root, encoding: "utf8",
    stdio: capture ? ["ignore", "pipe", "pipe"] : "inherit",
    maxBuffer: 16 * 1024 * 1024,
  });
  if (result.error || result.status !== 0) {
    fail(`${command} failed${result.stderr ? `: ${result.stderr.trim()}` : ""}`);
  }
  return result.stdout?.trim() ?? "";
}

async function sha256File(path) {
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const hash = createHash("sha256");
    for await (const chunk of handle.createReadStream()) hash.update(chunk);
    return hash.digest("hex");
  } finally {
    await handle.close().catch(() => undefined);
  }
}

function requiredCommit(name) {
  const value = process.env[name];
  if (!/^[a-f0-9]{40}$/u.test(value ?? "")) fail(`${name} must be one locked 40-character commit`);
  return value;
}

function requiredCutoverPhase() {
  const value = process.env.ROCKINGEST_CUTOVER_PHASE;
  if (!Object.hasOwn(releaseCutoverPhases, value ?? "")) {
    fail(`ROCKINGEST_CUTOVER_PHASE must be one of ${Object.keys(releaseCutoverPhases).join(", ")}`);
  }
  return value;
}

function outputArgument() {
  const arguments_ = process.argv.slice(2);
  if (arguments_.length !== 2 || arguments_[0] !== "--output" ||
      !isAbsolute(arguments_[1]) || arguments_[1] === "/") {
    fail("usage: build-production-release.mjs --output /absolute/new-directory");
  }
  return resolve(arguments_[1]);
}

async function buildTarget(target, outputPath) {
  const archivePath = join(outputPath, `${target.role}.oci.tar`);
  const metadataPath = join(outputPath, `${target.role}.metadata.json`);
  run("docker", ["buildx", "build", "--file", target.dockerfile,
    "--platform", "linux/amd64", "--provenance=mode=max", "--sbom=true",
    "--metadata-file", metadataPath, "--output", `type=oci,dest=${archivePath}`, "."]);
  const metadata = JSON.parse(await readFile(metadataPath, "utf8"));
  const digest = metadata["containerimage.digest"];
  if (!/^sha256:[a-f0-9]{64}$/u.test(digest ?? "")) fail(`${target.role} produced no digest`);
  const [archiveMetadata, buildMetadata] = await Promise.all([stat(archivePath), stat(metadataPath)]);
  if (!archiveMetadata.isFile() || archiveMetadata.size < 1 || !buildMetadata.isFile() ||
      buildMetadata.size < 2) fail(`${target.role} output is incomplete`);
  const attestations = await readOciArchiveAttestations(
    archivePath,
    digest,
    target.repository
  ).catch((error) => fail(`${target.role} attestations are incomplete: ${error.message}`));
  return {
    role: target.role,
    runtimeKey: target.runtimeKey,
    reference: `${target.repository}@${digest}`,
    digest,
    archive: `${target.role}.oci.tar`,
    archiveBytes: archiveMetadata.size,
    archiveSha256: await sha256File(archivePath),
    metadata: `${target.role}.metadata.json`,
    metadataBytes: buildMetadata.size,
    metadataSha256: await sha256File(metadataPath),
    attestations,
  };
}

async function main() {
  const outputPath = outputArgument();
  run("docker", ["buildx", "version"], { capture: true });
  const source = await worktreeSourceIdentity(root);
  const committedTree = run("git", ["rev-parse", "--verify", "HEAD^{tree}"], { capture: true });
  if (!/^[a-f0-9]{40}$/u.test(committedTree) || source.tree !== committedTree) {
    fail("production images require the exact committed source tree with no tracked or untracked drift");
  }
  const composeSha256 = await sha256File(resolve(root, "ops/production/compose.yaml"));
  const cutoverPhase = requiredCutoverPhase();
  const providerContracts = {
    browserBoundaryVersion: 3,
    catalogProposalVersion: 1,
    platformCommit: requiredCommit("TOPOMARE_PLATFORM_CONTRACT_COMMIT"),
    rockdbCommit: requiredCommit("ROCKDB_CONTRACT_COMMIT")
  };
  await mkdir(outputPath, { mode: 0o700 });
  const artifacts = [];
  for (const target of releaseTargets) {
    artifacts.push(await buildTarget(target, outputPath));
    // The signed release retains each immutable OCI archive, not disposable
    // BuildKit layers. Bound hosted-runner disk use before starting the next
    // image while leaving the completed archive and metadata untouched.
    run("docker", ["buildx", "prune", "--all", "--force"]);
  }
  const finalSource = await worktreeSourceIdentity(root);
  if (source.commit !== finalSource.commit || source.tree !== finalSource.tree) {
    fail("source changed while images were built");
  }
  const inventory = {
    schemaVersion: releaseSchemaVersion,
    createdAt: new Date().toISOString(),
    source,
    composeSha256,
    codexCliVersion,
    cutoverPhase,
    migrationCeiling: releaseCutoverPhases[cutoverPhase],
    providerContracts,
    artifacts,
  };
  await writeFile(join(outputPath, "inventory.json"), `${JSON.stringify(inventory, null, 2)}\n`,
    { mode: 0o600, flag: "wx" });
  await writeFile(join(outputPath, "runtime-images.env"),
    `${artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`,
    { mode: 0o600, flag: "wx" });
  process.stdout.write(`${join(outputPath, "inventory.json")}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "release build failed"}\n`);
  process.exitCode = 1;
});
