import assert from "node:assert/strict";
import { chmod, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import test from "node:test";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const tool = path.join(repoRoot, "ops/development/local_image_manifest.py");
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
log_path = os.environ.get("FAKE_DOCKER_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(" ".join(arguments) + "\\n")
if arguments[:2] == ["image", "inspect"]:
    reference = arguments[-1]
    override = os.environ.get("FAKE_DOCKER_ID_OVERRIDE")
    print(override or (reference if reference.startswith("sha256:") else os.environ["FAKE_DOCKER_DEFAULT_ID"]))
    raise SystemExit(0)
if arguments[:2] == ["info", "--format"]:
    print(json.dumps(os.environ.get("FAKE_DOCKER_ENGINE_ID", "engine-test-1")))
    raise SystemExit(0)
legacy_enabled = os.environ.get("FAKE_LEGACY_TAILSCALE") == "1"
container_id = "1" * 64
api_container_id = "2" * 64
other_container_id = "3" * 64
legacy_volumes = {
    "tailscale-state": "climbing-guide-ingest_tailscale-state",
    "tailscale-status": "climbing-guide-ingest_tailscale-status",
}
if arguments[:3] == ["container", "ls", "--all"]:
    service_name = next(
        (value.rsplit("=", 1)[-1] for value in arguments if value.startswith("label=com.docker.compose.service=")),
        None,
    )
    selected = []
    if legacy_enabled and service_name in (None, "tailscale"):
        selected.append(container_id)
    if legacy_enabled and service_name in (None, "api"):
        selected.append(api_container_id)
    if service_name is None and os.environ.get("FAKE_OTHER_PROJECT_CONTAINER") == "1":
        selected.append(other_container_id)
    print("\\n".join(selected))
    raise SystemExit(0)
if arguments[:2] == ["container", "inspect"]:
    inspected = []
    for inspected_id in arguments[2:]:
        service = (
            "api"
            if inspected_id == api_container_id
            else "worker"
            if inspected_id == other_container_id
            else "tailscale"
        )
        if os.environ.get("FAKE_LEGACY_LABEL_MISMATCH") == service:
            service = "wrong-service"
        mounts = []
        if inspected_id == api_container_id:
            mounts.append({
                "Type": "volume",
                "Name": legacy_volumes["tailscale-status"],
            })
        if inspected_id == container_id:
            mounts.extend({"Type": "volume", "Name": name} for name in legacy_volumes.values())
        inspected.append({
            "Id": inspected_id,
            "State": {
                "Running": os.environ.get("FAKE_RUNNING_SERVICE") == service,
            },
            "Config": {"Labels": {
                "com.docker.compose.project": "climbing-guide-ingest",
                "com.docker.compose.service": service,
            }},
            "Mounts": mounts,
        })
    print(json.dumps(inspected))
    raise SystemExit(0)
if arguments[:2] == ["container", "rm"]:
    if os.environ.get("FAKE_LEGACY_REMOVE_FAILURE") == "container":
        raise SystemExit("simulated retired container removal failure")
    raise SystemExit(0)
if arguments[:3] == ["volume", "ls", "--quiet"]:
    logical_name = next(
        (value.rsplit("=", 1)[-1] for value in arguments if value.startswith("label=com.docker.compose.volume=")),
        None,
    )
    if legacy_enabled and logical_name in legacy_volumes:
        print(legacy_volumes[logical_name])
    raise SystemExit(0)
if arguments[:2] == ["volume", "inspect"]:
    inspected = []
    for name in arguments[2:]:
        logical_name = next(key for key, value in legacy_volumes.items() if value == name)
        label_name = (
            "wrong-volume"
            if os.environ.get("FAKE_LEGACY_LABEL_MISMATCH") == logical_name
            else logical_name
        )
        inspected.append({
            "Name": name,
            "Labels": {
                "com.docker.compose.project": "climbing-guide-ingest",
                "com.docker.compose.volume": label_name,
            },
        })
    print(json.dumps(inspected))
    raise SystemExit(0)
if arguments[:2] == ["volume", "rm"]:
    if os.environ.get("FAKE_LEGACY_REMOVE_FAILURE") in arguments[2:]:
        raise SystemExit("simulated retired volume removal failure")
    raise SystemExit(0)
if arguments[:1] != ["compose"]:
    raise SystemExit("unexpected fake docker command: " + " ".join(arguments))
expected_prefix = [
    "compose",
    "--file",
    os.path.join(os.getcwd(), "compose.development.yaml"),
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
    }
    print(json.dumps({"services": {name: {"image": image} for name, image in images.items()}}))
    raise SystemExit(0)
if "up" in arguments:
    if "--remove-orphans" not in arguments:
        raise SystemExit("release Compose up omitted --remove-orphans")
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
  await writeFile(path.join(root, "compose.development.yaml"), "services: {}\n");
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
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans"
  ], {
    CLIMBING_INGEST_API_IMAGE: "mutable:override",
    CLIMBING_INGEST_WEB_IMAGE: "mutable:override"
  });
  assert.equal(launched.status, 0, launched.stderr);
  const lines = launched.stdout.trim().split("\n");
  assert.deepEqual(lines.slice(0, 5), Array(5).fill(imageId));
  assert.match(lines[5], /^sha256:[0-9a-f]{64}$/u);
});

