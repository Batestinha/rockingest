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
import { LOCAL_INVENTORY_SCHEMA, LOCAL_CUTOVER_PHASE, LOCAL_MIGRATION_CEILING, LOCAL_RELEASE_PHASES, localReleaseTargets, requireValue, validateLocalInventory, canonicalJson } from "./lib/local-release-contract.mjs";
import { verifyBuildInputs } from "./local-build-inputs.mjs";
import { worktreeSourceIdentity } from "./lib/worktree-source-identity.mjs";
import { atomicJson, readBoundedJson } from "./lib/release-journal.mjs";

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

async function buildTarget(target, outputPath, source, inputs, sourceBundle, builder) {
  const archivePath = join(outputPath, `${target.role}.oci.tar`);
  const metadataPath = join(outputPath, `${target.role}.metadata.json`);
  run("docker", ["buildx", "build", "--file", target.dockerfile,
    "--builder", builder,
    "--build-context", `rockingest-inputs=${inputs}`,
    "--build-context", `rockingest-source=${sourceBundle}`,
    "--label", `org.opencontainers.image.revision=${source.commit}`,
    "--label", `de.topomare.source.tree=${source.tree}`,
    "--platform", "linux/amd64", "--provenance=mode=max",
    "--attest", "type=sbom,generator=docker.io/docker/buildkit-syft-scanner@sha256:ae4f3b554449e7e25548e7d8ccc029d17357348e30c6e3df01b92bc93654d6a9",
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
    dockerfileSha256: await sha256File(resolve(root, target.dockerfile)),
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
  const cutoverPhase = LOCAL_CUTOVER_PHASE;
  const registry = process.env.ROCKINGEST_LOCAL_REGISTRY;
  const targets = localReleaseTargets(registry);
  const inputs = process.env.ROCKINGEST_BUILD_INPUTS;
  const sourceBundle = process.env.ROCKINGEST_SOURCE_BUNDLE_DIRECTORY;
  const verificationFile = process.env.ROCKINGEST_RELEASE_VERIFICATION;
  const builder = process.env.ROCKINGEST_BUILDER;
  requireValue([inputs, sourceBundle, verificationFile].every(value => typeof value === "string" && isAbsolute(value)),
    "retained build inputs, source bundle directory and verification file are required");
  requireValue(/^rockingest-[a-z0-9-]+$/u.test(builder ?? ""), "a dedicated Rockingest builder is required");
  await verifyBuildInputs(inputs, JSON.parse(await readFile(resolve(root, "ops/local-release/build-inputs.lock.json"), "utf8")));
  const verification = JSON.parse(await readFile(verificationFile, "utf8"));
  requireValue(verification.schemaVersion === "rockingest.local-build-request.v1" &&
    verification.source?.commit === source.commit && verification.source?.tree === source.tree &&
    verification.purpose === "build-unverified-candidate",
    "build request must identify the exact unverified source");
  const verificationSha256 = await sha256File(verificationFile);
  const bundleHeads = run("git", ["bundle", "list-heads", join(sourceBundle, "source.bundle")], { capture: true });
  requireValue(bundleHeads.split("\n").some(line => line === `${source.commit} refs/heads/main`),
    "automation source bundle main differs from the release commit");
  const providerContracts = {
    browserBoundaryVersion: 3,
    catalogProposalVersion: LOCAL_RELEASE_PHASES[cutoverPhase].catalogProposalVersion,
    platformCommit: requiredCommit("TOPOMARE_PLATFORM_CONTRACT_COMMIT"),
    rockdbCommit: requiredCommit("ROCKDB_CONTRACT_COMMIT")
  };
  await mkdir(outputPath, { mode: 0o700, recursive: true });
  const stateFile = join(outputPath, "build-state.json");
  const identity = { source, registry, providerContracts, composeSha256, verificationSha256, cutoverPhase, migrationCeiling: LOCAL_MIGRATION_CEILING };
  const state = await readBoundedJson(stateFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
  if (state) requireValue(canonicalJson(state) === canonicalJson(identity), "retained build belongs to another source or request");
  else await atomicJson(stateFile, identity);
  const artifacts = [];
  for (const target of targets) {
    const receiptFile = join(outputPath, `${target.role}.built.json`);
    let artifact = await readBoundedJson(receiptFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
    if (artifact) {
      requireValue(artifact.role === target.role && artifact.reference === `${target.repository}@${artifact.digest}` &&
        artifact.archiveSha256 === await sha256File(join(outputPath, `${target.role}.oci.tar`)) &&
        artifact.metadataSha256 === await sha256File(join(outputPath, `${target.role}.metadata.json`)) &&
        artifact.dockerfileSha256 === await sha256File(resolve(root, target.dockerfile)), "retained build artifact changed");
    } else {
      artifact = await buildTarget(target, outputPath, source, inputs, sourceBundle, builder);
      await atomicJson(receiptFile, artifact);
    }
    artifacts.push(artifact);
  }
  const finalSource = await worktreeSourceIdentity(root);
  if (source.commit !== finalSource.commit || source.tree !== finalSource.tree) {
    fail("source changed while images were built");
  }
  const inventory = {
    schemaVersion: LOCAL_INVENTORY_SCHEMA,
    registry,
    verificationSha256,
    createdAt: new Date().toISOString(),
    source,
    composeSha256,
    codexCliVersion,
    cutoverPhase,
    migrationCeiling: LOCAL_MIGRATION_CEILING,
    providerContracts,
    artifacts,
  };
  validateLocalInventory(inventory);
  requireValue(await sha256File(verificationFile) === verificationSha256, "verification evidence changed during build");
  await writeFile(join(outputPath, "verification.json"), await readFile(verificationFile), { mode: 0o600 });
  await writeFile(join(outputPath, "inventory.json"), `${JSON.stringify(inventory, null, 2)}\n`,
    { mode: 0o600 });
  await writeFile(join(outputPath, "runtime-images.env"),
    `${artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`,
    { mode: 0o600 });
  process.stdout.write(`${join(outputPath, "inventory.json")}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "release build failed"}\n`);
  process.exitCode = 1;
});
