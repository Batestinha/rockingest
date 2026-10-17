from __future__ import annotations

import json
import fcntl
import hashlib
import os
import signal
import stat
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CODEX_CHILD_UID = 62010
DEFAULT_CODEX_CHILD_GID = 62010
MAX_POSIX_ID = 2_147_483_647
MAX_CODEX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_CODEX_AUTH_BYTES = 1024 * 1024
CANONICAL_CODEX_AUTH_FILE = Path(
    "/etc/topomare/rockingest/secrets/codex-subscription/auth.json"
)
CODEX_REVIEW_PERMISSION_PROFILE = "rockingest-read-only-review"

# Controller, database, GitHub, Platform, RockDB, API-key, and proxy
# credentials are deliberately absent. ChatGPT authentication exists only in
# the disposable CODEX_HOME/auth.json and is denied to model-invoked tools.
CODEX_CHILD_ENVIRONMENT_KEYS = (
    "PATH",
    "HOME",
    "TMP",
    "TEMP",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_COLLATE",
    "LC_MESSAGES",
    "LC_MONETARY",
    "LC_NUMERIC",
    "LC_TIME",
)

_STAGED_AUTH_BASELINES: dict[str, tuple[str, str, Path, int, int]] = {}


@dataclass(frozen=True)
class CodexChildProcessConfig:
    uid: int
    gid: int
    environment: dict[str, str]


@dataclass(frozen=True)
class ValidatedCodexAuth:
    payload: bytes
    account_id: str
    sha256: str


def _positive_posix_id(name: str, value: str | None, default: int) -> int:
    raw = str(default) if value is None else value
    if not raw.isascii() or not raw.isdecimal() or raw.startswith("0"):
        raise RuntimeError(f"{name} must be one positive decimal POSIX identifier")
    parsed = int(raw)
    if parsed <= 0 or parsed > MAX_POSIX_ID:
        raise RuntimeError(f"{name} must be between 1 and {MAX_POSIX_ID}")
    return parsed


def codex_child_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    source = os.environ if source is None else source
    return {
        name: value
        for name in CODEX_CHILD_ENVIRONMENT_KEYS
        if (value := source.get(name)) is not None
    }


def codex_child_process_config(
    source: Mapping[str, str] | None = None,
    *,
    parent_uid: int | None = None,
    parent_gid: int | None = None,
) -> CodexChildProcessConfig:
    source = os.environ if source is None else source
    uid = _positive_posix_id("CODEX_CHILD_UID", source.get("CODEX_CHILD_UID"), DEFAULT_CODEX_CHILD_UID)
    gid = _positive_posix_id("CODEX_CHILD_GID", source.get("CODEX_CHILD_GID"), DEFAULT_CODEX_CHILD_GID)
    effective_parent_uid = os.geteuid() if parent_uid is None else parent_uid
    effective_parent_gid = os.getegid() if parent_gid is None else parent_gid
    if uid == effective_parent_uid or gid == effective_parent_gid:
        raise RuntimeError("Codex must run as a distinct child UID and GID")
    if effective_parent_uid != 0:
        raise RuntimeError("The Codex controller must run as root before dropping to the child UID/GID")
    return CodexChildProcessConfig(
        uid=uid,
        gid=gid,
        environment=codex_child_environment(source),
    )


def codex_popen_kwargs(config: CodexChildProcessConfig) -> dict[str, object]:
    return {
        "env": dict(config.environment),
        "user": config.uid,
        "group": config.gid,
        "extra_groups": (),
        "umask": 0o077,
    }


def _read_regular_file_no_follow(path: Path, *, max_bytes: int) -> tuple[bytes, os.stat_result]:
    before = path.lstat()
    if path.is_symlink() or not stat.S_ISREG(before.st_mode):
        raise RuntimeError("Codex auth must be a regular non-symlink file")
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise RuntimeError("Codex auth changed before it was opened")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        if (
            len(payload) != before.st_size
            or after.st_size != before.st_size
            or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
        ):
            raise RuntimeError("Codex auth changed while it was read")
        return payload, before
    finally:
        os.close(descriptor)


