import assert from "node:assert/strict";
import { chmod, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import test from "node:test";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const tool = path.join(repoRoot, "ops/release/image_manifest.py");
const sourceCommit = "a".repeat(40);
const imageId = `sha256:${"b".repeat(64)}`;
const otherImageId = `sha256:${"c".repeat(64)}`;
const components = ["api", "web", "worker", "web-capture", "automation"];

async function fixture() {
  const root = await mkdtemp(path.join(tmpdir(), "climbing-release-manifest-test-"));
  const bin = path.join(root, "bin");
  await import("node:fs/promises").then(({ mkdir }) => mkdir(bin));
  const git = path.join(bin, "git");
  const docker = path.join(bin, "docker");
  const capture = path.join(bin, "capture-release-env");
  await writeFile(git, `#!/bin/sh
set -eu
case "$1" in
  rev-parse) printf '%s\\n' "\${FAKE_GIT_HEAD}" ;;
  status) printf '%s' "\${FAKE_GIT_STATUS:-}" ;;
  *) printf 'unexpected fake git command: %s\\n' "$*" >&2; exit 9 ;;
esac
`);
  await writeFile(docker, `#!/bin/sh
set -eu
test "$1" = image
test "$2" = inspect
if [ -n "\${FAKE_DOCKER_ID_OVERRIDE:-}" ]; then
  printf '%s\\n' "$FAKE_DOCKER_ID_OVERRIDE"
else
  eval "reference=\\\${$#}"
  case "$reference" in
    sha256:*) printf '%s\\n' "$reference" ;;
    *) printf '%s\\n' "\${FAKE_DOCKER_DEFAULT_ID}" ;;
  esac
fi
`);
  await writeFile(capture, `#!/bin/sh
set -eu
printf '%s\\n' \\
  "$CLIMBING_INGEST_API_IMAGE" \\
  "$CLIMBING_INGEST_WEB_IMAGE" \\
  "$CLIMBING_INGEST_WORKER_IMAGE" \\
  "$CLIMBING_INGEST_WEB_CAPTURE_IMAGE" \\
  "$CLIMBING_INGEST_AUTOMATION_IMAGE" \\
  "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256"
`);
  await Promise.all([git, docker, capture].map((file) => chmod(file, 0o755)));
  return {
    root,
    manifest: path.join(root, "release-images.json"),
    env: {
      ...process.env,
      PATH: `${bin}:${process.env.PATH}`,
      FAKE_GIT_HEAD: sourceCommit,
      FAKE_DOCKER_DEFAULT_ID: imageId
    }
  };
}

function invoke(testFixture, args, env = {}) {
  return spawnSync("python3", [tool, ...args], {
    cwd: testFixture.root,
    encoding: "utf8",
    env: { ...testFixture.env, ...env }
  });
}

function recordArgs(testFixture, mode, reference) {
  const args = [
    "record",
    "--mode", mode,
    "--repo-root", testFixture.root,
    "--output", testFixture.manifest
  ];
  for (const component of components) args.push(`--${component}-ref`, reference);
  return args;
}

test("records canonical exact local images and injects only the verified refs", async (t) => {
  const f = await fixture();
  t.after(() => rm(f.root, { recursive: true, force: true }));

  const recorded = invoke(f, recordArgs(f, "local-rehearsal", imageId));
  assert.equal(recorded.status, 0, recorded.stderr);
  const manifest = JSON.parse(await readFile(f.manifest, "utf8"));
  assert.equal(manifest.schemaVersion, 1);
  assert.equal(manifest.mode, "local-rehearsal");
  assert.equal(manifest.sourceCommit, sourceCommit);
  assert.match(manifest.integrity.payloadSha256, /^sha256:[0-9a-f]{64}$/u);
  assert.equal((await stat(f.manifest)).mode & 0o777, 0o600);
  assert.deepEqual(Object.keys(manifest.images).sort(), ["api", "automation", "web", "webCapture", "worker"]);
  for (const entry of Object.values(manifest.images)) {
    assert.equal(entry.configuredRef, imageId);
    assert.equal(entry.imageId, imageId);
  }

  const verified = invoke(f, [
    "verify", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root
  ]);
  assert.equal(verified.status, 0, verified.stderr);
  assert.equal(JSON.parse(verified.stdout).sourceCommit, sourceCommit);

  const dirty = invoke(f, [
    "verify", "--manifest", f.manifest, "--repo-root", f.root
  ], { FAKE_GIT_STATUS: " M tracked-source.py" });
  assert.notEqual(dirty.status, 0);
  assert.match(dirty.stderr, /source checkout is dirty/iu);

  const movedHead = invoke(f, [
    "verify", "--manifest", f.manifest, "--repo-root", f.root
  ], { FAKE_GIT_HEAD: "e".repeat(40) });
  assert.notEqual(movedHead.status, 0);
  assert.match(movedHead.stderr, /manifest records/iu);

  const launched = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "capture-release-env"
  ], {
    CLIMBING_INGEST_API_IMAGE: "mutable:override",
    CLIMBING_INGEST_WEB_IMAGE: "mutable:override"
  });
  assert.equal(launched.status, 0, launched.stderr);
  const lines = launched.stdout.trim().split("\n");
  assert.deepEqual(lines.slice(0, 5), Array(5).fill(imageId));
  assert.match(lines[5], /^sha256:[0-9a-f]{64}$/u);
});

