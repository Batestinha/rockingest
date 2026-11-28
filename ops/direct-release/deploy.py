#!/usr/bin/env python3
"""Build only selected Rockingest images and resume a direct host deployment.

The image store and per-commit source directory are checkpoints. A failed
activation never deletes images or repeats completed builds.
"""

import argparse
import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


BASE = Path("/opt/topomare/rockingest")
RELEASES = BASE / "releases"
CURRENT = BASE / "direct-current"
BUNDLES = BASE / "source-bundles"
BUNDLE_LINK = BASE / "source.bundle"
PARSER_CONFIG = Path("/etc/topomare/rockingest/engine-parser-production.json")
ENV_STORE = Path("/etc/topomare/rockingest/direct-releases/current.env")
RUNTIME_ENV = Path("/etc/topomare/rockingest/runtime.env")
SECURITY_COMPOSE = Path("/etc/topomare/rockingest/compose.security.yaml")
AGENT_SANDBOX_COMPOSE = CURRENT / "ops/production/compose.agent-sandbox.yaml"
STATE = Path("/var/lib/topomare/rockingest/direct-release")
DATABASE_BACKUPS = Path("/srv/topomare-data/rockingest-migration-backups")
INPUTS = Path("/srv/topomare-data/rockingest-build-inputs")
DROPIN = Path("/etc/systemd/system/topomare-rockingest.service.d/direct.conf")
# Platform host tool (topomare-platform #70): the unit's stops skip while dockerd is down, so a
# stop does not wait on docker.socket for a docker start that systemd orders after it.
STOP_GUARD = Path("/usr/local/libexec/topomare-host-portability/engine-stop-guard.sh")
LOCK = Path("/run/lock/rockingest-direct-release.lock")

ROLES = {
    "database": ("ROCKINGEST_DATABASE_IMAGE", "ops/images/Dockerfile.database"),
    "archive": ("ROCKINGEST_ARCHIVE_API_IMAGE", "apps/api/Dockerfile"),
    "api": ("ROCKINGEST_API_IMAGE", "apps/api/Dockerfile"),
    "web": ("ROCKINGEST_WEB_IMAGE", "apps/web/Dockerfile"),
    "engine": ("ROCKINGEST_ENGINE_IMAGE", "ops/engine/Dockerfile.source"),
    "gateway": ("ROCKINGEST_GATEWAY_IMAGE", "ops/images/Dockerfile.gateway"),
    "ingestion": ("ROCKINGEST_INGESTION_IMAGE", "workers/ingestion/Dockerfile"),
    "web-capture": ("ROCKINGEST_WEB_CAPTURE_IMAGE", "workers/web_capture/Dockerfile"),
    "automation": ("ROCKINGEST_AUTOMATION_IMAGE", "workers/auto_patch/Dockerfile"),
}

ENGINE_SERVICE_IMAGES = {
    "database": "ROCKINGEST_DATABASE_IMAGE",
    "engine": "ROCKINGEST_ENGINE_IMAGE",
    "inference-a": "ROCKINGEST_ENGINE_IMAGE",
    "inference-b": "ROCKINGEST_ENGINE_IMAGE",
    "archive": "ROCKINGEST_ARCHIVE_API_IMAGE",
    "api": "ROCKINGEST_API_IMAGE",
    "web": "ROCKINGEST_WEB_IMAGE",
    "gateway": "ROCKINGEST_GATEWAY_IMAGE",
}


def run(*args, cwd=None, capture=False, timeout=None):
    result = subprocess.run(args, cwd=cwd, text=True, check=True,
                            stdout=subprocess.PIPE if capture else None, timeout=timeout)
    return result.stdout.strip() if capture else None


def atomic_text(target, content, mode=0o600):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_link(target, destination):
    temp = target.with_name(f".{target.name}.{os.getpid()}")
    temp.symlink_to(destination)
    os.replace(temp, target)


def file_sha256(filename):
    with filename.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(source, *args):
    return run("git", "-C", str(source), *args, capture=True)


def source_identity(source):
    if git(source, "status", "--porcelain"):
        raise RuntimeError("source worktree has uncommitted files")
    commit = git(source, "rev-parse", "HEAD")
    tree = git(source, "rev-parse", "HEAD^{tree}")
    if git(source, "rev-parse", "refs/heads/main") != commit:
        raise RuntimeError("source must be the checked-out main commit")
    if not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (commit, tree)):
        raise RuntimeError("invalid source identity")
    return commit, tree