test("release run retires only label-verified legacy Tailscale resources before orphan-safe up", async (t) => {
  const f = await fixture();
  t.after(() => rm(f.root, { recursive: true, force: true }));
  const dockerLog = path.join(f.root, "docker.log");

  const recorded = invoke(f, recordArgs(f, "local-rehearsal", imageId));
  assert.equal(recorded.status, 0, recorded.stderr);
  await writeFile(dockerLog, "");

  const launched = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans", "worker"
  ], {
    FAKE_DOCKER_LOG: dockerLog,
    FAKE_LEGACY_TAILSCALE: "1"
  });
  assert.equal(launched.status, 0, launched.stderr);
  assert.match(
    launched.stderr,
    /Retired legacy Tailscale resources: 1 sidecar container\(s\), 1 API mount-holder\(s\), 2 volume\(s\)\./u
  );

  const commands = (await readFile(dockerLog, "utf8")).trim().split("\n");
  const indexOfPrefix = (prefix) => commands.findIndex((command) => command.startsWith(prefix));
  const tailscaleDiscovery = commands.findIndex((command) => (
    command.startsWith("container ls --all --quiet --no-trunc")
    && command.includes("label=com.docker.compose.service=tailscale")
  ));
  const tailscaleInspection = commands.indexOf(`container inspect ${"1".repeat(64)}`);
  const stateDiscovery = commands.findIndex((command) => (
    command.startsWith("volume ls --quiet")
    && command.includes("label=com.docker.compose.volume=tailscale-state")
  ));
  const statusDiscovery = commands.findIndex((command) => (
    command.startsWith("volume ls --quiet")
    && command.includes("label=com.docker.compose.volume=tailscale-status")
  ));
  const apiDiscovery = commands.findIndex((command) => (
    command.startsWith("container ls --all --quiet --no-trunc")
    && command.includes("label=com.docker.compose.service=api")
  ));
  const apiInspection = commands.indexOf(`container inspect ${"2".repeat(64)}`);
  const containerRemoval = indexOfPrefix("container rm --force ");
  const stateRemoval = commands.indexOf("volume rm climbing-guide-ingest_tailscale-state");
  const statusRemoval = commands.indexOf("volume rm climbing-guide-ingest_tailscale-status");
  const composeUp = commands.findIndex((command) => command.includes(" up -d --no-build --pull never"));

  for (const index of [
    tailscaleDiscovery,
    tailscaleInspection,
    stateDiscovery,
    statusDiscovery,
    apiDiscovery,
    apiInspection,
    containerRemoval,
    stateRemoval,
    statusRemoval,
    composeUp
  ]) {
    assert.ok(index >= 0, commands.join("\n"));
  }
  assert.ok(tailscaleDiscovery < tailscaleInspection);
  assert.ok(tailscaleInspection < stateDiscovery);
  assert.ok(stateDiscovery < statusDiscovery);
  assert.ok(statusDiscovery < apiDiscovery);
  assert.ok(apiDiscovery < apiInspection);
  assert.ok(apiInspection < containerRemoval, "every target must be inspected before mutation");
  assert.match(commands[containerRemoval], new RegExp(`${"1".repeat(64)} ${"2".repeat(64)}$`, "u"));
  assert.ok(containerRemoval < stateRemoval);
  assert.ok(stateRemoval < statusRemoval);
  assert.ok(statusRemoval < composeUp);
  assert.match(commands[composeUp], /--remove-orphans/u);
  assert.match(commands[composeUp], /--remove-orphans worker api$/u);
  for (const command of commands.filter((value) => (
    value.startsWith("container ls ") || value.startsWith("volume ls ")
  ))) {
    assert.match(
      command,
      /label=com\.docker\.compose\.project=climbing-guide-ingest/u,
      "retirement discovery must never cross into the WABP Compose project"
    );
  }
  assert.ok(!commands.some((command) => /whatsapp|wabp/iu.test(command)));
});

