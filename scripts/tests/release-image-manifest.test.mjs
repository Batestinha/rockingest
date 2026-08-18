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
  await writeFile(git, `#!/bin/sh
set -eu
case "$1" in
  rev-parse) printf '%s\\n' "\${FAKE_GIT_HEAD}" ;;
  status) printf '%s' "\${FAKE_GIT_STATUS:-}" ;;
  *) printf 'unexpected fake git command: %s\\n' "$*" >&2; exit 9 ;;
esac
`);
  await writeFile(docker, `#!/usr/bin/env python3
import json
import os
import sys

arguments = sys.argv[1:]
if arguments[:2] == ["image", "inspect"]:
    reference = arguments[-1]
    override = os.environ.get("FAKE_DOCKER_ID_OVERRIDE")
    print(override or (reference if reference.startswith("sha256:") else os.environ["FAKE_DOCKER_DEFAULT_ID"]))
    raise SystemExit(0)
if arguments[:1] != ["compose"]:
    raise SystemExit("unexpected fake docker command: " + " ".join(arguments))
expected_prefix = [
    "compose",
    "--file",
    os.path.join(os.getcwd(), "docker-compose.yml"),
    "--project-name",
    "climbing-guide-ingest",
]
if arguments[:len(expected_prefix)] != expected_prefix:
    raise SystemExit("compose did not use the canonical file/project: " + " ".join(arguments))
if "config" in arguments:
    api = os.environ.get("FAKE_COMPOSE_API_IMAGE", os.environ["CLIMBING_INGEST_API_IMAGE"])
    web = os.environ["CLIMBING_INGEST_WEB_IMAGE"]
    worker = os.environ["CLIMBING_INGEST_WORKER_IMAGE"]
    capture = os.environ["CLIMBING_INGEST_WEB_CAPTURE_IMAGE"]
    automation = os.environ["CLIMBING_INGEST_AUTOMATION_IMAGE"]
    images = {
        "db": "postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5",
        "migrate": api,
        "api": api,
        "console": web,
        "web": web,
        "worker": worker,
        "web_capture": capture,
        "auto_patch": automation,
        "codex_runtime_review": automation,
        "codex_candidate_review": automation,
        "tailscale": "tailscale/tailscale@sha256:25cde9ad76020b0e29229136d0c38b5962e9a0e1774ffac9b0df68e4a37d6cf0",
    }
    print(json.dumps({"services": {name: {"image": image} for name, image in images.items()}}))
    raise SystemExit(0)
if "up" in arguments:
    for name in (
        "CLIMBING_INGEST_API_IMAGE",
        "CLIMBING_INGEST_WEB_IMAGE",
        "CLIMBING_INGEST_WORKER_IMAGE",
        "CLIMBING_INGEST_WEB_CAPTURE_IMAGE",
        "CLIMBING_INGEST_AUTOMATION_IMAGE",
        "CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256",
    ):
        print(os.environ[name])
    raise SystemExit(0)
raise SystemExit("unexpected fake compose command: " + " ".join(arguments))
`);
  await writeFile(path.join(root, "docker-compose.yml"), "services: {}\n");
  await Promise.all([git, docker].map((file) => chmod(file, 0o755)));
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
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never"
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
  assert.match(unsafeCompose.stderr, /exact 'up -d --no-build --pull never'/u);

  for (const command of [
    ["sh", "-c", "docker compose up -d --no-build --pull never"],
    ["docker", "compose", "-f", "/tmp/other.yml", "up", "-d", "--no-build", "--pull", "never"],
    ["docker", "compose", "up", "-d", "--no-build", "--pull", "never", "unknown_service"],
    ["docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--pull", "always"]
  ]) {
    const rejected = invoke(f, [
      "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
      "--", ...command
    ]);
    assert.notEqual(rejected.status, 0, command.join(" "));
  }

  const composeEnvironmentOverride = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never"
  ], { COMPOSE_FILE: "/tmp/other.yml" });
  assert.notEqual(composeEnvironmentOverride.status, 0);
  assert.match(composeEnvironmentOverride.stderr, /COMPOSE_FILE/u);

  await writeFile(path.join(f.root, ".env"), "COMPOSE_FILE=/tmp/other.yml\n");
  const dotenvOverride = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never"
  ]);
  assert.notEqual(dotenvOverride.status, 0);
  assert.match(dotenvOverride.stderr, /\.env may not define COMPOSE_/u);
  await rm(path.join(f.root, ".env"));

  const renderMismatch = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never"
  ], { FAKE_COMPOSE_API_IMAGE: otherImageId });
  assert.notEqual(renderMismatch.status, 0);
  assert.match(renderMismatch.stderr, /Rendered Compose image for migrate/u);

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
