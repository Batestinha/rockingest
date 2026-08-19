#!/usr/bin/env python3
"""Record and enforce the exact container images approved for a release."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, NoReturn


SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 128 * 1024
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SOURCE_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
VOLUME_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
REGISTRY_DIGEST_RE = re.compile(
    r"^[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$"
)
MODES = ("local-rehearsal", "production")
IMAGE_SPECS = (
    ("api", "CLIMBING_INGEST_API_IMAGE"),
    ("web", "CLIMBING_INGEST_WEB_IMAGE"),
    ("worker", "CLIMBING_INGEST_WORKER_IMAGE"),
    ("webCapture", "CLIMBING_INGEST_WEB_CAPTURE_IMAGE"),
    ("automation", "CLIMBING_INGEST_AUTOMATION_IMAGE"),
)
COMPOSE_PROJECT_NAME = "climbing-guide-ingest"
COMPOSE_PROFILE = "auto-patch"
RETIRED_TAILSCALE_SERVICE = "tailscale"
RETIRED_TAILSCALE_VOLUMES = ("tailscale-state", "tailscale-status")
COMPOSE_SERVICES = {
    "db",
    "migrate",
    "api",
    "console",
    "web",
    "worker",
    "web_capture",
    "auto_patch",
    "codex_runtime_review",
    "codex_candidate_review",
}
COMPOSE_IMAGE_SERVICES = {
    "api": ("migrate", "api"),
    "web": ("console", "web"),
    "worker": ("worker",),
    "webCapture": ("web_capture",),
    "automation": ("auto_patch", "codex_runtime_review", "codex_candidate_review"),
}
PINNED_EXTERNAL_IMAGES = {
    "db": "postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5",
}
TOP_LEVEL_KEYS = {"schemaVersion", "mode", "sourceCommit", "images", "integrity"}
IMAGE_KEYS = {"environmentVariable", "configuredRef", "imageId"}
INTEGRITY_KEYS = {"algorithm", "payloadSha256"}


class ManifestError(RuntimeError):
    pass


def fail(message: str) -> NoReturn:
    raise ManifestError(message)


def run_checked(
    args: list[str],
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
) -> str:
    try:
        completed = subprocess.run(
            args,
            cwd=cwd,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        fail(f"Could not execute {args[0]!r}: {error}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        fail(f"Command failed ({' '.join(args)}): {detail or f'exit {completed.returncode}'}")
    return completed.stdout.strip()


def git_head(repo_root: Path) -> str:
    head = run_checked(["git", "rev-parse", "--verify", "HEAD"], cwd=repo_root)
    if not SOURCE_COMMIT_RE.fullmatch(head):
        fail(f"Git returned an invalid source commit: {head!r}")
    return head


def require_clean_checkout(repo_root: Path) -> None:
    dirty = run_checked(
        ["git", "status", "--porcelain", "--untracked-files=normal"],
        cwd=repo_root,
    )
    if dirty:
        fail("The source checkout is dirty; commit or remove every change before recording or launching a release.")


def image_id_for(reference: str) -> str:
    image_id = run_checked(
        ["docker", "image", "inspect", "--format", "{{.Id}}", reference]
    )
    if not IMAGE_ID_RE.fullmatch(image_id):
        fail(f"Docker returned an invalid image ID for {reference!r}: {image_id!r}")
    return image_id


def validate_reference(reference: Any, mode: str, component: str) -> str:
    if not isinstance(reference, str):
        fail(f"images.{component}.configuredRef must be a string.")
    is_registry_digest = REGISTRY_DIGEST_RE.fullmatch(reference) is not None
    is_local_id = IMAGE_ID_RE.fullmatch(reference) is not None
    if mode == "production" and not is_registry_digest:
        fail(
            f"images.{component}.configuredRef must be a registry/repository@sha256 digest "
            "reference in production mode."
        )
    if mode == "local-rehearsal" and not (is_registry_digest or is_local_id):
        fail(
            f"images.{component}.configuredRef must be a registry digest or exact sha256 image ID "
            "in local-rehearsal mode."
        )
    return reference


def canonical_payload_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def payload_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_payload_bytes(payload)).hexdigest()


def canonical_manifest_bytes(manifest: dict[str, Any]) -> bytes:
    return (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            fail(f"Manifest contains duplicate JSON key {key!r}.")
        value[key] = item
    return value


def load_manifest(path: Path) -> tuple[dict[str, Any], bytes]:
    try:
        metadata = path.lstat()
    except OSError as error:
        fail(f"Cannot inspect manifest {path}: {error}")
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        fail(f"Manifest must be a regular, non-symlink file: {path}")
    if metadata.st_size > MAX_MANIFEST_BYTES:
        fail(f"Manifest exceeds the {MAX_MANIFEST_BYTES}-byte safety limit: {path}")
    try:
        raw = path.read_bytes()
        manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        fail(f"Cannot read canonical UTF-8 JSON manifest {path}: {error}")
    if not isinstance(manifest, dict):
        fail("Manifest root must be a JSON object.")
    if raw != canonical_manifest_bytes(manifest):
        fail("Manifest bytes are not in the required canonical JSON format.")
    return manifest, raw


def validate_manifest(manifest: dict[str, Any], required_mode: str | None) -> dict[str, Any]:
    if set(manifest) != TOP_LEVEL_KEYS:
        fail(f"Manifest must contain exactly these top-level keys: {sorted(TOP_LEVEL_KEYS)}")
    if manifest["schemaVersion"] != SCHEMA_VERSION:
        fail(f"Unsupported schemaVersion {manifest['schemaVersion']!r}; expected {SCHEMA_VERSION}.")

    mode = manifest["mode"]
    if mode not in MODES:
        fail(f"Manifest mode must be one of {MODES}.")
    if required_mode is not None and mode != required_mode:
        fail(f"Manifest mode is {mode!r}, but {required_mode!r} was required.")

    source_commit = manifest["sourceCommit"]
    if not isinstance(source_commit, str) or not SOURCE_COMMIT_RE.fullmatch(source_commit):
        fail("sourceCommit must be a lowercase 40- or 64-hex Git object ID.")

    images = manifest["images"]
    expected_components = {component for component, _ in IMAGE_SPECS}
    if not isinstance(images, dict) or set(images) != expected_components:
        fail(f"images must contain exactly these components: {sorted(expected_components)}")

    for component, environment_variable in IMAGE_SPECS:
        entry = images[component]
        if not isinstance(entry, dict) or set(entry) != IMAGE_KEYS:
            fail(f"images.{component} must contain exactly these keys: {sorted(IMAGE_KEYS)}")
        if entry["environmentVariable"] != environment_variable:
            fail(f"images.{component}.environmentVariable must be {environment_variable!r}.")
        validate_reference(entry["configuredRef"], mode, component)
        image_id = entry["imageId"]
        if not isinstance(image_id, str) or not IMAGE_ID_RE.fullmatch(image_id):
            fail(f"images.{component}.imageId must be an exact lowercase sha256 image ID.")

    integrity = manifest["integrity"]
    if not isinstance(integrity, dict) or set(integrity) != INTEGRITY_KEYS:
        fail(f"integrity must contain exactly these keys: {sorted(INTEGRITY_KEYS)}")
    if integrity["algorithm"] != "sha256":
        fail("integrity.algorithm must be 'sha256'.")
    recorded_digest = integrity["payloadSha256"]
    if not isinstance(recorded_digest, str) or not IMAGE_ID_RE.fullmatch(recorded_digest):
        fail("integrity.payloadSha256 must be a lowercase sha256 digest.")

    payload = {key: manifest[key] for key in ("schemaVersion", "mode", "sourceCommit", "images")}
    expected_digest = f"sha256:{payload_digest(payload)}"
    if recorded_digest != expected_digest:
        fail(
            f"Manifest integrity mismatch: recorded {recorded_digest!r}, expected {expected_digest!r}."
        )
    return payload


def validate_expected_manifest_digest(value: str | None) -> str | None:
    if value is None:
        return None
    if not IMAGE_ID_RE.fullmatch(value):
        fail("The detached manifest digest must be lowercase sha256:<64-hex>.")
    return value


def verify_manifest(
    manifest_path: Path,
    repo_root: Path,
    required_mode: str | None,
    require_clean: bool,
    expected_manifest_digest: str | None,
) -> tuple[dict[str, Any], str]:
    manifest, raw = load_manifest(manifest_path)
    file_digest = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    expected_manifest_digest = validate_expected_manifest_digest(expected_manifest_digest)
    if expected_manifest_digest is not None and file_digest != expected_manifest_digest:
        fail(
            f"Detached manifest digest mismatch: actual {file_digest!r}, "
            f"expected {expected_manifest_digest!r}."
        )
    payload = validate_manifest(manifest, required_mode)
    if payload["mode"] == "production" and expected_manifest_digest is None:
        fail("Production verification requires the detached --manifest-sha256 release-evidence digest.")

    current_head = git_head(repo_root)
    if current_head != payload["sourceCommit"]:
        fail(
            f"Source checkout is at {current_head}, but the manifest records {payload['sourceCommit']}."
        )
    if require_clean:
        require_clean_checkout(repo_root)

    for component, _ in IMAGE_SPECS:
        entry = payload["images"][component]
        actual_id = image_id_for(entry["configuredRef"])
        if actual_id != entry["imageId"]:
            fail(
                f"Local image mismatch for {component}: {entry['configuredRef']!r} resolves to "
                f"{actual_id}, not recorded {entry['imageId']}."
            )

    return payload, file_digest


def write_new_manifest(path: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
    except OSError as error:
        fail(f"Refusing to overwrite or unable to create manifest {path}: {error}")


def record_command(args: argparse.Namespace) -> None:
    repo_root = args.repo_root.resolve()
    source_commit = git_head(repo_root)
    require_clean_checkout(repo_root)
    refs = {
        component: getattr(args, f"{component}_ref")
        for component, _ in IMAGE_SPECS
    }
    images: dict[str, dict[str, str]] = {}
    for component, environment_variable in IMAGE_SPECS:
        reference = validate_reference(refs[component], args.mode, component)
        images[component] = {
            "configuredRef": reference,
            "environmentVariable": environment_variable,
            "imageId": image_id_for(reference),
        }

    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "mode": args.mode,
        "sourceCommit": source_commit,
        "images": images,
    }
    manifest = {
        **payload,
        "integrity": {
            "algorithm": "sha256",
            "payloadSha256": f"sha256:{payload_digest(payload)}",
        },
    }
    output_path = args.output.resolve()
    write_new_manifest(output_path, canonical_manifest_bytes(manifest))
    output_bytes = canonical_manifest_bytes(manifest)
    expected_file_digest = f"sha256:{hashlib.sha256(output_bytes).hexdigest()}"
    _, file_digest = verify_manifest(
        output_path,
        repo_root,
        required_mode=args.mode,
        require_clean=True,
        expected_manifest_digest=expected_file_digest,
    )
    print(json.dumps({"manifest": str(output_path), "manifestSha256": file_digest}, sort_keys=True))


def verify_command(args: argparse.Namespace) -> None:
    manifest_path = args.manifest.resolve()
    payload, file_digest = verify_manifest(
        manifest_path,
        args.repo_root.resolve(),
        required_mode=args.mode,
        require_clean=True,
        expected_manifest_digest=args.manifest_sha256,
    )
    print(
        json.dumps(
            {
                "images": {
                    component: payload["images"][component]["imageId"]
                    for component, _ in IMAGE_SPECS
                },
                "manifest": str(manifest_path),
                "manifestSha256": file_digest,
                "mode": payload["mode"],
                "sourceCommit": payload["sourceCommit"],
            },
            sort_keys=True,
        )
    )


def validate_release_command(command: list[str]) -> tuple[bool, list[str]]:
    """Accept only one canonical Compose-up grammar.

    The tool constructs the actual argv with an absolute reviewed Compose file
    and fixed project name; caller-provided file/project/env-file switches are
    never forwarded.
    """

    if command[:2] != ["docker", "compose"]:
        fail("The release command must be canonical 'docker compose ... up'.")
    remaining = command[2:]
    profile_enabled = False
    if remaining[:2] == ["--profile", COMPOSE_PROFILE]:
        profile_enabled = True
        remaining = remaining[2:]
    required = ["up", "-d", "--no-build", "--pull", "never", "--remove-orphans"]
    if remaining[: len(required)] != required:
        fail(
            "Release commands must use exact "
            "'up -d --no-build --pull never --remove-orphans' ordering."
        )
    services = remaining[len(required) :]
    if len(services) != len(set(services)) or any(
        service not in COMPOSE_SERVICES for service in services
    ):
        fail("Release command contains a duplicate or unknown Compose service.")
    profile_services = {"auto_patch", "codex_runtime_review", "codex_candidate_review"}
    if any(service in profile_services for service in services) and not profile_enabled:
        fail("Automation services require the exact auto-patch Compose profile.")
    return profile_enabled, services


def canonical_compose_path(repo_root: Path) -> Path:
    compose_path = repo_root / "docker-compose.yml"
    try:
        metadata = compose_path.lstat()
    except OSError as error:
        fail(f"Cannot inspect canonical Compose file {compose_path}: {error}")
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        fail(f"Canonical Compose file must be a regular non-symlink: {compose_path}")
    return compose_path


def reject_compose_override_channels(repo_root: Path, environment: dict[str, str]) -> None:
    for name, value in environment.items():
        if name.startswith("COMPOSE_") and value:
            fail(f"Release environment may not set Compose control variable {name}.")
    dotenv_path = repo_root / ".env"
    if not dotenv_path.exists():
        return
    try:
        metadata = dotenv_path.lstat()
        raw = dotenv_path.read_bytes()
    except OSError as error:
        fail(f"Cannot inspect release .env file {dotenv_path}: {error}")
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        fail(f"Release .env must be a regular non-symlink file: {dotenv_path}")
    if len(raw) > 1024 * 1024:
        fail("Release .env exceeds the 1 MiB safety limit.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        fail(f"Release .env is not UTF-8: {error}")
    if re.search(r"(?m)^\s*(?:export\s+)?COMPOSE_[A-Za-z0-9_]+\s*=", text):
        fail("Release .env may not define COMPOSE_* control variables.")


def canonical_compose_argv(
    repo_root: Path,
    profile_enabled: bool,
    services: list[str],
    subcommand: list[str],
) -> list[str]:
    command = [
        "docker",
        "compose",
        "--file",
        str(canonical_compose_path(repo_root)),
        "--project-name",
        COMPOSE_PROJECT_NAME,
    ]
    if profile_enabled:
        command.extend(["--profile", COMPOSE_PROFILE])
    command.extend(subcommand)
    command.extend(services)
    return command


def verify_rendered_compose(
    payload: dict[str, Any],
    repo_root: Path,
    environment: dict[str, str],
) -> None:
    render_command = canonical_compose_argv(
        repo_root,
        profile_enabled=True,
        services=[],
        subcommand=["config", "--format", "json"],
    )
    rendered_raw = run_checked(render_command, cwd=repo_root, environment=environment)
    try:
        rendered = json.loads(rendered_raw)
    except json.JSONDecodeError as error:
        fail(f"Canonical Compose render was not JSON: {error}")
    services = rendered.get("services") if isinstance(rendered, dict) else None
    if not isinstance(services, dict):
        fail("Canonical Compose render has no services object.")
    expected_service_names = COMPOSE_SERVICES
    if set(services) != expected_service_names:
        fail("Canonical Compose render contains a missing or unexpected service.")
    for component, service_names in COMPOSE_IMAGE_SERVICES.items():
        expected = payload["images"][component]["configuredRef"]
        for service_name in service_names:
            if services.get(service_name, {}).get("image") != expected:
                fail(f"Rendered Compose image for {service_name} does not match the manifest.")
    for service_name, expected in PINNED_EXTERNAL_IMAGES.items():
        if services.get(service_name, {}).get("image") != expected:
            fail(f"Rendered external image for {service_name} is not the reviewed digest.")


def parse_json_list(raw: str, resource_kind: str) -> list[dict[str, Any]]:
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as error:
        fail(f"Docker returned invalid {resource_kind} inspection JSON: {error}")
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        fail(f"Docker returned an invalid {resource_kind} inspection result.")
    return values


def discover_compose_service_containers(
    repo_root: Path,
    environment: dict[str, str],
    service_name: str,
    mounted_volume_names: set[str] | None = None,
) -> list[str]:
    raw = run_checked(
        [
            "docker", "container", "ls", "--all", "--quiet", "--no-trunc",
            "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT_NAME}",
            "--filter", f"label=com.docker.compose.service={service_name}",
        ],
        cwd=repo_root,
        environment=environment,
    )
    container_ids = raw.splitlines() if raw else []
    if len(container_ids) != len(set(container_ids)) or any(
        not CONTAINER_ID_RE.fullmatch(container_id) for container_id in container_ids
    ):
        fail(f"Docker returned a duplicate or invalid {service_name} container ID.")
    if not container_ids:
        return []

    inspected = parse_json_list(
        run_checked(
            ["docker", "container", "inspect", *container_ids],
            cwd=repo_root,
            environment=environment,
        ),
        "container",
    )
    inspected_by_id: dict[str, dict[str, Any]] = {}
    for value in inspected:
        container_id = value.get("Id")
        if not isinstance(container_id, str) or container_id in inspected_by_id:
            fail(f"Docker returned a missing or duplicate {service_name} inspection ID.")
        inspected_by_id[container_id] = value
    if set(inspected_by_id) != set(container_ids):
        fail(f"Docker container inspection did not match the {service_name} discovery set.")
    selected_container_ids = []
    for container_id in container_ids:
        inspected_container = inspected_by_id[container_id]
        config = inspected_container.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else None
        if not isinstance(labels, dict) or (
            labels.get("com.docker.compose.project") != COMPOSE_PROJECT_NAME
            or labels.get("com.docker.compose.service") != service_name
        ):
            fail(
                "Refusing to remove a container without the exact expected "
                f"{service_name} Compose labels."
            )
        if mounted_volume_names is not None:
            mounts = inspected_container.get("Mounts")
            if not isinstance(mounts, list) or any(
                not isinstance(mount, dict) for mount in mounts
            ):
                fail(f"Docker returned invalid {service_name} container mounts.")
            if not any(
                mount.get("Type") == "volume"
                and mount.get("Name") in mounted_volume_names
                for mount in mounts
            ):
                continue
        selected_container_ids.append(container_id)
    return selected_container_ids


def discover_retired_tailscale_volumes(
    repo_root: Path,
    environment: dict[str, str],
    logical_name: str,
) -> list[str]:
    raw = run_checked(
        [
            "docker", "volume", "ls", "--quiet",
            "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT_NAME}",
            "--filter", f"label=com.docker.compose.volume={logical_name}",
        ],
        cwd=repo_root,
        environment=environment,
    )
    volume_names = raw.splitlines() if raw else []
    if len(volume_names) != len(set(volume_names)) or any(
        not VOLUME_NAME_RE.fullmatch(volume_name) for volume_name in volume_names
    ):
        fail(f"Docker returned a duplicate or invalid retired {logical_name} volume name.")
    if not volume_names:
        return []

    inspected = parse_json_list(
        run_checked(
            ["docker", "volume", "inspect", *volume_names],
            cwd=repo_root,
            environment=environment,
        ),
        "volume",
    )
    inspected_by_name: dict[str, dict[str, Any]] = {}
    for value in inspected:
        volume_name = value.get("Name")
        if not isinstance(volume_name, str) or volume_name in inspected_by_name:
            fail("Docker returned a missing or duplicate retired volume inspection name.")
        inspected_by_name[volume_name] = value
    if set(inspected_by_name) != set(volume_names):
        fail(f"Docker volume inspection did not match the retired {logical_name} discovery set.")
    for volume_name in volume_names:
        labels = inspected_by_name[volume_name].get("Labels")
        if not isinstance(labels, dict) or (
            labels.get("com.docker.compose.project") != COMPOSE_PROJECT_NAME
            or labels.get("com.docker.compose.volume") != logical_name
        ):
            fail(
                "Refusing to remove a volume without the exact retired "
                f"{logical_name} Compose labels."
            )
    return volume_names


def discover_retired_tailscale_resources(
    repo_root: Path,
    environment: dict[str, str],
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """Resolve and inspect every resource before the first retirement mutation.

    The old API container also mounted tailscale-status. Removing that exact,
    stateless mount holder before deleting the volumes lets the release retain
    exec-style signal and exit behavior when it starts the replacement API.
    """

    tailscale_container_ids = discover_compose_service_containers(
        repo_root,
        environment,
        RETIRED_TAILSCALE_SERVICE,
    )
    volumes = {
        logical_name: discover_retired_tailscale_volumes(
            repo_root,
            environment,
            logical_name,
        )
        for logical_name in RETIRED_TAILSCALE_VOLUMES
    }
    legacy_api_container_ids = (
        discover_compose_service_containers(
            repo_root,
            environment,
            "api",
            set(volumes["tailscale-status"]),
        )
        if volumes["tailscale-status"]
        else []
    )
    return tailscale_container_ids, legacy_api_container_ids, volumes


def remove_retired_tailscale_mount_holders(
    repo_root: Path,
    environment: dict[str, str],
    tailscale_container_ids: list[str],
    legacy_api_container_ids: list[str],
) -> None:
    container_ids = [*tailscale_container_ids, *legacy_api_container_ids]
    if len(container_ids) != len(set(container_ids)):
        fail("Retired Tailscale mount-holder discovery returned a duplicate container.")
    if container_ids:
        run_checked(
            ["docker", "container", "rm", "--force", *container_ids],
            cwd=repo_root,
            environment=environment,
        )


def remove_retired_tailscale_volumes(
    repo_root: Path,
    environment: dict[str, str],
    volumes: dict[str, list[str]],
) -> int:
    removed_volume_count = 0
    for logical_name in RETIRED_TAILSCALE_VOLUMES:
        volume_names = volumes[logical_name]
        if volume_names:
            run_checked(
                ["docker", "volume", "rm", *volume_names],
                cwd=repo_root,
                environment=environment,
            )
            removed_volume_count += len(volume_names)
    return removed_volume_count


def run_command(args: argparse.Namespace) -> None:
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    profile_enabled, services = validate_release_command(command)
    repo_root = args.repo_root.resolve()
    manifest_path = args.manifest.resolve()
    payload, file_digest = verify_manifest(
        manifest_path,
        repo_root,
        required_mode=args.mode,
        require_clean=True,
        expected_manifest_digest=args.manifest_sha256,
    )
    environment = os.environ.copy()
    reject_compose_override_channels(repo_root, environment)
    for component, environment_variable in IMAGE_SPECS:
        environment[environment_variable] = payload["images"][component]["configuredRef"]
    environment["CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST"] = str(manifest_path)
    environment["CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256"] = file_digest
    verify_rendered_compose(payload, repo_root, environment)
    (
        retired_container_ids,
        legacy_api_container_ids,
        retired_volumes,
    ) = discover_retired_tailscale_resources(repo_root, environment)
    release_services = list(services)
    if (
        legacy_api_container_ids
        and release_services
        and "api" not in release_services
    ):
        # The retired API model mounted tailscale-status. A service-scoped first
        # upgrade must recreate API so Docker releases that named volume.
        release_services.append("api")
    release_command = canonical_compose_argv(
        repo_root,
        profile_enabled,
        release_services,
        ["up", "-d", "--no-build", "--pull", "never", "--remove-orphans"],
    )
    print(
        f"Verified {payload['mode']} release manifest {file_digest} for {payload['sourceCommit']}.",
        file=sys.stderr,
        flush=True,
    )
    remove_retired_tailscale_mount_holders(
        repo_root,
        environment,
        retired_container_ids,
        legacy_api_container_ids,
    )
    retired_volume_count = remove_retired_tailscale_volumes(
        repo_root,
        environment,
        retired_volumes,
    )
    print(
        "Retired legacy Tailscale resources: "
        f"{len(retired_container_ids)} sidecar container(s), "
        f"{len(legacy_api_container_ids)} API mount-holder(s), "
        f"{retired_volume_count} volume(s).",
        file=sys.stderr,
        flush=True,
    )
    try:
        os.chdir(repo_root)
        os.execvpe(release_command[0], release_command, environment)
    except OSError as error:
        fail(f"Could not execute release command {release_command[0]!r}: {error}")


def path_argument(value: str) -> Path:
    return Path(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Record and enforce exact, locally available release images."
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    record = subparsers.add_parser("record", help="Record exact local image IDs in a new manifest.")
    record.add_argument("--mode", choices=MODES, required=True)
    record.add_argument("--output", type=path_argument, required=True)
    record.add_argument("--repo-root", type=path_argument, default=Path.cwd())
    for component, _ in IMAGE_SPECS:
        option = re.sub(r"(?<!^)(?=[A-Z])", "-", component).lower()
        record.add_argument(f"--{option}-ref", dest=f"{component}_ref", required=True)
    record.set_defaults(handler=record_command)

    verify = subparsers.add_parser("verify", help="Verify manifest bytes, source, and local images.")
    verify.add_argument("--manifest", type=path_argument, required=True)
    verify.add_argument("--mode", choices=MODES)
    verify.add_argument(
        "--manifest-sha256",
        default=os.environ.get("CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256"),
        help="Detached sha256:<64-hex> digest retained in release evidence; mandatory in production.",
    )
    verify.add_argument("--repo-root", type=path_argument, default=Path.cwd())
    verify.set_defaults(handler=verify_command)

    run = subparsers.add_parser(
        "run",
        help="Verify, inject exact image refs, retire legacy networking, and run the release.",
    )
    run.add_argument("--manifest", type=path_argument, required=True)
    run.add_argument("--mode", choices=MODES, required=True)
    run.add_argument(
        "--manifest-sha256",
        default=os.environ.get("CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256"),
        help="Detached sha256:<64-hex> digest retained in release evidence; mandatory in production.",
    )
    run.add_argument("--repo-root", type=path_argument, default=Path.cwd())
    run.add_argument("command", nargs=argparse.REMAINDER)
    run.set_defaults(handler=run_command)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.handler(args)
    except ManifestError as error:
        print(f"release image manifest error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