test("fails closed for tampering, mutable refs, changed image resolution, and unsafe compose", async (t) => {
  const f = await fixture();
  t.after(() => rm(f.root, { recursive: true, force: true }));

  const rejectedProduction = invoke(f, recordArgs(f, "production", imageId));
  assert.notEqual(rejectedProduction.status, 0);
  assert.match(rejectedProduction.stderr, /registry\/repository@sha256/u);

  const recorded = invoke(f, recordArgs(f, "local-rehearsal", imageId));
  assert.equal(recorded.status, 0, recorded.stderr);

  const changedImage = invoke(f, [
    "verify", "--manifest", f.manifest, "--repo-root", f.root
  ], { FAKE_DOCKER_ID_OVERRIDE: otherImageId });
  assert.notEqual(changedImage.status, 0);
  assert.match(changedImage.stderr, /Local image mismatch/u);

  const unsafeCompose = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--build"
  ]);
  assert.notEqual(unsafeCompose.status, 0);
  assert.match(unsafeCompose.stderr, /must never use --build/u);

  const manifest = JSON.parse(await readFile(f.manifest, "utf8"));
  manifest.images.api.imageId = otherImageId;
  await writeFile(f.manifest, `${JSON.stringify(manifest, null, 2)}\n`);
  const tampered = invoke(f, ["verify", "--manifest", f.manifest, "--repo-root", f.root]);
  assert.notEqual(tampered.status, 0);
  assert.match(tampered.stderr, /integrity mismatch/u);
});

test("production manifests accept registry digests and bind them to local image IDs", async (t) => {
  const f = await fixture();
  t.after(() => rm(f.root, { recursive: true, force: true }));
  const digestRef = `registry.example.test/topomare/climbing-ingest@sha256:${"d".repeat(64)}`;

  const recorded = invoke(f, recordArgs(f, "production", digestRef));
  assert.equal(recorded.status, 0, recorded.stderr);
  const detachedDigest = JSON.parse(recorded.stdout).manifestSha256;
  const manifest = JSON.parse(await readFile(f.manifest, "utf8"));
  assert.equal(manifest.images.api.configuredRef, digestRef);
  assert.equal(manifest.images.api.imageId, imageId);

  const missingDetachedDigest = invoke(f, [
    "verify", "--manifest", f.manifest, "--mode", "production", "--repo-root", f.root
  ]);
  assert.notEqual(missingDetachedDigest.status, 0);
  assert.match(missingDetachedDigest.stderr, /requires the detached/iu);

  const verified = invoke(f, [
    "verify", "--manifest", f.manifest, "--manifest-sha256", detachedDigest,
    "--mode", "production", "--repo-root", f.root
  ]);
  assert.equal(verified.status, 0, verified.stderr);

  const wrongMode = invoke(f, [
    "verify", "--manifest", f.manifest, "--manifest-sha256", detachedDigest,
    "--mode", "local-rehearsal", "--repo-root", f.root
  ]);
  assert.notEqual(wrongMode.status, 0);
  assert.match(wrongMode.stderr, /but 'local-rehearsal' was required/u);
});

test("auto-patch deployment is manifest-gated and cannot build or pull at cutover", async () => {
  const [pythonDeployer, shellDeployer, compose] = await Promise.all([
    readFile(path.join(repoRoot, "ops/auto-patch/deployer.py"), "utf8"),
    readFile(path.join(repoRoot, "ops/auto-patch/deploy-compose.sh"), "utf8"),
    readFile(path.join(repoRoot, "docker-compose.yml"), "utf8")
  ]);
  for (const deployer of [pythonDeployer, shellDeployer]) {
    assert.match(deployer, /ops\/release\/image_manifest\.py/u);
    assert.match(deployer, /--no-build/u);
    assert.match(deployer, /--pull["',\s]+never/u);
    assert.doesNotMatch(deployer, /(?:^|["'\s])--build(?:["'\s]|$)/u);
  }

  const serviceBlock = (name, nextName) => compose.slice(
    compose.indexOf(`  ${name}:`),
    nextName ? compose.indexOf(`\n  ${nextName}:`) : compose.length
  );
  const expectedMappings = [
    ["migrate", "api", "CLIMBING_INGEST_API_IMAGE"],
    ["api", "console", "CLIMBING_INGEST_API_IMAGE"],
    ["console", "web", "CLIMBING_INGEST_WEB_IMAGE"],
    ["web", "worker", "CLIMBING_INGEST_WEB_IMAGE"],
    ["worker", "web_capture", "CLIMBING_INGEST_WORKER_IMAGE"],
    ["web_capture", "auto_patch", "CLIMBING_INGEST_WEB_CAPTURE_IMAGE"],
    ["auto_patch", "codex_runtime_review", "CLIMBING_INGEST_AUTOMATION_IMAGE"],
    ["codex_runtime_review", "codex_candidate_review", "CLIMBING_INGEST_AUTOMATION_IMAGE"],
    ["codex_candidate_review", "tailscale", "CLIMBING_INGEST_AUTOMATION_IMAGE"]
  ];
  for (const [service, nextService, variable] of expectedMappings) {
    assert.ok(
      serviceBlock(service, nextService).includes("image: ${" + variable),
      `${service} must use ${variable}`
    );
  }
});
