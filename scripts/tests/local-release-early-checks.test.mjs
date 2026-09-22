import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { compatibleImageIdentity, pinnedAutomationImage,
  unchangedImageInputs } from "../../ops/local-release/early-checks.mjs";

const registry = "169.254.74.1:5055/topomare";
const image = `${registry}/rockingest-automation@sha256:${"a".repeat(64)}`;

test("early check accepts one exact local automation digest and image identity", () => {
  assert.equal(pinnedAutomationImage(`ROCKINGEST_AUTOMATION_IMAGE=${image}\n`, registry), image);
  for (const value of ["rockingest-automation:latest", image.replace("automation", "ingestion"),
    `${image}\nROCKINGEST_AUTOMATION_IMAGE=${image}`, image.replace(registry, "example.com")]) {
    assert.equal(pinnedAutomationImage(`ROCKINGEST_AUTOMATION_IMAGE=${value}\n`, registry), null);
  }
  const commit = "b".repeat(40);
  const inspected = [{ Os: "linux", Architecture: "amd64", Config: { Labels: {
    "org.opencontainers.image.revision": commit, "de.topomare.source.tree": "c".repeat(40),
  } } }];
  assert.equal(compatibleImageIdentity(inspected, commit), commit);
  assert.equal(compatibleImageIdentity([{ ...inspected[0], Architecture: "arm64" }], commit), null);
  assert.equal(compatibleImageIdentity([{ ...inspected[0], Config: { Labels: {} } }], commit), null);
});

test("early check reuses dependencies only for an ancestor with unchanged image inputs", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "rockingest-early-check-"));
  const git = (...args) => {
    const result = spawnSync("git", ["-C", root, ...args], { encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };
  try {
    git("init", "-q");
    git("config", "user.name", "Release test");
    git("config", "user.email", "release-test@invalid");
    await mkdir(path.join(root, "workers/ingestion"), { recursive: true });
    await writeFile(path.join(root, "package-lock.json"), "locked\n");
    await writeFile(path.join(root, "workers/ingestion/parser.py"), "one\n");
    git("add", "."); git("commit", "-qm", "base");
    const base = git("rev-parse", "HEAD");
    await writeFile(path.join(root, "workers/ingestion/parser.py"), "two\n");
    git("add", "."); git("commit", "-qm", "application fix");
    const application = git("rev-parse", "HEAD");
    assert.equal(unchangedImageInputs(root, base, application), true);
    assert.equal(unchangedImageInputs(root, application, base), false);
    await writeFile(path.join(root, "package-lock.json"), "changed dependencies\n");
    git("add", "."); git("commit", "-qm", "dependency change");
    assert.equal(unchangedImageInputs(root, base, git("rev-parse", "HEAD")), false);
    assert.equal(unchangedImageInputs(root, "not a commit", application), false);
  } finally { await rm(root, { recursive: true, force: true }); }
});