def stage_source(source, commit, tree, source_ref="refs/heads/main"):
    destination = RELEASES / commit
    if not destination.exists():
        RELEASES.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{commit}.", dir=RELEASES))
        try:
            exporter = subprocess.Popen(["git", "-C", str(source), "archive", commit],
                                        stdout=subprocess.PIPE)
            extractor = subprocess.run(["tar", "-x", "--no-same-owner", "-C", str(temporary)],
                                       stdin=exporter.stdout, check=True)
            exporter.stdout.close()
            if exporter.wait() != 0 or extractor.returncode != 0:
                raise RuntimeError("source archive failed")
            atomic_text(temporary / ".direct-source.json",
                        json.dumps({"commit": commit, "tree": tree}) + "\n", 0o644)
            os.rename(temporary, destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    receipt = json.loads((destination / ".direct-source.json").read_text())
    if receipt != {"commit": commit, "tree": tree}:
        raise RuntimeError("staged source identity differs")
    bundle_dir = BUNDLES / commit
    bundle = bundle_dir / "source.bundle"
    if not bundle.exists():
        bundle_dir.mkdir(parents=True, exist_ok=True)
        temp = bundle_dir / f".source.{os.getpid()}.bundle"
        try:
            run("git", "-C", str(source), "bundle", "create", str(temp), source_ref)
            heads = run("git", "bundle", "list-heads", str(temp), capture=True)
            if f"{commit} {source_ref}" not in heads.splitlines():
                raise RuntimeError("source bundle has a different selected commit")
            os.replace(temp, bundle)
        finally:
            temp.unlink(missing_ok=True)
    return destination, bundle


def image_identity(reference):
    return json.loads(run("docker", "image", "inspect", reference, "--format", "{{json .}}",
                          capture=True))


def qualify_runtime_base(source, role, reference):
    if role not in ("automation", "database", "ingestion"):
        raise RuntimeError("runtime bases are supported only for automation, database and ingestion")
    inspected = image_identity(reference)
    revision = inspected.get("Config", {}).get("Labels", {}).get("org.opencontainers.image.revision", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or inspected.get("Os") != "linux" or inspected.get("Architecture") != "amd64":
        raise RuntimeError("runtime base lacks a qualified Linux amd64 source identity")
    inputs = [ROLES[role][1]]
    if role == "automation":
        inputs += ["package.json", "package-lock.json", "packages/core/package.json",
                   "apps/api/package.json", "apps/web/package.json", "apps/development-mobile/package.json",
                   "workers/ingestion/pyproject.toml", "workers/ingestion/requirements-torch-cpu.txt"]
    elif role == "ingestion":
        inputs += ["workers/ingestion/pyproject.toml", "workers/ingestion/requirements-torch-cpu.txt"]
    for filename in inputs:
        before = git(source, "show", f"{revision}:{filename}")
        after = git(source, "show", f"HEAD:{filename}")
        if filename.endswith("package.json"):
            before, after = json.loads(before), json.loads(after)
            before.pop("scripts", None)
            after.pop("scripts", None)
        if before != after:
            raise RuntimeError(f"runtime base dependency input changed: {filename}")
    return inspected["Id"], revision


def build_role(role, commit, source_dir, bundle, builder="default", *,
               runtime_base=None, source_checkout=None, scratch_root=None):
    _, dockerfile = ROLES[role]
    tag = f"rockingest-direct/{role}:{commit}"
    try:
        inspected = image_identity(tag)
    except subprocess.CalledProcessError:
        inspected = None
    if inspected is not None:
        if inspected.get("Config", {}).get("Labels", {}).get("org.opencontainers.image.revision") != commit:
            raise RuntimeError(f"existing image tag has the wrong source: {tag}")
        print(f"reuse completed build: {role} {inspected['Id']}", flush=True)
        return tag
    print(f"build once: {role} for {commit}", flush=True)
    command = ["docker", "buildx", "build", "--builder", builder, "--load",
        "--progress=plain", "--tag", tag,
        "--label", f"org.opencontainers.image.revision={commit}",
        "--build-context", f"rockingest-inputs={INPUTS}",
        "--build-context", f"rockingest-source={bundle.parent}"]
    if runtime_base:
        image_id, revision = qualify_runtime_base(source_checkout, role, runtime_base)
        if scratch_root is None or not scratch_root.is_absolute():
            raise RuntimeError("runtime base export requires an absolute --scratch-root")
        st = scratch_root.stat()
        if st.st_uid != 0 or st.st_mode & 0o077 or not scratch_root.is_dir():
            raise RuntimeError("scratch root must be a root-owned private directory")
        with tempfile.TemporaryDirectory(prefix=f"runtime-{role}-", dir=scratch_root) as temporary:
            print(f"temporary runtime export: {temporary} from {image_id}", flush=True)
            run("skopeo", "--tmpdir", temporary, "copy", f"docker-daemon:{image_id}", f"oci:{temporary}:runtime")
            run(*command, "--label", f"io.topomare.runtime-base={image_id}",
                "--label", f"io.topomare.runtime-base-revision={revision}",
                "--build-context", f"rockingest-runtime=oci-layout://{temporary}:runtime",
                "--file", f"ops/images/Dockerfile.{role}-code", ".", cwd=source_dir)
    else:
        run(*command, "--file", dockerfile, ".", cwd=source_dir)
    image_identity(tag)
    return tag


def read_env():
    result = {}
    for line in ENV_STORE.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise RuntimeError("invalid release environment")
        result[key] = value
    return result


def activity_compose_arguments():
    # Optional private telemetry; inputs remain owned by runtime configuration.
    values = {}
    for filename in (RUNTIME_ENV, ENV_STORE):
        if filename.exists():
            for line in filename.read_text().splitlines():
                key, separator, value = line.partition("=")
                if separator and key in ("TOPOMARE_ACTIVITY_PROVIDER_DIRECTORY", "TOPOMARE_ACTIVITY_NETWORK"):
                    values[key] = value
    if not values:
        return []
    if len(values) != 2 or not Path(values["TOPOMARE_ACTIVITY_PROVIDER_DIRECTORY"]).is_absolute() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", values["TOPOMARE_ACTIVITY_NETWORK"]):
        raise RuntimeError("activity_configuration_invalid")
    return ["--file", str(CURRENT / "ops/production/compose.activity.yaml")]


def engine_compose_arguments():
    # The engine cutover is already commissioned on this host. Keep validation
    # and health checks on that same service graph during ordinary releases.
    return ["--file", str(CURRENT / "ops/production/compose.engine.yaml")] if read_env().get("ROCKINGEST_ENGINE_IMAGE") else []


def compose(*args, capture=False, timeout=None):
    return run("docker", "compose", "--project-name", "rockingest",
               "--env-file", str(RUNTIME_ENV), "--env-file", str(ENV_STORE),
               "--file", str(CURRENT / "ops/production/compose.yaml"),
               "--file", str(SECURITY_COMPOSE),
               "--file", str(AGENT_SANDBOX_COMPOSE), *activity_compose_arguments(), *engine_compose_arguments(), *args,
               capture=capture, timeout=timeout)


# The new engine starts within this, before any worker is recreated.
ENGINE_FIRST_TIMEOUT = 300
# Services recreated right after the engine and before the graph reload (never the workers or the database).
SERVICES_FIRST = ("archive", "api", "web", "gateway")
# Inference workers, each recreated on its own (workers_each).
WORKERS = ("inference-a", "inference-b")
# While the graph reload waits (a worker draining a paid call), say so this often.
DRAIN_WARNING_SECONDS = 60


def engine_first():
    """Recreate and start the engine alone, before the rest of the graph.

    The inference workers depend on the engine, so recreating the whole graph stopped
    them first and kept the new engine unstarted until a worker finished its paid call:
    the engine was down 8 minutes while inference-a drained one (2026-11-19, 17:50-17:58).
    Recreated alone, without its dependents, the engine is replaced in seconds; the graph
    reload then replaces the workers, which drain while the new engine already runs."""
    if not engine_compose_arguments():
        return
    compose("--profile", "core", "up", "-d", "--no-build", "--pull", "never", "--no-deps",
            "--wait", "--wait-timeout", str(ENGINE_FIRST_TIMEOUT), "engine")
    # The user-facing services start right after the engine, also without their dependents: left to
    # the graph reload, the new api and web sat created but unstarted for ~5 minutes while an inference
    # worker drained a call (2026-11-19, 23:09-23:14). Only the workers wait for their drain; the
    # database is left to the reload, since recreating it here would cut its clients off.
    services = [s for s in SERVICES_FIRST if s in ENGINE_SERVICE_IMAGES]
    if services:
        compose("--profile", "core", "up", "-d", "--no-build", "--pull", "never", "--no-deps",
                "--wait", "--wait-timeout", str(ENGINE_FIRST_TIMEOUT), *services)


def workers_each():
    """Recreate each inference worker on its own, side by side, before the graph reload.

    Each worker drains its own paid call before it is replaced. The graph reload replaced
    both together, so a worker whose call had ended stayed down until the other's drain
    ended too: one of the two inference slots idled ~8 minutes (train 4, 2026-11-20). Here
    each is replaced as soon as its own call ends; the reload then finds them current."""
    if not engine_compose_arguments():
        return
    workers = [w for w in WORKERS if w in ENGINE_SERVICE_IMAGES]
    if not workers:
        return
    with concurrent.futures.ThreadPoolExecutor(len(workers)) as pool:
        swaps = [pool.submit(compose, "--profile", "core", "up", "-d", "--no-build", "--pull", "never", "--no-deps", w)
                 for w in workers]
        for worker, swap in zip(workers, swaps):
            try:
                swap.result()
            except Exception as error:  # the graph reload below still replaces it
                print(f"{worker} not replaced on its own ({type(error).__name__}); the graph reload replaces it",
                      file=sys.stderr, flush=True)


@contextlib.contextmanager
def drain_watch(interval=None, status=None):
    """Report, every interval, what a waiting activation step is waiting for (never silently)."""
    interval = DRAIN_WARNING_SECONDS if interval is None else interval
    status = status or (lambda: run("docker", "ps", "-a", "--filter", "label=com.docker.compose.project=rockingest",
                                    "--format", "{{.Names}}\t{{.Status}}", capture=True))
    done = threading.Event()
    started = time.monotonic()

    def watch():
        while not done.wait(interval):
            try:
                waiting = [line for line in status().splitlines() if line and "(healthy)" not in line]
            except Exception as error:  # the report must never break the activation
                waiting = [f"status unavailable: {type(error).__name__}"]
            print(f"activation still waiting after {int(time.monotonic() - started)} s; not running healthy: "
                  + ("; ".join(waiting) or "none"), file=sys.stderr, flush=True)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=5)


def wait_for_engine_health(timeout=180):
    """Observe the exact deployed graph; never restart it to refresh health."""
    deadline = time.monotonic() + timeout

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise RuntimeError("engine release health did not recover before the deadline")
        return min(15, seconds)

    services = tuple(ENGINE_SERVICE_IMAGES)
    hashes = dict(line.split() for line in compose(
        "--profile", "core", "config", "--hash", ",".join(services),
        capture=True, timeout=remaining()).splitlines())
    if set(hashes) != set(services):
        raise RuntimeError("engine release service configuration is incomplete")
    environment = read_env()
    references = [environment[key] for key in ENGINE_SERVICE_IMAGES.values()]
    images = run("docker", "image", "inspect", *references, "--format", "{{.Id}}",
                 capture=True, timeout=remaining()).splitlines()
    if len(images) != len(services):
        raise RuntimeError("engine release image identities are incomplete")
    names = [f"rockingest-{service}-1" for service in services]
    # Do not capture container environments, credentials or healthcheck output.
    template = ('{"id":{{json .Id}},"image":{{json .Image}},'
                '"status":{{json .State.Status}},'
                '"health":{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}},'
                '"labels":{{json .Config.Labels}}}')
    identities = None
    last_pending = None
    while True:
        containers = [json.loads(line) for line in run(
            "docker", "inspect", *names, "--format", template,
            capture=True, timeout=remaining()).splitlines()]
        if len(containers) != len(services):
            raise RuntimeError("engine release containers are incomplete")
        current_ids = [container["id"] for container in containers]
        if identities is not None and current_ids != identities:
            raise RuntimeError("engine release containers changed during health recovery")
        identities = current_ids
        pending = []
        for service, image, container in zip(services, images, containers):
            labels = container["labels"] or {}
            if (labels.get("com.docker.compose.project") != "rockingest"
                    or labels.get("com.docker.compose.service") != service
                    or labels.get("com.docker.compose.config-hash") != hashes[service]
                    or container["image"] != image):
                raise RuntimeError(f"engine release identity differs for {service}")
            if container["status"] != "running":
                raise RuntimeError(f"engine release {service} is {container['status']}")
            health = container["health"]
            if health in ("starting", "unhealthy"):
                pending.append(f"{service}={health}")
            elif health not in (None, "healthy"):
                raise RuntimeError(f"engine release has unknown health for {service}")
        remaining()
        if not pending:
            return
        if pending != last_pending:
            print("waiting for existing container health: " + ", ".join(pending), flush=True)
            last_pending = pending
        # Docker performs the checks itself; metadata reads need no faster poll.
        time.sleep(min(30, max(0, deadline - time.monotonic())))


def reload_services():
    try:
        run("systemctl", "reload", "topomare-rockingest.service")
    except subprocess.CalledProcessError:
        if not engine_compose_arguments():
            raise
        # A paid inference drain can outlast the API health retries. Compose
        # rejects its stale unhealthy status before the next scheduled check,
        # even though the replacement engine is ready. Wait only if every
        # intended container is already running with its exact configuration.
        wait_for_engine_health()
        print("container health recovered; retrying reload once", flush=True)
        run("systemctl", "reload", "topomare-rockingest.service")


def active_direct_source():
    if CURRENT.is_symlink():
        return CURRENT.resolve(strict=True)
    if CURRENT.exists():
        raise RuntimeError("direct-current is not a symlink")
    prior_commit = read_env().get("ROCKINGEST_RELEASE_COMMIT", "")
    if not re.fullmatch(r"[0-9a-f]{40}", prior_commit):
        raise RuntimeError("no prior direct source to preserve")
    prior = RELEASES / prior_commit
    receipt = json.loads((prior / ".direct-source.json").read_text())
    if receipt.get("commit") != prior_commit:
        raise RuntimeError("prior direct source checkpoint differs")
    atomic_link(CURRENT, prior)
    return prior


def install_dropin(source):
    expected = (source / "ops/direct-release/direct.conf").read_text()
    if str(STOP_GUARD) in expected and not os.access(STOP_GUARD, os.X_OK):
        # Without the guard every stop of the unit would fail to execute.
        raise RuntimeError(f"{STOP_GUARD} is missing; install the platform host tools first")
    if activity_compose_arguments():
        expected = expected.replace(" --profile core", " --file ops/production/compose.activity.yaml --profile core")
    if not DROPIN.exists() or DROPIN.read_text() != expected:
        atomic_text(DROPIN, expected, 0o644)
        run("systemctl", "daemon-reload")


def backup_database(commit, attempt):
    DATABASE_BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
    dump = DATABASE_BACKUPS / f"{commit}.dump"
    marker = attempt / "backup.done"
    if dump.exists() and marker.exists():
        expected = json.loads(marker.read_text())
        digest = file_sha256(dump)
        if expected == {"dump": str(dump), "sha256": digest, "bytes": dump.stat().st_size}:
            print(f"reuse completed database dump: {dump}", flush=True)
            return
        raise RuntimeError("saved database dump differs from its checkpoint")
    if dump.exists():
        raise RuntimeError("unverified database dump already exists")
    temporary = dump.with_name(f".{dump.name}.{os.getpid()}.partial")
    print(f"save database before migration: {dump}", flush=True)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            result = subprocess.run([
                "docker", "exec", "rockingest-database-1", "pg_dump",
                "-U", "climbing", "-d", "climbing_guide_ingest", "--format=custom",
                "--no-owner", "--exclude-schema=tiger", "--exclude-schema=tiger_data",
                "--exclude-schema=topology", "--exclude-table-data=public.spatial_ref_sys",
            ], stdout=stream)
            if result.returncode != 0:
                raise RuntimeError("database dump failed")
            stream.flush()
            os.fsync(stream.fileno())
        with temporary.open("rb") as stream:
            valid_header = stream.read(5) == b"PGDMP"
        if temporary.stat().st_size < 1024 or not valid_header:
            raise RuntimeError("database dump is incomplete")
        digest = file_sha256(temporary)
        os.replace(temporary, dump)
        atomic_text(marker, json.dumps({"dump": str(dump), "sha256": digest,
                                         "bytes": dump.stat().st_size}) + "\n")
    finally:
        temporary.unlink(missing_ok=True)


def native_routing_snapshot(source_dir, attempt):
    if not (source_dir / 'db/migrations/063_native_task_configurations.sql').exists():
        return None
    running = run('docker', 'ps', '--filter', 'label=com.docker.compose.project=rockingest',
                  '--filter', 'label=com.docker.compose.service=api', '--format', '{{.ID}}', capture=True).splitlines()
    if len(running) != 1:
        raise RuntimeError('Native routing migration requires the current API and broker to capture their decisions')
    script = (source_dir / 'ops/direct-release/snapshot-native-routing.mjs').read_text()
    result = subprocess.run(['docker', 'exec', '-i', running[0], 'node', '--input-type=module'],
                            input=script, text=True, check=True, stdout=subprocess.PIPE)
    value = json.loads(result.stdout)
    if value.get('alreadyMigrated'):
        return None
    target = attempt / 'native-routing-snapshot.json'
    atomic_text(target, json.dumps(value) + '\n', mode=0o640)
    os.chown(target, 0, 62005)
    return target


def require_live_parser_improvement(source):
    """A landed parser improvement exists only on the server until it is merged."""
    promoted = run("docker", "exec", "rockingest-database-1", "psql", "-XAt", "-U", "climbing", "-d", "rockingest_engine_v1", "-c",
                   "SELECT commit_sha FROM parser_releases WHERE retired_at IS NULL AND job_id IS NOT NULL", capture=True).strip()
    if promoted and subprocess.run(["git", "-C", str(source), "merge-base", "--is-ancestor", promoted, "HEAD"],
                                   capture_output=True).returncode:
        raise RuntimeError(f"Merge parser improvement {promoted} first (refs/heads/parser-releases/{promoted} "
                           "in the production repository); this release would silently remove it")


def register_parser_release(commit, bundle):
    """Parser improvements build on the live engine, so hand them this one."""
    try:
        configuration = json.loads(PARSER_CONFIG.read_text())
        repository = configuration["repository"]
        heads = run("git", "bundle", "list-heads", str(bundle), capture=True).split("\n")
        reference = next(line.split()[1] for line in heads if line.startswith(commit))
        run("git", "-c", "core.hooksPath=/dev/null", "-C", repository, "fetch", "--quiet", str(bundle),
            f"{reference}:refs/heads/engine-releases/{commit}")
        image = run("docker", "inspect", "rockingest-engine-1", "--format", "{{.Image}}", capture=True).strip()
        print(run("docker", "exec", "rockingest-engine-1", "python", "-m", "rockingest_engine.parser_release",
                  commit, image, capture=True), flush=True)
    except Exception as error:
        # Stale improvements are refused without pausing, so the release stands.
        print(f"parser baseline was not updated: {error}", file=sys.stderr)


def engine_schema_receipt(source_dir, commit, image, receipt_file):
    """A native engine upgrade needs its own tested backup, separate from the legacy API database."""
    target = int(re.search(r'^SCHEMA_VERSION = (\d+)$',
        (source_dir / 'engine/rockingest_engine/db.py').read_text(), re.M)[1])
    installed = int(run('docker', 'exec', 'rockingest-database-1', 'psql', '-XAt', '-U', 'climbing',
        '-d', 'rockingest_engine_v1', '-c', 'SELECT max(version) FROM engine_schema', capture=True))
    if installed > target:
        raise RuntimeError('Engine schema downgrade requires the retained native backup and a reviewed restore')
    if installed == target and receipt_file is None:
        return None
    if receipt_file is None:
        raise RuntimeError('Engine schema upgrade requires --engine-schema-receipt with a qualified native backup/restore')
    info = receipt_file.stat()
    if receipt_file.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError('Native schema receipt must be root-owned and not writable by others')
    receipt = json.loads(receipt_file.read_text())
    identity = json.loads(run('docker', 'image', 'inspect', image, '--format',
        '{{json .}}', capture=True))
    backup = Path(receipt['backup']['path'])
    if (receipt.get('schemaVersion') != 'rockingest.engine-schema-qualification.v1'
            or receipt.get('commit') != commit or receipt.get('to') != target
            or (receipt.get('from') != installed and not (installed == target and receipt.get('from') == target - 1))
            or receipt.get('restoredSchema') != target or receipt.get('ledgerCountsPreserved') is not True
            or receipt.get('imageId') != identity['Id']
            or identity['Config']['Labels'].get('org.opencontainers.image.revision') != commit
            or backup.resolve().parent != DATABASE_BACKUPS.resolve()
            or backup.is_symlink() or backup.stat().st_uid != 0 or backup.stat().st_mode & 0o077
            or backup.stat().st_size != receipt['backup']['bytes']
            or file_sha256(backup) != receipt['backup']['sha256']):
        raise RuntimeError('Native schema backup/restore receipt does not match this exact release')
    return receipt


def activate(source, commit, tree, source_dir, bundle, images, migrate, engine_receipt=None):
    attempt = STATE / commit
    attempt.mkdir(parents=True, exist_ok=True)
    runtime_barrier = attempt / 'runtime-migration.started'
    engine_barrier = attempt / 'engine-schema.started'
    native_schema = engine_schema_receipt(source_dir, commit, images['engine'], engine_receipt) if 'engine' in images else None
    if runtime_barrier.exists() and not migrate and not (attempt / 'migration.done').exists():
        raise RuntimeError('Resume this release with --migrate before activating its workers')
    previous_source = active_direct_source()
    workflow_migration = ((source_dir / 'db/migrations/076_durable_workflows.sql').exists()
                          and not (previous_source / 'db/migrations/076_durable_workflows.sql').exists())
    if workflow_migration and not migrate:
        raise RuntimeError('The durable workflow cutover requires a coordinated deployment with --migrate')
    previous_dropin = DROPIN.read_text() if DROPIN.exists() else None
    install_dropin(source)
    previous_env = ENV_STORE.read_text()
    previous_bundle = BUNDLE_LINK.resolve() if BUNDLE_LINK.exists() else None
    updated = read_env()
    for role, reference in images.items():
        image_identity(reference)
        updated[ROLES[role][0]] = reference
    updated["ROCKINGEST_RELEASE_COMMIT"] = commit
    updated["ROCKINGEST_RELEASE_TREE"] = tree
    migrations = sorted((source_dir / "db/migrations").glob("*.sql"))
    if migrations:
        updated["ROCKINGEST_MIGRATION_CEILING"] = migrations[-1].name
    if not (attempt / "previous-release.env").exists():
        atomic_text(attempt / "previous-release.env", previous_env)
    native_migration = False
    snapshot = native_routing_snapshot(source_dir, attempt) if migrate and not (attempt / 'migration.done').exists() else None
    try:
        atomic_text(ENV_STORE, "".join(f"{key}={value}\n" for key, value in sorted(updated.items())))
        atomic_link(CURRENT, source_dir)
        atomic_link(BUNDLE_LINK, bundle)
        compose("config", "-q")
        if migrate:
            backup_database(commit, attempt)
            if not (attempt / "migration.done").exists():
                extra = ['--volume', f'{snapshot}:/run/native-routing-snapshot.json:ro,z',
                         '--env', 'ROCKINGEST_ROUTING_SNAPSHOT_FILE=/run/native-routing-snapshot.json'] if snapshot else []
                # Migrations commit one file at a time. A failed command or lost
                # acknowledgement can leave the runtime boundary committed.
                # Record the attempt before invoking it, not just on success.
                if snapshot is not None or workflow_migration:
                    atomic_text(runtime_barrier, json.dumps({'commit': commit,
                        'workflowCutover': workflow_migration,
                        'nativeRouting': snapshot is not None,
                        'recovery': 'Resume this exact release; restoring older code requires its database backup'}) + '\n')
                compose("--profile", "migration", "run", "--rm", "--volume",
                        f"{source_dir / 'db/migrations'}:/app/db/migrations:ro,z", *extra, "migration")
                native_migration = snapshot is not None
                if native_migration:
                    atomic_text(attempt / 'native-migration.done', 'Resume this exact release after activation failure.\n')
                compose("--profile", "runtime-access", "run", "--rm", "runtime-access")
                atomic_text(attempt / "migration.done", "done\n")
        if native_schema:
            atomic_text(engine_barrier, json.dumps(native_schema) + '\n')
        engine_first()
        with drain_watch():
            workers_each()
            reload_services()
        compose("--profile", "core", "ps", "--status", "running")
        atomic_text(attempt / "active.json", json.dumps({"commit": commit, "tree": tree,
                    "images": images}) + "\n")
        print(f"active: {commit}", flush=True)
    except Exception:
        if engine_barrier.exists():
            print('Native engine schema may have committed; retaining the candidate configuration. Resume this exact release. A downgrade requires the native backup and preservation of post-upgrade history.', file=sys.stderr)
            raise
        if runtime_barrier.exists() or native_migration or (attempt / 'native-migration.done').exists():
            print('Runtime-coupled migrations may have committed; retaining the new release configuration. Resume this exact release with --migrate to finish activation. Restoring older code requires the retained database backup.', file=sys.stderr)
            raise
        print("activation failed; restoring prior configuration and running images", file=sys.stderr)
        atomic_text(ENV_STORE, previous_env)
        atomic_link(CURRENT, previous_source)
        if previous_bundle is not None:
            atomic_link(BUNDLE_LINK, previous_bundle)
        if previous_dropin is None:
            DROPIN.unlink(missing_ok=True)
        else:
            atomic_text(DROPIN, previous_dropin, 0o644)
        run("systemctl", "daemon-reload")
        try:
            engine_first()
            with drain_watch():
                workers_each()
                reload_services()
        except Exception as error:
            print(f"rollback reload failed: {error}", file=sys.stderr)
        raise


def migrate_only(source_dir, commit):
    """Apply additive maintenance migrations using the running migration image.

    Keep the active source, images, environment and application services intact.
    The reviewed migration SQL comes from the exact clean main checkpoint.
    """
    attempt = STATE / commit / "migration-only"
    attempt.mkdir(parents=True, exist_ok=True)
    migrations = sorted((source_dir / "db/migrations").glob("*.sql"))
    if not migrations:
        raise RuntimeError("source has no migrations")
    if ((source_dir / 'db/migrations/076_durable_workflows.sql').exists()
            and not (active_direct_source() / 'db/migrations/076_durable_workflows.sql').exists()):
        raise RuntimeError('The durable workflow cutover requires deploy --migrate with its worker and API images')
    backup_database(commit, attempt)
    if not (attempt / "migration.done").exists():
        compose("--profile", "migration", "run", "--rm", "--volume",
                f"{source_dir / 'db/migrations'}:/app/db/migrations:ro,z",
                "--env", f"ROCKINGEST_MIGRATION_CEILING={migrations[-1].name}", "migration")
        atomic_text(attempt / "migration.done", "done\n")
    print(json.dumps({"commit": commit, "migrationCeiling": migrations[-1].name,
                      "migrationOnly": True, "applicationServicesRestarted": False,
                      "activeReleaseChanged": False}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "build", "deploy", "migrate"))
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--role", action="append", choices=ROLES, default=[])
    parser.add_argument("--reuse", action="append", default=[], metavar="ROLE=IMAGE")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--engine-schema-receipt", type=Path,
                        help="Root-owned qualification receipt for a native engine schema upgrade")
    parser.add_argument("--builder", default="default", help="Task-specific buildx builder; completed images are always loaded")
    parser.add_argument("--runtime-base", action="append", default=[], metavar="ROLE=IMAGE",
                        help="Reuse unchanged qualified dependencies for automation/database code updates")
    parser.add_argument("--scratch-root", type=Path, help="Private task-owned directory for temporary OCI exports")
    parser.add_argument("--expected-current", help="Refuse activation if another release replaced this commit")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("run as root")
    source = args.source.resolve()
    commit, tree = source_identity(source)
    if args.expected_current and (args.action!='deploy' or not re.fullmatch('[a-f0-9]{40}',args.expected_current)):
        parser.error('--expected-current requires a full commit and deploy action')
    reused = {}
    for item in args.reuse:
        role, separator, reference = item.partition("=")
        if not separator or role not in ROLES or not reference:
            parser.error("--reuse must be ROLE=IMAGE")
        reused[role] = reference
    if set(reused) & set(args.role):
        parser.error("a role cannot be built and reused in one attempt")
    if args.engine_schema_receipt and (args.action != 'deploy' or 'engine' not in reused):
        parser.error('--engine-schema-receipt requires deploy --reuse engine=IMAGE')
    runtime_bases = {}
    for item in args.runtime_base:
        role, separator, reference = item.partition("=")
        if not separator or role not in ("automation", "database", "ingestion") or role not in args.role or not reference:
            parser.error("--runtime-base must name automation, database or ingestion for a selected build role")
        runtime_bases[role] = reference
    if 'engine' in args.role:
        parser.error("engine updates require a qualified code image via --reuse engine=IMAGE")
    if "archive" in args.role:
        parser.error("archive updates require a qualified read-only code image via --reuse archive=IMAGE")
    if runtime_bases and args.scratch_root is None:
        parser.error("--runtime-base requires --scratch-root")
    if args.action == "migrate" and (args.role or reused or args.migrate or runtime_bases):
        parser.error("migration-only execution accepts no image roles or --migrate")
    if args.action == "plan":
        print(json.dumps({"commit": commit, "tree": tree, "build": args.role,
                          "reuse": reused, "runtimeBases": runtime_bases, "migrate": args.migrate}, indent=2))
        return
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("w") as lock:
        # Additive maintenance keeps the running images and release intact.
        # Share the same release lease as heavy jobs; the database migration
        # ledger serializes SQL independently. Activation remains exclusive.
        fcntl.flock(lock, fcntl.LOCK_SH if args.action == "migrate" else fcntl.LOCK_EX)
        if args.expected_current:
            active=json.loads((CURRENT/'.direct-source.json').read_text())['commit']
            # Permit recovery after activation but before acknowledgement.
            # Every intervening release fails closed under this same lock.
            if active not in (args.expected_current,commit):
                raise RuntimeError('release base changed while waiting for activation')
        source_dir, bundle = stage_source(source, commit, tree)
        if args.action == "migrate":
            migrate_only(source_dir, commit)
            return
        images = dict(reused)
        if args.action == "deploy" and "engine" in images:
            require_live_parser_improvement(source)
        for role in dict.fromkeys(args.role):
            images[role] = build_role(role, commit, source_dir, bundle, args.builder,
                                     runtime_base=runtime_bases.get(role), source_checkout=source,
                                     scratch_root=args.scratch_root)
        if args.action == "deploy":
            activate(source_dir, commit, tree, source_dir, bundle, images, args.migrate, args.engine_schema_receipt)
            if "engine" in images:
                register_parser_release(commit, bundle)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as error:
        print(f"direct release failed: {error}", file=sys.stderr)
        sys.exit(1)
