#!/usr/bin/env node

import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { chmod, copyFile, mkdir, open, readFile, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { releaseTargets } from "./release-build-contract.mjs";
import { worktreeSourceIdentity } from "./lib/worktree-source-identity.mjs";

const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const signer = "https://github.com/Batestinha/rockingest/.github/workflows/release-deploy.yml@refs/heads/main";
const issuer = "https://token.actions.githubusercontent.com";

function fail(message) {
  throw new Error(`operator recovery release assembly failed: ${message}`);
}

function run(command, arguments_, { capture = true } = {}) {
  const result = spawnSync(command, arguments_, {
    cwd: repositoryRoot,
    encoding: "utf8",
    stdio: capture ? ["ignore", "pipe", "pipe"] : ["ignore", "ignore", "pipe"],
    maxBuffer: 16 * 1024 * 1024
  });
  if (result.error || result.status !== 0) {
    fail(`${command} ${arguments_[0] ?? ""} failed${result.stderr ? `: ${result.stderr.trim()}` : ""}`);
  }
  return result.stdout?.trim() ?? "";
}

function parseArguments() {
  const values = process.argv.slice(2);
  if (values.length !== 4 || values[0] !== "--manifest" || values[2] !== "--output"
      || !isAbsolute(values[1]) || !isAbsolute(values[3]) || values[3] === "/") {
    fail("usage: --manifest /absolute/operator-manifest.json --output /absolute/new-directory");
  }
  return { manifestPath: resolve(values[1]), outputPath: resolve(values[3]) };
}

function exactKeys(value, expected, label) {
  if (value === null || typeof value !== "object" || Array.isArray(value)
      || JSON.stringify(Object.keys(value).sort()) !== JSON.stringify([...expected].sort())) {
    fail(`${label} shape is invalid`);
  }
}

function validateManifest(value) {
  exactKeys(value, [
    "schemaVersion", "reason", "outerBundleSignature", "cutoverPhase", "migrationCeiling",
    "imageSource", "providerContracts", "allowedTargetChanges", "artifacts"
  ], "manifest");
  if (value.schemaVersion !== "rockingest.operator-recovery-release.v1"
      || value.reason !== "github-actions-runner-billing-unavailable"
      || value.outerBundleSignature !== "waived-by-repository-owner"
      || value.cutoverPhase !== "subscription_additive"
      || value.migrationCeiling !== "027_workspace_and_codex_subscription.sql") {
    fail("manifest does not describe the one reviewed additive recovery case");
  }
  exactKeys(value.imageSource, [
    "commit", "tree", "workflowRunId", "workflowRunUrl", "buildGate", "vulnerabilityGate",
    "publicationGate", "imageSigningGate"
  ], "image source");
  if (!/^[a-f0-9]{40}$/u.test(value.imageSource.commit)
      || !/^[a-f0-9]{40}$/u.test(value.imageSource.tree)
      || !Number.isSafeInteger(value.imageSource.workflowRunId)
      || value.imageSource.workflowRunUrl !== `https://github.com/Batestinha/rockingest/actions/runs/${value.imageSource.workflowRunId}`
      || ["buildGate", "vulnerabilityGate", "publicationGate", "imageSigningGate"]
        .some((gate) => value.imageSource[gate] !== "success")) {
    fail("image source evidence is incomplete");
  }
  exactKeys(value.providerContracts, [
    "browserBoundaryVersion", "catalogProposalVersion", "platformCommit", "rockdbCommit"
  ], "provider contracts");
  if (value.providerContracts.browserBoundaryVersion !== 3
      || value.providerContracts.catalogProposalVersion !== 1
      || !/^[a-f0-9]{40}$/u.test(value.providerContracts.platformCommit)
      || !/^[a-f0-9]{40}$/u.test(value.providerContracts.rockdbCommit)) {
    fail("provider contract evidence is invalid");
  }
  if (!Array.isArray(value.allowedTargetChanges) || value.allowedTargetChanges.length < 1
      || value.allowedTargetChanges.some((path) => typeof path !== "string"
        || !/^[A-Za-z0-9._/-]+$/u.test(path) || path.startsWith("/") || path.includes(".."))
      || new Set(value.allowedTargetChanges).size !== value.allowedTargetChanges.length) {
    fail("allowed target changes are invalid");
  }
  if (!Array.isArray(value.artifacts) || value.artifacts.length !== releaseTargets.length) {
    fail("manifest must contain exactly seven artifacts");
  }
  for (let index = 0; index < releaseTargets.length; index += 1) {
    const target = releaseTargets[index];
    const artifact = value.artifacts[index];
    exactKeys(artifact, ["role", "runtimeKey", "reference", "digest"], `artifact ${index}`);
    if (artifact.role !== target.role || artifact.runtimeKey !== target.runtimeKey
        || !/^sha256:[a-f0-9]{64}$/u.test(artifact.digest)
        || artifact.reference !== `${target.repository}@${artifact.digest}`) {
      fail(`artifact ${target.role} is not one exact immutable release target`);
    }
  }
  return value;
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

async function writeExclusive(path, content, mode = 0o600) {
  await writeFile(path, content, { flag: "wx", mode });
}

async function copyTracked(relativePath, outputRoot, mode) {
  const source = join(repositoryRoot, relativePath);
  const target = join(outputRoot, relativePath);
  await mkdir(dirname(target), { recursive: true, mode: 0o755 });
  await copyFile(source, target, constants.COPYFILE_EXCL);
  await chmod(target, mode);
}

async function main() {
  const { manifestPath, outputPath } = parseArguments();
  const manifest = validateManifest(JSON.parse(await readFile(manifestPath, "utf8")));
  if (run("git", ["status", "--porcelain=v1", "--untracked-files=all"]) !== "") {
    fail("repository worktree must be clean");
  }
  if (run("git", ["branch", "--show-current"]) !== "main") fail("operator release requires main");
  const targetSource = await worktreeSourceIdentity(repositoryRoot);
  if (targetSource.commit !== run("git", ["rev-parse", "refs/remotes/origin/main"])) {
    fail("operator release requires a source commit synchronized with origin/main");
  }
  run("git", ["merge-base", "--is-ancestor", manifest.imageSource.commit, targetSource.commit]);
  if (run("git", ["rev-parse", `${manifest.imageSource.commit}^{tree}`]) !== manifest.imageSource.tree) {
    fail("image source commit/tree evidence differs from the repository");
  }
  const changedPaths = run("git", ["diff", "--name-only", `${manifest.imageSource.commit}..${targetSource.commit}`])
    .split("\n").filter(Boolean);
  const allowedChanges = new Set(manifest.allowedTargetChanges);
  if (changedPaths.length < 1 || changedPaths.some((path) => !allowedChanges.has(path))) {
    fail("target source changes extend beyond the operator-reviewed configuration allowlist");
  }

  for (const artifact of manifest.artifacts) {
    run("/usr/local/bin/cosign", [
      "verify", "--certificate-identity", signer, "--certificate-oidc-issuer", issuer,
      artifact.reference
    ], { capture: false });
    const immutableTag = `${artifact.reference.slice(0, artifact.reference.indexOf("@"))}:rockingest-${manifest.imageSource.tree}`;
    const observedDigest = run("skopeo", ["inspect", "--format", "{{.Digest}}", `docker://${immutableTag}`]);
    if (observedDigest !== artifact.digest) fail(`immutable source-tree tag differs for ${artifact.role}`);
  }

  await mkdir(outputPath, { mode: 0o700 });
  const composePath = join(repositoryRoot, "ops", "production", "compose.yaml");
  const inventory = {
    schemaVersion: "rockingest.oci-release-inventory.v3",
    createdAt: new Date().toISOString(),
    source: targetSource,
    composeSha256: await sha256(composePath),
    codexCliVersion: "0.153.4",
    cutoverPhase: manifest.cutoverPhase,
    migrationCeiling: manifest.migrationCeiling,
    providerContracts: manifest.providerContracts,
    artifacts: manifest.artifacts,
    operatorOverride: {
      schemaVersion: manifest.schemaVersion,
      reason: manifest.reason,
      outerBundleSignature: manifest.outerBundleSignature,
      imageSource: manifest.imageSource,
      allowedTargetChanges: manifest.allowedTargetChanges
    }
  };
  await writeExclusive(join(outputPath, "inventory.json"), `${JSON.stringify(inventory, null, 2)}\n`);
  await writeExclusive(join(outputPath, "runtime-images.env"),
    `${manifest.artifacts.map((artifact) => `${artifact.runtimeKey}=${artifact.reference}`).join("\n")}\n`);
  for (const [relativePath, mode] of [
    ["ops/production/compose.yaml", 0o644],
    ["ops/production/provision-compute-egress.sh", 0o555],
    ["ops/production/strongsidecar-compute-launcher", 0o555],
    ["ops/production/strongsidecar-compute-ssh", 0o555],
    ["workers/ingestion/src/climbing_ingest_worker/parser_version.py", 0o644]
  ]) await copyTracked(relativePath, outputPath, mode);

  const manifestSha256 = await sha256(manifestPath);
  const receipt = {
    schemaVersion: "rockingest.operator-recovery-receipt.v1",
    assembledAt: new Date().toISOString(),
    targetSource,
    imageSource: manifest.imageSource,
    providerContracts: manifest.providerContracts,
    cutoverPhase: manifest.cutoverPhase,
    migrationCeiling: manifest.migrationCeiling,
    outerBundleSignature: {
      status: "waived",
      authority: "repository-owner-request",
      reason: manifest.reason
    },
    imageVerification: {
      signer,
      issuer,
      immutableSourceTreeTagsVerified: true,
      signaturesVerified: true
    },
    manifestSha256
  };
  await writeExclusive(join(outputPath, "operator-recovery-receipt.json"),
    `${JSON.stringify(receipt, null, 2)}\n`);

  const files = [
    "inventory.json",
    "operator-recovery-receipt.json",
    "runtime-images.env",
    "ops/production/compose.yaml",
    "ops/production/provision-compute-egress.sh",
    "ops/production/strongsidecar-compute-launcher",
    "ops/production/strongsidecar-compute-ssh",
    "workers/ingestion/src/climbing_ingest_worker/parser_version.py"
  ];
  const sums = [];
  for (const relativePath of files) sums.push(`${await sha256(join(outputPath, relativePath))}  ${relativePath}`);
  await writeExclusive(join(outputPath, "SHA256SUMS"), `${sums.join("\n")}\n`);
  process.stdout.write(`${outputPath}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : "operator recovery assembly failed"}\n`);
  process.exitCode = 1;
});