test("release run fails before mutation when a retired Tailscale label is unexpected", async (t) => {
  const f = await fixture();
  t.after(() => rm(f.root, { recursive: true, force: true }));
  const dockerLog = path.join(f.root, "docker.log");

  const recorded = invoke(f, recordArgs(f, "local-rehearsal", imageId));
  assert.equal(recorded.status, 0, recorded.stderr);
  await writeFile(dockerLog, "");

  const rejected = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans"
  ], {
    FAKE_DOCKER_LOG: dockerLog,
    FAKE_LEGACY_TAILSCALE: "1",
    FAKE_LEGACY_LABEL_MISMATCH: "tailscale-status"
  });
  assert.notEqual(rejected.status, 0);
  assert.match(rejected.stderr, /exact retired tailscale-status Compose labels/iu);

  const commands = (await readFile(dockerLog, "utf8")).trim().split("\n");
  assert.ok(commands.some((command) => command.startsWith("volume inspect ")));
  assert.ok(!commands.some((command) => command.startsWith("container rm ")));
  assert.ok(!commands.some((command) => command.startsWith("volume rm ")));
  assert.ok(!commands.some((command) => command.includes(" up -d ")));
});

test("standalone Tailscale cleanup writes a private read-only plan without mutation", async (t) => {
  const f = await fixture();
  const evidenceRoot = await mkdtemp(path.join(tmpdir(), "climbing-tailscale-cleanup-evidence-"));
  t.after(() => Promise.all([
    rm(f.root, { recursive: true, force: true }),
    rm(evidenceRoot, { recursive: true, force: true })
  ]));
  const planPath = path.join(evidenceRoot, "retire-legacy-tailscale-plan.json");
  const dockerLog = path.join(f.root, "docker.log");
  await writeFile(dockerLog, "");

  const planned = invoke(f, [
    "retire-legacy-tailscale-plan",
    "--repo-root", f.root,
    "--output", planPath
  ], {
    FAKE_DOCKER_LOG: dockerLog,
    FAKE_LEGACY_TAILSCALE: "1"
  });
  assert.equal(planned.status, 0, planned.stderr);
  const summary = JSON.parse(planned.stdout);
  assert.equal(summary.action, "retire-climbing-ingest-legacy-tailscale");
  assert.match(summary.planSha256, /^sha256:[0-9a-f]{64}$/u);
  assert.deepEqual(summary.targetCounts, { containers: 2, volumes: 2 });
  assert.equal((await stat(planPath)).mode & 0o777, 0o600);

  const plan = JSON.parse(await readFile(planPath, "utf8"));
  assert.equal(plan.formatVersion, 1);
  assert.equal(plan.sourceCommit, sourceCommit);
  assert.equal(plan.dockerEngineId, "engine-test-1");
  assert.deepEqual(plan.targets.containers, [
    { id: "1".repeat(64), role: "retired-tailscale-sidecar", service: "tailscale" },
    { id: "2".repeat(64), role: "legacy-api-status-volume-holder", service: "api" }
  ]);
  assert.deepEqual(plan.targets.volumes, [
    { logicalName: "tailscale-state", name: "climbing-guide-ingest_tailscale-state" },
    { logicalName: "tailscale-status", name: "climbing-guide-ingest_tailscale-status" }
  ]);
  assert.match(plan.integrity.payloadSha256, /^sha256:[0-9a-f]{64}$/u);

  const commands = (await readFile(dockerLog, "utf8")).trim().split("\n");
  assert.ok(commands.includes("info --format {{json .ID}}"));
  assert.ok(commands.some((command) => (
    command.startsWith("container ls --all --quiet --no-trunc")
    && command.includes("label=com.docker.compose.project=climbing-guide-ingest")
  )));
  assert.ok(!commands.some((command) => command.startsWith("container rm ")));
  assert.ok(!commands.some((command) => command.startsWith("volume rm ")));
  assert.ok(!commands.some((command) => command.startsWith("image ")));
  assert.ok(!commands.some((command) => command.startsWith("compose ")));

  const overwrite = invoke(f, [
    "retire-legacy-tailscale-plan",
    "--repo-root", f.root,
    "--output", planPath
  ], { FAKE_LEGACY_TAILSCALE: "1" });
  assert.notEqual(overwrite.status, 0);
  assert.match(overwrite.stderr, /Refusing to overwrite/iu);

  const inCheckout = invoke(f, [
    "retire-legacy-tailscale-plan",
    "--repo-root", f.root,
    "--output", path.join(f.root, "forbidden-plan.json")
  ], { FAKE_LEGACY_TAILSCALE: "1" });
  assert.notEqual(inCheckout.status, 0);
  assert.match(inCheckout.stderr, /outside the mutable source checkout/iu);

  const dirtyPlanPath = path.join(evidenceRoot, "dirty-plan.json");
  await writeFile(dockerLog, "");
  const dirty = invoke(f, [
    "retire-legacy-tailscale-plan",
    "--repo-root", f.root,
    "--output", dirtyPlanPath
  ], {
    FAKE_DOCKER_LOG: dockerLog,
    FAKE_GIT_STATUS: " M reviewed-source.py",
    FAKE_LEGACY_TAILSCALE: "1"
  });
  assert.notEqual(dirty.status, 0);
  assert.match(dirty.stderr, /source checkout is dirty/iu);
  assert.equal(await readFile(dockerLog, "utf8"), "");
  await assert.rejects(stat(dirtyPlanPath), /ENOENT/u);
});

