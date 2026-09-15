import { constants } from "node:fs";
import { open, readFile, mkdir, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { COMMIT, HASH, exactKeys, requireValue, sha256 } from "./local-release-contract.mjs";
import { validateVerification } from "./local-verification.mjs";

export const PARSER_PATHS = new Set([
  "workers/ingestion/src/climbing_ingest_worker/candidates.py",
  "workers/ingestion/src/climbing_ingest_worker/parsers.py",
  "workers/ingestion/src/climbing_ingest_worker/parser_version.py",
  "workers/ingestion/src/climbing_ingest_worker/rendered_tables.py",
  "workers/ingestion/src/climbing_ingest_worker/ocr_regions.py",
  "workers/ingestion/src/climbing_ingest_worker/topo_extraction.py",
  "workers/ingestion/src/climbing_ingest_worker/map_extraction.py",
  "workers/ingestion/src/climbing_ingest_worker/pdf_objects.py",
  "workers/ingestion/src/climbing_ingest_worker/guidebook_observations.py",
  "workers/ingestion/tests/test_candidates.py",
  "workers/ingestion/tests/test_parsers.py",
  "workers/ingestion/tests/test_rendered_tables.py",
  "workers/ingestion/tests/test_ocr_regions.py",
  "workers/ingestion/tests/test_topo_extraction.py",
  "workers/ingestion/tests/test_map_extraction.py",
  "workers/ingestion/tests/test_pdf_objects.py",
  "workers/ingestion/tests/test_guidebook_observations.py",
]);
export function git(repository, args, options = {}) {
  const result = spawnSync("git", ["-c", "core.hooksPath=/dev/null", "-C", repository, ...args], {
    encoding: "utf8", timeout: 120000, maxBuffer: 32 * 1024 * 1024, ...options,
  });
  requireValue(result.status === 0, `local Git operation failed: ${result.stderr || result.error || "unknown error"}`);
  return result.stdout.trimEnd();
}
export function validatePromotionRequest(request) {
  requireValue(exactKeys(request, ["schemaVersion", "runId", "baseCommit", "candidateCommit", "candidateTree",
    "bundleSha256", "bundleBytes", "fixtures"]) && request.schemaVersion === "rockingest.parser-promotion.v1"
    && /^[a-f0-9]{8}-[a-f0-9]{4}-[1-5][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/u.test(request.runId)
    && [request.baseCommit, request.candidateCommit, request.candidateTree].every(v => COMMIT.test(v))
    && HASH.test(request.bundleSha256) && Number.isSafeInteger(request.bundleBytes)
    && request.bundleBytes > 0 && request.bundleBytes <= 32 * 1024 * 1024
    && Array.isArray(request.fixtures) && request.fixtures.length > 0 && request.fixtures.length <= 128,
  "invalid parser promotion request");
  const names = new Set();
  for (const fixture of request.fixtures) {
    requireValue(exactKeys(fixture, ["name", "sha256", "bytes"]) && /^fixture-[0-9]+\.json$/u.test(fixture.name)
      && !names.has(fixture.name) && HASH.test(fixture.sha256) && Number.isSafeInteger(fixture.bytes)
      && fixture.bytes > 0 && fixture.bytes <= 8 * 1024 * 1024, "invalid protected fixture identity");
    names.add(fixture.name);
  }
  requireValue(request.fixtures.reduce((total, fixture) => total + fixture.bytes, 0) <= 32 * 1024 * 1024,
    "protected fixtures exceed aggregate size limit");
  return request;
}
export async function stableBytes(filename, expectedHash, expectedBytes) {
  const handle = await open(filename, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const before = await handle.stat();
    requireValue(before.isFile() && before.nlink === 1 && before.size === expectedBytes, "unsafe promotion artifact");
    const contents = Buffer.alloc(expectedBytes);
    let offset = 0;
    while (offset < contents.length) {
      const result = await handle.read(contents, offset, contents.length - offset, offset);
      requireValue(result.bytesRead > 0, "promotion artifact was truncated");
      offset += result.bytesRead;
    }
    const after = await handle.stat();
    requireValue(sha256(contents) === expectedHash && before.size === after.size && before.mtimeMs === after.mtimeMs,
      "promotion artifact changed");
    return contents;
  } finally { await handle.close(); }
}
export function candidateChanges(repository, request) {
  const parents = git(repository, ["rev-list", "--parents", "-n", "1", request.candidateCommit]).split(" ");
  requireValue(parents.length === 2 && parents[0] === request.candidateCommit && parents[1] === request.baseCommit,
    "candidate must have exactly the recorded base as parent");
  requireValue(git(repository, ["rev-parse", `${request.candidateCommit}^{tree}`]) === request.candidateTree,
    "candidate tree differs from request");
  const files = git(repository, ["diff", "--name-only", "--no-renames", "-z", request.baseCommit, request.candidateCommit, "--"])
    .split("\0").filter(Boolean);
  requireValue(files.length > 0 && files.some(file => file.startsWith("workers/ingestion/src/")), "candidate contains no parser change");
  for (const file of files) {
    requireValue(PARSER_PATHS.has(file) || /^workers\/ingestion\/evals\/generated\/[a-zA-Z0-9_/-]+\.json$/u.test(file),
      `ineligible parser path: ${file}`);
    const entry = git(repository, ["ls-tree", request.candidateCommit, "--", file]);
    requireValue(/^100644 blob [a-f0-9]{40}\t/u.test(entry), `parser path is deleted, executable or indirect: ${file}`);
  }
  const versionPath = "workers/ingestion/src/climbing_ingest_worker/parser_version.py";
  if (files.some(file => file.startsWith("workers/ingestion/src/") && file !== versionPath)) {
    const before = git(repository, ["show", `${request.baseCommit}:${versionPath}`]);
    const after = git(repository, ["show", `${request.candidateCommit}:${versionPath}`]);
    const version = text => /^DETERMINISTIC_PARSER_VERSION\s*=\s*["']([^"']+)["']\s*$/mu.exec(text)?.[1];
    requireValue(version(before) && version(after) && version(before) !== version(after),
      "parser extraction changes require a deterministic parser version bump");
  }
  const diff = git(repository, ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", request.baseCommit, request.candidateCommit, "--"]);
  requireValue(Buffer.byteLength(diff) <= 2 * 1024 * 1024, "parser diff exceeds size limit");
  return { files, diff };
}
export async function importCandidate({ repository, directory, request, staging }) {
  validatePromotionRequest(request);
  const contents = await stableBytes(path.join(directory, "candidate.bundle"), request.bundleSha256, request.bundleBytes);
  await mkdir(staging, { mode: 0o700 });
  const bundle = path.join(staging, "candidate.bundle");
  await writeFile(bundle, contents, { mode: 0o400, flag: "wx" });
  git(repository, ["bundle", "verify", bundle]);
  const reference = `refs/heads/local-promotion/${request.runId}`;
  requireValue(git(repository, ["bundle", "list-heads", bundle]) === `${request.candidateCommit} ${reference}`,
    "bundle exports unexpected references");
  git(repository, ["fetch", "--no-tags", bundle, `${reference}:refs/candidates/${request.runId}`]);
  const changes = candidateChanges(repository, request);
  await mkdir(path.join(staging, "fixtures"), { mode: 0o700 });
  for (const fixture of request.fixtures) {
    const data = await stableBytes(path.join(directory, "fixtures", fixture.name), fixture.sha256, fixture.bytes);
    JSON.parse(data);
    await writeFile(path.join(staging, "fixtures", fixture.name), data, { mode: 0o400, flag: "wx" });
  }
  return changes;
}
export function assertCurrentBase(repository, request) {
  const head = git(repository, ["rev-parse", "refs/heads/main"]);
  requireValue(head === request.baseCommit, "stale_parser_base");
}
export function promoteVerifiedCandidate(repository, request, verification) {
  validatePromotionRequest(request);
  validateVerification(verification, { commit: request.candidateCommit, tree: request.candidateTree }, { parser: true });
  requireValue(verification.baseCommit === request.baseCommit, "candidate verification base changed");
  candidateChanges(repository, request);
  // Compare-and-swap preserves the exact commit that was tested. No squash,
  // cherry-pick, implicit rebase, force-push or hook execution is allowed.
  git(repository, ["update-ref", "refs/heads/main", request.candidateCommit, request.baseCommit]);
  return request.candidateCommit;
}
