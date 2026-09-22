import { readFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { COMMIT, DIGEST } from "../../scripts/lib/local-release-contract.mjs";

// Only reuse an installed automation image when its test runner and every
// dependency input used by that image are identical to the candidate source.
// Candidate application code is still copied into an isolated container, and
// the normal checks run again against the newly built image before activation.
export const EARLY_CHECK_INPUTS = Object.freeze([
  "workers/auto_patch/Dockerfile",
  "package.json", "package-lock.json", "tsconfig.base.json",
  "packages/core/package.json", "apps/api/package.json", "apps/web/package.json",
  "apps/development-mobile/package.json",
  "workers/ingestion/pyproject.toml", "workers/ingestion/requirements-torch-cpu.txt",
  "ops/local-release/verify.sh",
]);

export function pinnedAutomationImage(releaseEnvironment, registry) {
  const values = releaseEnvironment.split(/\r?\n/u)
    .filter(line => line.startsWith("ROCKINGEST_AUTOMATION_IMAGE="))
    .map(line => line.slice("ROCKINGEST_AUTOMATION_IMAGE=".length));
  if (values.length !== 1) return null;
  const image = values[0];
  return image.startsWith(`${registry}/rockingest-automation@`) &&
    DIGEST.test(image.slice(`${registry}/rockingest-automation@`.length)) ? image : null;
}

export function compatibleImageIdentity(inspected, candidateCommit) {
  const image = Array.isArray(inspected) && inspected.length === 1 ? inspected[0] : null;
  const labels = image?.Config?.Labels;
  const baseCommit = labels?.["org.opencontainers.image.revision"];
  const baseTree = labels?.["de.topomare.source.tree"];
  return image?.Os === "linux" && image?.Architecture === "amd64" &&
    COMMIT.test(baseCommit ?? "") && COMMIT.test(baseTree ?? "") &&
    COMMIT.test(candidateCommit) ? baseCommit : null;
}

export function unchangedImageInputs(workspace, baseCommit, candidateCommit) {
  if (!COMMIT.test(baseCommit) || !COMMIT.test(candidateCommit)) return false;
  const ancestor = spawnSync("git", ["-C", workspace, "merge-base", "--is-ancestor", baseCommit, candidateCommit]);
  if (ancestor.status !== 0 || ancestor.error) return false;
  const changed = spawnSync("git", ["-C", workspace, "diff", "--quiet", baseCommit, candidateCommit,
    "--", ...EARLY_CHECK_INPUTS]);
  return changed.status === 0 && !changed.error;
}

export async function retainedAutomationImage({ workspace, commit, registry, installedRoot,
  releaseEnvironmentFile = "/etc/topomare/rockingest/release.env" }) {
  const releaseEnvironment = await readFile(releaseEnvironmentFile, "utf8").catch(error => {
    if (error.code === "ENOENT") return "";
    throw error;
  });
  const image = pinnedAutomationImage(releaseEnvironment, registry);
  if (!image) return null;
  const inspected = spawnSync("docker", ["image", "inspect", image],
    { encoding: "utf8", timeout: 30000, maxBuffer: 1024 * 1024 });
  if (inspected.status !== 0 || inspected.error) return null;
  let baseCommit, imageMetadata;
  try {
    imageMetadata = JSON.parse(inspected.stdout);
    baseCommit = compatibleImageIdentity(imageMetadata, commit);
  }
  catch { return null; }
  if (!baseCommit) return null;
  const baseTree = spawnSync("git", ["-C", workspace, "rev-parse", `${baseCommit}^{tree}`],
    { encoding: "utf8" });
  const labeledTree = imageMetadata[0].Config.Labels["de.topomare.source.tree"];
  if (baseTree.status !== 0 || baseTree.error || baseTree.stdout.trim() !== labeledTree) return null;
  if (!unchangedImageInputs(workspace, baseCommit, commit)) return null;
  const [candidateRunner, installedRunner] = await Promise.all([
    readFile(path.join(workspace, "ops/local-release/verify.sh")),
    readFile(path.join(installedRoot, "ops/local-release/verify.sh")),
  ]);
  return candidateRunner.equals(installedRunner) ? image : null;
}