test("standalone Tailscale cleanup applies only an unchanged hash-bound stopped plan", async (t) => {
  const f = await fixture();
  const evidenceRoot = await mkdtemp(path.join(tmpdir(), "climbing-tailscale-cleanup-evidence-"));
  t.after(() => Promise.all([
    rm(f.root, { recursive: true, force: true }),
    rm(evidenceRoot, { recursive: true, force: true })
  ]));
  const planPath = path.join(evidenceRoot, "retire-legacy-tailscale-plan.json");
  const dockerLog = path.join(f.root, "docker.log");
  const planned = invoke(f, [
    "retire-legacy-tailscale-plan",
    "--repo-root", f.root,
    "--output", planPath
  ], { FAKE_LEGACY_TAILSCALE: "1" });
  assert.equal(planned.status, 0, planned.stderr);
  const planSha256 = JSON.parse(planned.stdout).planSha256;

  await writeFile(dockerLog, "");
  const wrongSentinel = invoke(f, [
    "retire-legacy-tailscale-apply",
    "--repo-root", f.root,
    "--plan", planPath,
    "--plan-sha256", planSha256,
    "--confirm", "yes"
  ], { FAKE_DOCKER_LOG: dockerLog, FAKE_LEGACY_TAILSCALE: "1" });
  assert.notEqual(wrongSentinel.status, 0);
  assert.match(wrongSentinel.stderr, /exact --confirm sentinel/iu);
  assert.equal(await readFile(dockerLog, "utf8"), "");

  const wrongDigest = invoke(f, [
    "retire-legacy-tailscale-apply",
    "--repo-root", f.root,
    "--plan", planPath,
    "--plan-sha256", `sha256:${"f".repeat(64)}`,
    "--confirm", "RETIRE_STOPPED_CLIMBING_INGEST_LEGACY_TAILSCALE"
  ], { FAKE_DOCKER_LOG: dockerLog, FAKE_LEGACY_TAILSCALE: "1" });
  assert.notEqual(wrongDigest.status, 0);
  assert.match(wrongDigest.stderr, /detached digest mismatch/iu);
  assert.equal(await readFile(dockerLog, "utf8"), "");

  const changedEngine = invoke(f, [
    "retire-legacy-tailscale-apply",
    "--repo-root", f.root,
    "--plan", planPath,
    "--plan-sha256", planSha256,
    "--confirm", "RETIRE_STOPPED_CLIMBING_INGEST_LEGACY_TAILSCALE"
  ], {
    FAKE_DOCKER_LOG: dockerLog,
    FAKE_DOCKER_ENGINE_ID: "engine-test-2",
    FAKE_LEGACY_TAILSCALE: "1"
  });
  assert.notEqual(changedEngine.status, 0);
  assert.match(changedEngine.stderr, /Docker engine changed/iu);
  let commands = (await readFile(dockerLog, "utf8")).trim().split("\n");
  assert.ok(!commands.some((command) => command.startsWith("container rm ")));
  assert.ok(!commands.some((command) => command.startsWith("volume rm ")));

  await writeFile(dockerLog, "");
  const applied = invoke(f, [
    "retire-legacy-tailscale-apply",
    "--repo-root", f.root,
    "--plan", planPath,
    "--plan-sha256", planSha256,
    "--confirm", "RETIRE_STOPPED_CLIMBING_INGEST_LEGACY_TAILSCALE"
  ], { FAKE_DOCKER_LOG: dockerLog, FAKE_LEGACY_TAILSCALE: "1" });
  assert.equal(applied.status, 0, applied.stderr);
  const receipt = JSON.parse(applied.stdout);
  assert.equal(receipt.result, "retired");
  assert.deepEqual(receipt.retiredCounts, { containers: 2, volumes: 2 });

  commands = (await readFile(dockerLog, "utf8")).trim().split("\n");
  const containerRemoval = commands.indexOf(`container rm ${"1".repeat(64)} ${"2".repeat(64)}`);
  const stateRemoval = commands.indexOf("volume rm climbing-guide-ingest_tailscale-state");
  const statusRemoval = commands.indexOf("volume rm climbing-guide-ingest_tailscale-status");
  assert.ok(containerRemoval >= 0, commands.join("\n"));
  assert.ok(stateRemoval > containerRemoval, commands.join("\n"));
  assert.ok(statusRemoval > stateRemoval, commands.join("\n"));
  assert.ok(!commands.some((command) => command.startsWith("container rm --force")));
  assert.ok(!commands.some((command) => command.includes("db-data")));
  assert.ok(!commands.some((command) => /whatsapp|wabp/iu.test(command)));
  assert.ok(!commands.some((command) => command.startsWith("image ")));
  assert.ok(!commands.some((command) => command.startsWith("compose ")));
});

