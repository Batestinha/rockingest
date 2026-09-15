import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import { PARSER_PATHS, git, candidateChanges, assertCurrentBase, promoteVerifiedCandidate, validatePromotionRequest } from "../lib/parser-promotion.mjs";
import { RELEASE_CHECKS } from "../lib/local-verification.mjs";

test("OCR and topo patch paths are narrow and exclude controllers, identities and geographic approval", () => {
  for (const module of ["ocr_regions", "topo_extraction", "map_extraction", "pdf_objects", "guidebook_observations"]) {
    assert.equal(PARSER_PATHS.has(`workers/ingestion/src/climbing_ingest_worker/${module}.py`), true);
    assert.equal(PARSER_PATHS.has(`workers/ingestion/tests/test_${module}.py`), true);
  }
  for (const module of ["db", "codex_review", "ocr_adjudication", "source_asset_storage", "evidence_computation", "georeference"]) {
    assert.equal(PARSER_PATHS.has(`workers/ingestion/src/climbing_ingest_worker/${module}.py`), false);
  }
});

async function fixture(run) {
  const repository = await mkdtemp(path.join(os.tmpdir(), "parser-promotion-"));
  try {
    git(repository, ["init", "-b", "main"]);
    git(repository, ["config", "user.name", "Fixture"]); git(repository, ["config", "user.email", "fixture@invalid"]);
    const parser = path.join(repository, "workers/ingestion/src/climbing_ingest_worker/parsers.py");
    await mkdir(path.dirname(parser), { recursive: true }); await writeFile(parser, "value = 1\n");
    const version = path.join(path.dirname(parser), "parser_version.py");
    await writeFile(version, 'DETERMINISTIC_PARSER_VERSION = "fixture-v1"\n');
    git(repository, ["add", "."]); git(repository, ["commit", "-m", "base"]);
    const base = git(repository, ["rev-parse", "HEAD"]);
    git(repository, ["checkout", "-b", "candidate"]); await writeFile(parser, "value = 2\n");
    await writeFile(version, 'DETERMINISTIC_PARSER_VERSION = "fixture-v2"\n');
    git(repository, ["add", "."]); git(repository, ["commit", "-m", "candidate"]);
    const request = { schemaVersion: "rockingest.parser-promotion.v1", runId: "11111111-1111-4111-8111-111111111111",
      baseCommit: base, candidateCommit: git(repository, ["rev-parse", "HEAD"]), candidateTree: git(repository, ["rev-parse", "HEAD^{tree}"]),
      bundleSha256: "a".repeat(64), bundleBytes: 100, fixtures: [{ name: "fixture-0.json", sha256: "b".repeat(64), bytes: 100 }] };
    const verification = { schemaVersion: "rockingest.local-verification.v1", ok: true,
      source: { commit: request.candidateCommit, tree: request.candidateTree }, baseCommit: base,
      protectedBaseline: true, triggerFixed: true, checks: [...RELEASE_CHECKS, "trigger-baseline", "trigger-eval"]
        .map(name => ({ name, ok: true, exitCode: 0, logSha256: "a".repeat(64) })) };
    await run({ repository, request, verification, parser, version });
  } finally { await rm(repository, { recursive: true, force: true }); }
}
test("eligible parser fixes advance main to the exact tested commit", async () => fixture(async ({ repository, request, verification }) => {
  validatePromotionRequest(request); assertCurrentBase(repository, request);
  assert.equal(candidateChanges(repository, request).files.length, 2);
  assert.equal(promoteVerifiedCandidate(repository, request, verification), request.candidateCommit);
  assert.equal(git(repository, ["rev-parse", "main"]), request.candidateCommit);
}));
test("extraction promotion without a version bump is rejected independently", async () => fixture(async ({ repository, request, version }) => {
  await writeFile(version, 'DETERMINISTIC_PARSER_VERSION = "fixture-v1"\n');
  git(repository, ["add", "."]); git(repository, ["commit", "--amend", "--no-edit"]);
  assert.throws(() => candidateChanges(repository, { ...request, candidateCommit: git(repository, ["rev-parse", "HEAD"]),
    candidateTree: git(repository, ["rev-parse", "HEAD^{tree}"]) }), /version bump/u);
}));
test("failed, incomplete and foreign verification never advances main", async () => fixture(async ({ repository, request, verification }) => {
  for (const changed of [{ ok: false }, { triggerFixed: false }, { protectedBaseline: false }, { checks: [] },
    { checks: [{ ok: false }] }, { checks: verification.checks.slice(1) },
    { checks: [...verification.checks, verification.checks[0]] },
    { source: { ...verification.source, tree: "c".repeat(40) } }]) {
    assert.throws(() => promoteVerifiedCandidate(repository, request, { ...verification, ...changed }));
    assert.equal(git(repository, ["rev-parse", "main"]), request.baseCommit);
  }
}));
test("concurrent main changes reject promotion without overwriting the new head", async () => fixture(async ({ repository, request, verification, parser }) => {
  git(repository, ["checkout", "main"]); await writeFile(parser, "value = 3\n"); git(repository, ["add", "."]);
  git(repository, ["commit", "-m", "concurrent"]); const current = git(repository, ["rev-parse", "HEAD"]);
  assert.throws(() => assertCurrentBase(repository, request), /stale_parser_base/u);
  assert.throws(() => promoteVerifiedCandidate(repository, request, verification));
  assert.equal(git(repository, ["rev-parse", "main"]), current);
}));
test("parser-only eligibility rejects deployment scripts and executable changes", async () => fixture(async ({ repository, request, parser }) => {
  await writeFile(path.join(repository, "deploy.sh"), "malicious\n"); git(repository, ["add", "."]);
  git(repository, ["commit", "--amend", "--no-edit"]);
  const changed = { ...request, candidateCommit: git(repository, ["rev-parse", "HEAD"]), candidateTree: git(repository, ["rev-parse", "HEAD^{tree}"]) };
  assert.throws(() => candidateChanges(repository, changed), /ineligible parser path/u);
  git(repository, ["rm", "deploy.sh"]); git(repository, ["update-index", "--chmod=+x", path.relative(repository, parser)]);
  git(repository, ["commit", "--amend", "--no-edit"]);
  assert.throws(() => candidateChanges(repository, { ...request, candidateCommit: git(repository, ["rev-parse", "HEAD"]),
    candidateTree: git(repository, ["rev-parse", "HEAD^{tree}"]) }), /executable/u);
}));
