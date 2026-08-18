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
TOP_LEVEL_KEYS = {"schemaVersion", "mode", "sourceCommit", "images", "integrity"}
IMAGE_KEYS = {"environmentVariable", "configuredRef", "imageId"}
INTEGRITY_KEYS = {"algorithm", "payloadSha256"}


class ManifestError(RuntimeError):
    pass


def fail(message: str) -> NoReturn:
    raise ManifestError(message)


def run_checked(args: list[str], cwd: Path | None = None) -> str:
    try:
        completed = subprocess.run(
            args,
            cwd=cwd,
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


def validate_release_command(command: list[str]) -> None:
    if not command:
        fail("A command is required after '--'.")
    if "--build" in command:
        fail("Release commands must never use --build.")
    if len(command) >= 2 and command[0:2] == ["docker", "compose"]:
        if "--no-build" not in command:
            fail("docker compose release commands must include --no-build.")
        try:
            pull_index = command.index("--pull")
        except ValueError:
            fail("docker compose release commands must include --pull never.")
        if pull_index + 1 >= len(command) or command[pull_index + 1] != "never":
            fail("docker compose release commands must include --pull never.")


def run_command(args: argparse.Namespace) -> None:
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    validate_release_command(command)
    manifest_path = args.manifest.resolve()
    payload, file_digest = verify_manifest(
        manifest_path,
        args.repo_root.resolve(),
        required_mode=args.mode,
        require_clean=True,
        expected_manifest_digest=args.manifest_sha256,
    )
    environment = os.environ.copy()
    for component, environment_variable in IMAGE_SPECS:
        environment[environment_variable] = payload["images"][component]["configuredRef"]
    environment["CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST"] = str(manifest_path)
    environment["CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256"] = file_digest
    print(
        f"Verified {payload['mode']} release manifest {file_digest} for {payload['sourceCommit']}.",
        file=sys.stderr,
        flush=True,
    )
    try:
        os.execvpe(command[0], command, environment)
    except OSError as error:
        fail(f"Could not execute release command {command[0]!r}: {error}")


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
        help="Verify, inject exact image refs, and replace this process with a release command.",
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
