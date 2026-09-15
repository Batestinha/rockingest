#!/usr/bin/python3
"""Fixed signed-image import for the pinned recovery SSH account.

The state host streams a signed manifest followed by exactly one docker-save
archive. No registry credential, registry request or signing key is involved.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

RUNTIME = Path("/run/topomare/recovery-executor")
POLICY = Path("/etc/topomare/recovery-executor-local/policy.json")
TRUST = Path("/etc/topomare/recovery-executor-local/allowed-signers")
INSTALLED = Path("/usr/local/libexec/topomare-rockingest-local-recovery-image")
HASH = re.compile(r"[a-f0-9]{64}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}\Z")
MAX_ARCHIVE = 2 * 1024**3


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def command(args: list[str], **kwargs) -> bytes:
    if args[0] == "/usr/bin/docker":
        args = [args[0], "--host", "unix:///run/topomare/recovery-docker.sock", *args[1:]]
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600, **kwargs)
    require(result.returncode == 0, f"recovery command failed: {Path(args[0]).name}")
    return result.stdout


def root_file(path: Path, mode: int) -> None:
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0 and info.st_gid == 0
            and stat.S_IMODE(info.st_mode) == mode and path.resolve() == path, "recovery trust metadata drifted")


def policy() -> dict:
    root_file(POLICY, 0o444)
    root_file(TRUST, 0o444)
    value = json.loads(POLICY.read_bytes())
    require(set(value) == {"schemaVersion", "registry", "principal", "namespace", "allowedSignersSha256"}
            and value["schemaVersion"] == "rockingest.recovery-image-trust.v1"
            and re.fullmatch(r"(?:127\.0\.0\.1|169\.254\.74\.1):[1-9][0-9]{0,4}/topomare", value["registry"])
            and re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,79}", value["principal"])
            and value["namespace"] == "topomare-local-release-v1"
            and hashlib.sha256(TRUST.read_bytes()).hexdigest() == value["allowedSignersSha256"],
            "recovery image trust policy is invalid")
    return value


def validate_manifest(value: dict, reference: str, trust: dict) -> dict:
    require(isinstance(value, dict) and set(value) == {"schemaVersion", "reference", "source", "imageId",
            "archiveSha256", "archiveBytes", "kind"}, "invalid recovery image manifest")
    require(value["schemaVersion"] == "rockingest.recovery-image.v1" and value["reference"] == reference
            and isinstance(reference, str) and "@" in reference, "recovery image reference differs")
    repository, digest = reference.split("@", 1)
    # The commissioned 5055 endpoint changed only its host-local address. Both
    # exact immutable names remain valid under this same signer, including
    # old cached receipts checked while staging a new image. Other ports and
    # namespaces retain their original exact policy with no alias expansion.
    registries = {trust["registry"]}
    aliases = {"127.0.0.1:5055/topomare", "169.254.74.1:5055/topomare"}
    if trust["registry"] in aliases:
        registries.update(aliases)
    repositories = {registry + "/rockingest-database" for registry in registries}
    repositories.add("ghcr.io/batestinha/rockingest-database")
    require(repository in repositories
            and DIGEST.fullmatch(digest) and DIGEST.fullmatch(value["imageId"])
            and HASH.fullmatch(value["archiveSha256"]), "untrusted recovery image identity")
    source = value["source"]
    require(isinstance(source, dict) and set(source) == {"commit", "tree"}
            and all(isinstance(v, str) and COMMIT.fullmatch(v) for v in source.values()), "invalid recovery source identity")
    require(type(value["archiveBytes"]) is int and 0 < value["archiveBytes"] <= MAX_ARCHIVE,
            "recovery image archive exceeds its fixed limit")
    require(value["kind"] in {"local_build", "retained_legacy"}
            and (value["kind"] == "retained_legacy") == repository.startswith("ghcr.io/"),
            "recovery image receipt kind differs from its repository")
    return value


def verify_signature(envelope: dict, reference: str, trust: dict, directory: Path) -> dict:
    require(isinstance(envelope, dict) and set(envelope) == {"manifest", "signature"}, "invalid signed image envelope")
    value = validate_manifest(envelope["manifest"], reference, trust)
    signature = envelope["signature"]
    require(isinstance(signature, str) and len(signature) < 4096 and signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
            and signature.endswith("-----END SSH SIGNATURE-----\n"), "invalid image signature encoding")
    signature_file = directory / "image.sig"
    signature_file.write_text(signature)
    command(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(TRUST), "-I", trust["principal"],
             "-n", trust["namespace"], "-s", str(signature_file)], input=canonical(value))
    return value


def verify_archive(archive: Path, value: dict) -> None:
    hasher = hashlib.sha256()
    with archive.open("rb") as source:
        for chunk in iter(lambda: source.read(1024**2), b""):
            hasher.update(chunk)
    require(archive.stat().st_size == value["archiveBytes"] and hasher.hexdigest() == value["archiveSha256"],
            "recovery image archive changed")
    with tarfile.open(archive, mode="r:") as contents:
        names: set[str] = set()
        for count, member in enumerate(contents):
            require(count < 100000 and member.name not in names and not member.name.startswith("/")
                    and ".." not in Path(member.name).parts and (member.isfile() or member.isdir()),
                    "unsafe or duplicate image archive entry")
            names.add(member.name)
        manifest = contents.getmember("manifest.json")
        require(manifest.isfile() and manifest.size <= 16384, "invalid docker-save manifest")
        images = json.load(contents.extractfile(manifest))
        require(isinstance(images, list) and len(images) == 1, "image archive must contain exactly one image")
        config = contents.getmember(images[0]["Config"])
        require(config.isfile() and config.size <= 1024**2, "invalid image configuration")
        config_bytes = contents.extractfile(config).read()
        require("sha256:" + hashlib.sha256(config_bytes).hexdigest() == value["imageId"], "image configuration digest differs")


def validate_loaded(value: dict) -> None:
    images = json.loads(command(["/usr/bin/docker", "image", "inspect", value["imageId"]]))
    require(len(images) == 1 and images[0]["Id"] == value["imageId"] and images[0]["Os"] == "linux"
            and images[0]["Architecture"] == "amd64", "loaded image identity differs")
    if value["kind"] == "local_build":
        labels = images[0]["Config"].get("Labels") or {}
        require(labels.get("org.opencontainers.image.revision") == value["source"]["commit"]
                and labels.get("de.topomare.source.tree") == value["source"]["tree"], "loaded image source labels differ")


def read_receipt(cache: Path) -> dict:
    descriptor = os.open(cache, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 16384,
                "cached image receipt has unsafe metadata")
        value = source.read(16385)
    require(len(value) <= 16384, "cached image receipt exceeds its limit")
    return json.loads(value)


def cached(reference: str, trust: dict, directory: Path) -> str:
    cache = RUNTIME / "images" / (hashlib.sha256(reference.encode()).hexdigest() + ".json")
    manifest = verify_signature(read_receipt(cache), reference, trust, directory)
    validate_loaded(manifest)
    os.utime(cache, None)
    return manifest["imageId"]


def stage(reference: str, trust: dict, directory: Path) -> str:
    header = sys.stdin.buffer.readline(16385)
    require(header.endswith(b"\n") and len(header) <= 16384, "signed image header exceeds its fixed limit")
    envelope = json.loads(header)
    value = verify_signature(envelope, reference, trust, directory)
    available = next(int(line.split()[1]) * 1024 for line in Path("/proc/meminfo").read_text().splitlines()
                     if line.startswith("MemAvailable:"))
    require(available > 2 * value["archiveBytes"] + 1536 * 1024**2, "insufficient memory for signed image import")
    archive = directory / "image.tar"
    remaining = value["archiveBytes"]
    with archive.open("xb") as output:
        while remaining:
            chunk = sys.stdin.buffer.read(min(1024**2, remaining))
            require(bool(chunk), "recovery image archive was truncated")
            output.write(chunk)
            remaining -= len(chunk)
    require(sys.stdin.buffer.read(1) == b"", "unexpected bytes after the signed image")
    verify_archive(archive, value)
    cache = RUNTIME / "images"
    cache.mkdir(mode=0o700, exist_ok=True)
    # This cache is tmpfs and contains only receipts this fixed consumer has
    # authenticated. Keep the two most recently used database images.
    receipts = sorted(cache.glob("*.json"), key=lambda item: item.stat().st_mtime)
    require(len(receipts) <= 2, "recovery image cache has unexpected entries")
    authenticated = []
    for receipt in receipts:
        previous = read_receipt(receipt)
        authenticated.append((receipt, verify_signature(previous, previous["manifest"]["reference"], trust, directory)))
    if len(authenticated) == 2 and all(old["reference"] != reference for _, old in authenticated):
        receipt, old = authenticated[0]
        # Two published references can share the same image configuration.
        # Removing that image must never invalidate another retained receipt.
        retained_ids = {entry["imageId"] for _, entry in authenticated[1:]} | {value["imageId"]}
        if old["imageId"] not in retained_ids:
            command(["/usr/bin/docker", "image", "rm", old["imageId"]])
        receipt.unlink()
    with archive.open("rb") as source:
        command(["/usr/bin/docker", "image", "load", "--quiet"], stdin=source)
    validate_loaded(value)
    temporary = cache / (hashlib.sha256(reference.encode()).hexdigest() + ".partial")
    temporary.write_bytes(canonical(envelope))
    os.replace(temporary, temporary.with_suffix(".json"))
    return value["imageId"]


def main() -> None:
    require(os.getuid() == 62013 and os.getgid() == 62013 and len(sys.argv) == 3, "fixed recovery account and arguments required")
    root_file(INSTALLED, 0o555)
    require(Path(__file__).resolve() == INSTALLED, "recovery importer must be the installed consumer")
    info = RUNTIME.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 62013 and info.st_gid == 62013
            and stat.S_IMODE(info.st_mode) == 0o700 and RUNTIME.resolve() == RUNTIME
            and command(["/usr/bin/findmnt", "-T", str(RUNTIME), "-no", "FSTYPE"]).strip() == b"tmpfs",
            "recovery input must use its private tmpfs")
    operation, reference = sys.argv[1:]
    require(operation in {"stage", "resolve"}, "unknown image operation")
    trust = policy()
    directory = Path(tempfile.mkdtemp(prefix="signed-image-", dir=RUNTIME))
    try:
        result = stage(reference, trust, directory) if operation == "stage" else cached(reference, trust, directory)
        print(result)
    finally:
        shutil.rmtree(directory)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, tarfile.TarError):
        # Do not echo untrusted JSON, signature bytes or streamed data.
        print("signed recovery image validation failed", file=sys.stderr)
        sys.exit(65)