def validate_codex_auth_file(
    path: Path,
    *,
    expected_uid: int = 0,
    expected_gid: int = 0,
    expected_mode: int = 0o400,
) -> ValidatedCodexAuth:
    """Validate a canonical, bounded ChatGPT cache without exposing its data."""

    lexical = Path(os.path.abspath(path))
    try:
        canonical = path.resolve(strict=True)
    except (FileNotFoundError, RuntimeError) as error:
        raise RuntimeError("Codex subscription auth is unavailable") from error
    if lexical != canonical:
        raise RuntimeError("Codex subscription auth path must be canonical and symlink-free")
    payload, metadata = _read_regular_file_no_follow(path, max_bytes=MAX_CODEX_AUTH_BYTES)
    if metadata.st_uid != expected_uid or metadata.st_gid != expected_gid:
        raise RuntimeError("Codex subscription auth has an unexpected owner")
    if stat.S_IMODE(metadata.st_mode) != expected_mode or metadata.st_nlink != 1:
        raise RuntimeError("Codex subscription auth must have one link and the exact private mode")
    if not 0 < metadata.st_size <= MAX_CODEX_AUTH_BYTES:
        raise RuntimeError("Codex subscription auth has an invalid size")
    try:
        document = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("Codex subscription auth is malformed") from error
    if not isinstance(document, dict) or document.get("auth_mode") != "chatgpt":
        raise RuntimeError("Codex subscription auth must use ChatGPT login")
    if document.get("OPENAI_API_KEY") not in (None, ""):
        raise RuntimeError("OpenAI API-key authentication is forbidden")
    tokens = document.get("tokens")
    account_id = tokens.get("account_id") if isinstance(tokens, dict) else None
    if (
        not isinstance(account_id, str)
        or not 1 <= len(account_id) <= 200
        or any(ord(character) < 0x21 or ord(character) > 0x7E for character in account_id)
    ):
        raise RuntimeError("Codex subscription auth has no stable account identity")
    return ValidatedCodexAuth(
        payload=payload,
        account_id=account_id,
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def _canonical_subscription_auth_path(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit
    configured = os.environ.get("CODEX_SUBSCRIPTION_AUTH_FILE", "")
    if configured != str(CANONICAL_CODEX_AUTH_FILE):
        raise RuntimeError("CODEX_SUBSCRIPTION_AUTH_FILE must be the fixed reviewed path")
    return CANONICAL_CODEX_AUTH_FILE


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise RuntimeError("Codex auth copy made no progress")
        view = view[written:]


def stage_codex_home(
    config: CodexChildProcessConfig,
    runtime_root: Path,
    *,
    canonical_auth_path: Path | None = None,
    expected_auth_uid: int = 0,
    expected_auth_gid: int = 0,
) -> dict[str, str]:
    """Create a disposable home containing one validated ChatGPT auth cache."""

    canonical_auth = _canonical_subscription_auth_path(canonical_auth_path)
    validated = validate_codex_auth_file(
        canonical_auth,
        expected_uid=expected_auth_uid,
        expected_gid=expected_auth_gid,
    )
    child_home = runtime_root / "home"
    child_codex_home = child_home / ".codex"
    child_tmp = runtime_root / "tmp"
    # Root-owned searchable parents let the controller reclaim only .codex
    # after child reaping without granting the child access elsewhere.
    runtime_root.mkdir(mode=0o711)
    child_home.mkdir(mode=0o711)
    # mkdir applies the controller's umask. The auto-patch worker uses 077,
    # so set traversal rights explicitly before dropping to the child UID.
    runtime_root.chmod(0o711)
    child_home.chmod(0o711)
    child_codex_home.mkdir(mode=0o700)
    child_tmp.mkdir(mode=0o700)
    auth_path = child_codex_home / "auth.json"
    descriptor = os.open(
        auth_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    try:
        _write_all(descriptor, validated.payload)
        os.fsync(descriptor)
        os.fchmod(descriptor, 0o600)
        os.fchown(descriptor, config.uid, config.gid)
    finally:
        os.close(descriptor)
    os.chown(child_codex_home, config.uid, config.gid, follow_symlinks=False)
    os.chown(child_tmp, config.uid, config.gid, follow_symlinks=False)
    _STAGED_AUTH_BASELINES[str(child_codex_home)] = (
        validated.account_id,
        validated.sha256,
        canonical_auth,
        expected_auth_uid,
        expected_auth_gid,
    )
    environment = dict(config.environment)
    environment.update(
        {
            "HOME": str(child_home),
            "CODEX_HOME": str(child_codex_home),
            "TMP": str(child_tmp),
            "TEMP": str(child_tmp),
            "TMPDIR": str(child_tmp),
        }
    )
    return environment


def synchronize_refreshed_codex_auth(
    environment: Mapping[str, str],
    config: CodexChildProcessConfig,
) -> bool:
    """Crash-safely persist a valid same-account cache after child reaping."""

    raw_home = environment.get("CODEX_HOME", "")
    baseline = _STAGED_AUTH_BASELINES.pop(raw_home, None)
    if baseline is None:
        raise RuntimeError("Codex auth synchronization has no staged baseline")
    expected_account_id, expected_sha256, canonical_auth, canonical_uid, canonical_gid = baseline
    codex_home = Path(raw_home)
    home_metadata = codex_home.lstat()
    if codex_home.is_symlink() or not stat.S_ISDIR(home_metadata.st_mode):
        raise RuntimeError("Disposable CODEX_HOME was replaced")
    if home_metadata.st_uid != config.uid or home_metadata.st_gid != config.gid:
        raise RuntimeError("Disposable CODEX_HOME owner changed")
    os.chown(codex_home, os.geteuid(), os.getegid(), follow_symlinks=False)
    os.chmod(codex_home, 0o700, follow_symlinks=False)
    # Current Codex releases create disposable SQLite state, skills, logs, and
    # shell snapshot entries even with --ephemeral. They are reclaimed with the
    # rest of the isolated tree after the child is reaped. Only auth.json is
    # eligible for synchronization into the canonical credential store.
    refreshed_path = codex_home / "auth.json"
    refreshed_metadata = refreshed_path.lstat()
    if (
        refreshed_path.is_symlink()
        or not stat.S_ISREG(refreshed_metadata.st_mode)
        or refreshed_metadata.st_uid != config.uid
        or refreshed_metadata.st_gid != config.gid
        or refreshed_metadata.st_nlink != 1
    ):
        raise RuntimeError("Refreshed Codex auth cache is unsafe")
    os.chown(refreshed_path, os.geteuid(), os.getegid(), follow_symlinks=False)
    os.chmod(refreshed_path, 0o400, follow_symlinks=False)
    refreshed = validate_codex_auth_file(
        refreshed_path,
        expected_uid=os.geteuid(),
        expected_gid=os.getegid(),
    )
    lock_path=canonical_auth.with_name('.'+canonical_auth.name+'.refresh.lock')
    lock_fd=os.open(lock_path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        metadata=os.fstat(lock_fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink!=1 or metadata.st_uid!=canonical_uid or metadata.st_mode&0o077:
            raise RuntimeError("Codex refresh lock is unsafe")
        fcntl.flock(lock_fd,fcntl.LOCK_EX)
        current = validate_codex_auth_file(
            canonical_auth,
            expected_uid=canonical_uid,
            expected_gid=canonical_gid,
        )
        if current.account_id != expected_account_id:
            raise RuntimeError("Canonical Codex auth changed during the invocation")
        if refreshed.account_id != expected_account_id:
            raise RuntimeError("Refreshed Codex auth changed account identity")
        # A same-account concurrent refresh is already authoritative. Preserve it
        # and let this completed response succeed without overwriting newer tokens.
        if current.sha256 != expected_sha256 or refreshed.sha256 == current.sha256:
            return False

        parent = canonical_auth.parent
        descriptor, raw_temporary = tempfile.mkstemp(prefix=".auth-refresh-", dir=parent)
        temporary = Path(raw_temporary)
        try:
            os.fchmod(descriptor, 0o400)
            os.fchown(descriptor, canonical_uid, canonical_gid)
            _write_all(descriptor, refreshed.payload)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, canonical_auth)
            directory_descriptor = os.open(parent, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            temporary.unlink(missing_ok=True)
        validate_codex_auth_file(
            canonical_auth,
            expected_uid=canonical_uid,
            expected_gid=canonical_gid,
        )
        return True
    finally:
        os.close(lock_fd)


def create_child_handoff_file(
    parent: Path,
    config: CodexChildProcessConfig,
    *,
    prefix: str = "codex-output-",
    suffix: str = ".txt",
) -> Path:
    descriptor, raw_path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=parent)
    try:
        # Apply the private mode while the controller still owns the file.
        # The hardened controller has CAP_CHOWN but deliberately lacks
        # CAP_FOWNER, so chmod cannot follow the ownership transfer.
        os.fchmod(descriptor, 0o600)
        os.fchown(descriptor, config.uid, config.gid)
    finally:
        os.close(descriptor)
    return Path(raw_path)


def read_child_handoff_file(
    path: Path,
    config: CodexChildProcessConfig,
    *,
    max_bytes: int = MAX_CODEX_OUTPUT_BYTES,
) -> bytes:
    before_path = path.lstat()
    if not stat.S_ISREG(before_path.st_mode) or path.is_symlink():
        raise RuntimeError("Codex output handoff is not a regular file")
    if before_path.st_uid != config.uid or before_path.st_gid != config.gid:
        raise RuntimeError("Codex output handoff has an unexpected owner")
    if before_path.st_nlink != 1 or stat.S_IMODE(before_path.st_mode) & 0o077:
        raise RuntimeError("Codex output handoff is accessible outside the child owner")
    if before_path.st_size <= 0 or before_path.st_size > max_bytes:
        raise RuntimeError("Codex output handoff has an invalid size")
    # The root controller intentionally lacks DAC override. CAP_CHOWN lets it
    # reclaim the handoff after all child processes are reaped, then read it.
    os.chown(path, os.geteuid(), os.getegid(), follow_symlinks=False)
    os.chmod(path, 0o600, follow_symlinks=False)
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise RuntimeError("Codex output handoff is not a regular file")
        if (before.st_dev, before.st_ino, before.st_size) != (
            before_path.st_dev,
            before_path.st_ino,
            before_path.st_size,
        ):
            raise RuntimeError("Codex output handoff changed before it was read")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        if len(payload) != before.st_size or after.st_size != before.st_size:
            raise RuntimeError("Codex output handoff changed while it was read")
        return payload
    finally:
        os.close(descriptor)


def reclaim_codex_tree(root: Path) -> None:
    """Reclaim a child-owned disposable tree using only CAP_CHOWN."""

    if not root.exists():
        return

    def reclaim(path: Path) -> None:
        path_stat = path.lstat()
        if path.is_symlink():
            return
        os.chown(path, os.geteuid(), os.getegid(), follow_symlinks=False)
        if stat.S_ISDIR(path_stat.st_mode):
            os.chmod(path, 0o700, follow_symlinks=False)
            for child_path in path.iterdir():
                reclaim(child_path)
        elif stat.S_ISREG(path_stat.st_mode):
            os.chmod(path, 0o600, follow_symlinks=False)
        else:
            raise RuntimeError(f"Unsupported node in disposable Codex tree: {path}")

    reclaim(root)


@contextmanager
def disposable_codex_directory(*, prefix: str) -> Iterator[Path]:
    """Create a temp tree and reclaim child-owned nodes before deletion."""

    with tempfile.TemporaryDirectory(prefix=prefix) as temp_dir:
        root = Path(temp_dir)
        try:
            yield root
        finally:
            reclaim_codex_tree(root)


def copy_storage_file_into_workspace(
    storage_root: Path,
    storage_path: Path,
    destination: Path,
    *,
    max_bytes: int | None = None,
) -> None:
    """Copy one canonical, non-symlink storage file through open descriptors."""

    lexical_root = Path(os.path.abspath(storage_root))
    canonical_root = storage_root.resolve(strict=True)
    if lexical_root != canonical_root or not canonical_root.is_dir():
        raise RuntimeError("STORAGE_DIR must be a canonical real directory")
    lexical_source = Path(os.path.abspath(storage_path))
    source_descriptor = os.open(storage_path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    destination_descriptor: int | None = None
    destination_created = False
    try:
        source_stat = os.fstat(source_descriptor)
        canonical_source = Path(f"/proc/self/fd/{source_descriptor}").resolve(strict=True)
        try:
            relative_source = canonical_source.relative_to(canonical_root)
        except ValueError as error:
            raise RuntimeError("Storage evidence resolved outside STORAGE_DIR") from error
        if relative_source == Path(".") or canonical_source != lexical_source:
            raise RuntimeError("Storage evidence must not traverse symbolic links")
        if not stat.S_ISREG(source_stat.st_mode):
            raise RuntimeError("Storage evidence must be a regular file")
        if max_bytes is not None and (max_bytes <= 0 or source_stat.st_size > max_bytes):
            raise RuntimeError("Storage evidence exceeds bounded staging bytes")

        destination_descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
        destination_created = True
        copied_bytes = 0
        while chunk := os.read(source_descriptor, 1024 * 1024):
            copied_bytes += len(chunk)
            if max_bytes is not None and copied_bytes > max_bytes:
                raise RuntimeError("Storage evidence grew beyond bounded staging bytes")
            view = memoryview(chunk)
            while view:
                written = os.write(destination_descriptor, view)
                view = view[written:]
        os.fchmod(destination_descriptor, 0o600)
        after = os.fstat(source_descriptor)
        if after.st_size != source_stat.st_size or after.st_mtime_ns != source_stat.st_mtime_ns or copied_bytes != source_stat.st_size:
            raise RuntimeError("Storage evidence changed while staging")
    except Exception:
        if destination_descriptor is not None:
            os.close(destination_descriptor)
            destination_descriptor = None
        if destination_created:
            destination.unlink(missing_ok=True)
        raise
    finally:
        if destination_descriptor is not None:
            os.close(destination_descriptor)
        os.close(source_descriptor)


def codex_review_permission_profile_override(
    codex_home: Path,
    canonical_auth_path: Path = CANONICAL_CODEX_AUTH_FILE,
    scratch: Path | None = None,
) -> str:
    resolved_home = codex_home.resolve(strict=True)
    # bwrap cannot create a mount point below the root-owned staged home.
    # Deny its existing disposable root, which covers the auth cache and lets
    # the sandbox initialize while the Codex process can still authenticate.
    isolated_auth_root = resolved_home.parents[2]
    canonical_parent = Path(os.path.abspath(canonical_auth_path.parent))
    grants = {str(isolated_auth_root): "deny", str(canonical_parent): "deny"}
    if scratch is not None:
        resolved_scratch = scratch.resolve(strict=True)
        if (resolved_scratch != Path(os.path.abspath(scratch)) or not scratch.is_dir()
                or any(resolved_scratch.is_relative_to(root) or root.is_relative_to(resolved_scratch)
                       for root in (isolated_auth_root, canonical_parent))):
            raise RuntimeError("Codex image scratch must be separate from protected auth roots")
        grants[str(resolved_scratch)] = "write"
    filesystem = ", ".join(f"{json.dumps(path)}={json.dumps(access)}" for path, access in grants.items())
    return (
        f"permissions.{CODEX_REVIEW_PERMISSION_PROFILE}="
        "{ extends=\":read-only\", "
        f"filesystem={{ {filesystem} }}, "
        "network={ enabled=false } }"
    )


def codex_review_exec_args(
    command: list[str],
    *,
    cwd: Path,
    output_path: Path,
    codex_home: Path,
    model: str,
    reasoning_effort: str | None = None,
    canonical_auth_path: Path = CANONICAL_CODEX_AUTH_FILE,
    output_schema: Path | None = None,
    images: tuple[Path, ...] = (),
    scratch: Path | None = None,
) -> list[str]:
    args = [
        *command,
        "--ask-for-approval",
        "never",
        "exec",
        "--ignore-user-config",
        "--strict-config",
        "--json",
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'shell_environment_policy={ inherit="all" }',
        "-c",
        'allow_login_shell=false',
        "-c",
        'features.shell_snapshot=false',
        "-c",
        f'default_permissions="{CODEX_REVIEW_PERMISSION_PROFILE}"',
        "-c",
        codex_review_permission_profile_override(codex_home, canonical_auth_path, scratch),
        "--ephemeral",
        "--skip-git-repo-check",
        "-C",
        str(cwd),
        "--output-last-message",
        str(output_path),
    ]
    args.extend(["-m", model])
    if reasoning_effort is not None:
        args.extend(["-c", f'model_reasoning_effort="{reasoning_effort}"'])
    if output_schema is not None:
        args.extend(["--output-schema", str(output_schema)])
    for image in images:
        args.extend(["--image", str(image)])
    args.append("-")
    return args


def child_uid_process_ids(uid: int, *, proc_root: Path = Path("/proc")) -> list[int]:
    """List non-zombie processes carrying the dedicated untrusted UID."""

    process_ids: list[int] = []
    for entry in proc_root.iterdir():
        if not entry.name.isascii() or not entry.name.isdecimal():
            continue
        try:
            status_text = (entry / "status").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as error:
            raise RuntimeError(
                f"Cannot inspect process {entry.name} while enforcing the child-UID boundary"
            ) from error
        process_uids: set[int] = set()
        state = ""
        for line in status_text.splitlines():
            if line.startswith("Uid:"):
                process_uids = {
                    int(value)
                    for value in line.removeprefix("Uid:").split()
                    if value.isascii() and value.isdecimal()
                }
            elif line.startswith("State:"):
                state = line.removeprefix("State:").strip()[:1]
        if uid in process_uids and state != "Z":
            process_ids.append(int(entry.name))
    return sorted(process_ids)


def reap_child_uid_processes(
    uid: int,
    *,
    timeout_seconds: float = 3.0,
    proc_root: Path = Path("/proc"),
) -> bool:
    """Stop and kill every survivor for the private namespace's child UID."""

    if uid <= 0 or uid == os.geteuid():
        raise RuntimeError("The reaped child UID must be positive and distinct from the controller UID")
    deadline = time.monotonic() + timeout_seconds
    while True:
        process_ids = child_uid_process_ids(uid, proc_root=proc_root)
        if not process_ids:
            return True
        for process_id in process_ids:
            try:
                os.kill(process_id, signal.SIGSTOP)
            except (PermissionError, ProcessLookupError):
                pass
        for process_id in child_uid_process_ids(uid, proc_root=proc_root):
            try:
                os.kill(process_id, signal.SIGKILL)
            except (PermissionError, ProcessLookupError):
                pass
        if time.monotonic() >= deadline:
            return not child_uid_process_ids(uid, proc_root=proc_root)
        time.sleep(0.02)


def require_child_uid_reaped(config: CodexChildProcessConfig) -> None:
    """Terminate the controller if post-invocation UID cleanup cannot be proven."""

    try:
        if reap_child_uid_processes(config.uid):
            return
        detail = f"UID {config.uid} survived process-group and UID cleanup"
    except Exception as error:
        detail = f"UID {config.uid} cleanup could not be proven: {error}"
    print(f"Security boundary failure: {detail}", file=sys.stderr, flush=True)
    os._exit(70)


def prepare_codex_workspace(
    workspace: Path,
    config: CodexChildProcessConfig,
    *,
    writable: bool,
) -> None:
    """Give the child only the intended disposable workspace authority.

    Symlinks are never followed or relabelled. Callers must only use this for
    disposable workspaces; protected controller paths belong outside the tree.
    """

    root = workspace.resolve(strict=True)
    if workspace.is_symlink() or not root.is_dir():
        raise RuntimeError(f"Codex workspace must be a real directory: {workspace}")

    # subprocess applies cwd before dropping to the child UID. The hardened
    # root controller lacks DAC override, so keep traversal-only access for
    # that pre-drop chdir while leaving directory listing and file reads private.
    directory_owner_bits = (
        stat.S_IRUSR | stat.S_IXUSR | stat.S_IXOTH | (stat.S_IWUSR if writable else 0)
    )
    file_owner_bits = stat.S_IRUSR | (stat.S_IWUSR if writable else 0)

    # Transfer descendants before their parents. The controller intentionally
    # lacks DAC override, so handing off a 0700 parent first would prevent it
    # from reaching the remaining nodes even though it retains CAP_CHOWN.
    paths = sorted(
        (path for path in root.rglob("*") if not path.is_symlink()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    paths.append(root)
    controller_uid = os.geteuid()
    prepared_paths: list[tuple[Path, os.stat_result]] = []
    for path in paths:
        path_stat = path.lstat()
        if not (stat.S_ISDIR(path_stat.st_mode) or stat.S_ISREG(path_stat.st_mode)):
            raise RuntimeError(f"Unsupported node in Codex workspace: {path}")
        if path_stat.st_uid != controller_uid:
            raise RuntimeError(f"Codex workspace must be controller-owned before handoff: {path}")
        prepared_paths.append((path, path_stat))

    for path, path_stat in prepared_paths:
        if stat.S_ISDIR(path_stat.st_mode):
            mode = directory_owner_bits
        else:
            mode = file_owner_bits | (path_stat.st_mode & stat.S_IXUSR)
        # The documented controller retains CAP_CHOWN but not CAP_FOWNER.
        # Apply the final mode while it still owns the node, then transfer it.
        os.chmod(path, mode, follow_symlinks=False)
        os.chown(path, config.uid, config.gid, follow_symlinks=False)