test("standalone Tailscale cleanup refuses running project containers before mutation", async (t) => {
  const f = await fixture();
  const evidenceRoot = await mkdtemp(path.join(tmpdir(), "climbing-tailscale-cleanup-evidence-"));
  t.after(() => Promise.all([
    rm(f.root, { recursive: true, force: true }),
    rm(evidenceRoot, { recursive: true, force: true })
  ]));
  const planPath = path.join(evidenceRoot, "retire-legacy-tailscale-plan.json");
  const dockerLog = path.join(f.root, "docker.log");
  await writeFile(dockerLog, "");

  const rejected = invoke(f, [
    "retire-legacy-tailscale-plan",
    "--repo-root", f.root,
    "--output", planPath
  ], {
    FAKE_DOCKER_LOG: dockerLog,
    FAKE_LEGACY_TAILSCALE: "1",
    FAKE_OTHER_PROJECT_CONTAINER: "1",
    FAKE_RUNNING_SERVICE: "worker"
  });
  assert.notEqual(rejected.status, 0);
  assert.match(rejected.stderr, /every climbing-guide-ingest container to remain stopped/iu);
  const commands = (await readFile(dockerLog, "utf8")).trim().split("\n");
  assert.ok(!commands.some((command) => command.startsWith("container rm ")));
  assert.ok(!commands.some((command) => command.startsWith("volume rm ")));
  await assert.rejects(stat(planPath), /ENOENT/u);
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
  assert.match(unsafeCompose.stderr, /exact 'up -d --no-build --pull never --remove-orphans'/u);

  for (const command of [
    ["sh", "-c", "docker compose up -d --no-build --pull never"],
    ["docker", "compose", "-f", "/tmp/other.yml", "up", "-d", "--no-build", "--pull", "never"],
    ["docker", "compose", "up", "-d", "--no-build", "--pull", "never"],
    ["docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans", "unknown_service"],
    ["docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans", "--pull", "always"]
  ]) {
    const rejected = invoke(f, [
      "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
      "--", ...command
    ]);
    assert.notEqual(rejected.status, 0, command.join(" "));
  }

  const composeEnvironmentOverride = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans"
  ], { COMPOSE_FILE: "/tmp/other.yml" });
  assert.notEqual(composeEnvironmentOverride.status, 0);
  assert.match(composeEnvironmentOverride.stderr, /COMPOSE_FILE/u);

  await writeFile(path.join(f.root, ".env"), "COMPOSE_FILE=/tmp/other.yml\n");
  const dotenvOverride = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans"
  ]);
  assert.notEqual(dotenvOverride.status, 0);
  assert.match(dotenvOverride.stderr, /\.env may not define COMPOSE_/u);
  await rm(path.join(f.root, ".env"));

  const renderMismatch = invoke(f, [
    "run", "--manifest", f.manifest, "--mode", "local-rehearsal", "--repo-root", f.root,
    "--", "docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--remove-orphans"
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
    readFile(path.join(repoRoot, "compose.development.yaml"), "utf8")
  ]);
  for (const deployer of [pythonDeployer, shellDeployer]) {
    assert.match(deployer, /ops\/release\/image_manifest\.py/u);
    assert.match(deployer, /--no-build/u);
    assert.match(deployer, /--pull["',\s]+never/u);
    assert.match(deployer, /--remove-orphans/u);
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
    ["codex_candidate_review", undefined, "CLIMBING_INGEST_AUTOMATION_IMAGE"]
  ];
  for (const [service, nextService, variable] of expectedMappings) {
    assert.ok(
      serviceBlock(service, nextService).includes("image: ${" + variable),
      `${service} must use ${variable}`
    );
  }
});
