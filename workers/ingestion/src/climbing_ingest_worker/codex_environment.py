from __future__ import annotations

import json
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


DEFAULT_CODEX_CHILD_UID = 10002
DEFAULT_CODEX_CHILD_GID = 10002
MAX_POSIX_ID = 2_147_483_647
MAX_CODEX_AUTH_BYTES = 16 * 1024 * 1024
MAX_CODEX_OUTPUT_BYTES = 16 * 1024 * 1024
CODEX_REVIEW_PERMISSION_PROFILE = "rockdev-read-only-review"

# Codex authentication is read from CODEX_HOME. Controller/database credentials
# are deliberately absent: this list is the complete child environment.
CODEX_CHILD_ENVIRONMENT_KEYS = (
    "PATH",
    "HOME",
    "CODEX_HOME",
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
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


@dataclass(frozen=True)
class CodexChildProcessConfig:
    uid: int
    gid: int
    environment: dict[str, str]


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


def _child_mode_bits(path_stat: os.stat_result, config: CodexChildProcessConfig) -> int:
    mode = stat.S_IMODE(path_stat.st_mode)
    if path_stat.st_uid == config.uid:
        return (mode >> 6) & 0o7
    if path_stat.st_gid == config.gid:
        return (mode >> 3) & 0o7
    return mode & 0o7


def stage_codex_home(
    config: CodexChildProcessConfig,
    runtime_root: Path,
) -> dict[str, str]:
    """Copy controller-only auth into one disposable child-owned Codex home.

    User configuration is deliberately not copied. The matching exec argv must
    also use ``--ignore-user-config`` and deny this staged CODEX_HOME to tools.
    """

    raw_source = config.environment.get("CODEX_HOME")
    if not raw_source:
        raise RuntimeError("CODEX_HOME must identify the controller-only Codex credential source")
    source_home = Path(raw_source)
    source_stat = source_home.lstat()
    if source_home.is_symlink() or not stat.S_ISDIR(source_stat.st_mode):
        raise RuntimeError("CODEX_HOME must be a real controller-owned directory")
    if source_stat.st_uid == config.uid or _child_mode_bits(source_stat, config) & stat.S_IWOTH:
        raise RuntimeError("The Codex credential source must not be controlled by the child UID")

    source_auth = source_home / "auth.json"
    try:
        source_auth_stat = source_auth.lstat()
    except FileNotFoundError as error:
        raise RuntimeError("CODEX_HOME does not contain auth.json") from error
    child_bits = _child_mode_bits(source_auth_stat, config)
    if source_auth.is_symlink() or not stat.S_ISREG(source_auth_stat.st_mode):
        raise RuntimeError("Codex auth input must be a regular file")
    if source_auth_stat.st_uid == config.uid or child_bits & (stat.S_IROTH | stat.S_IWOTH):
        raise RuntimeError("Codex auth input must remain controller-only")
    if source_auth_stat.st_nlink != 1:
        raise RuntimeError("Codex auth input must have exactly one link")
    if source_auth_stat.st_size <= 0 or source_auth_stat.st_size > MAX_CODEX_AUTH_BYTES:
        raise RuntimeError("Codex auth input has an invalid size")

    child_home = runtime_root / "home"
    child_codex_home = child_home / ".codex"
    child_tmp = runtime_root / "tmp"
    runtime_root.mkdir(mode=0o700)
    child_home.mkdir(mode=0o700)
    child_codex_home.mkdir(mode=0o700)
    child_tmp.mkdir(mode=0o700)
    destination = child_codex_home / "auth.json"
    source_descriptor = os.open(source_auth, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    destination_descriptor: int | None = None
    try:
        opened_source_stat = os.fstat(source_descriptor)
        if (opened_source_stat.st_dev, opened_source_stat.st_ino, opened_source_stat.st_size) != (
            source_auth_stat.st_dev,
            source_auth_stat.st_ino,
            source_auth_stat.st_size,
        ):
            raise RuntimeError("Codex auth input changed before it was copied")
        destination_descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
        while chunk := os.read(source_descriptor, 1024 * 1024):
            view = memoryview(chunk)
            while view:
                written = os.write(destination_descriptor, view)
                if written <= 0:
                    raise RuntimeError("Could not finish the bounded Codex auth copy")
                view = view[written:]
        os.fchmod(destination_descriptor, 0o600)
    finally:
        if destination_descriptor is not None:
            os.close(destination_descriptor)
        os.close(source_descriptor)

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


def create_child_handoff_file(
    parent: Path,
    config: CodexChildProcessConfig,
    *,
    prefix: str = "codex-output-",
    suffix: str = ".txt",
) -> Path:
    descriptor, raw_path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=parent)
    try:
        os.fchown(descriptor, config.uid, config.gid)
        os.fchmod(descriptor, 0o600)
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

        destination_descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
        destination_created = True
        while chunk := os.read(source_descriptor, 1024 * 1024):
            view = memoryview(chunk)
            while view:
                written = os.write(destination_descriptor, view)
                view = view[written:]
        os.fchmod(destination_descriptor, 0o600)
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


def codex_review_permission_profile_override(codex_home: Path) -> str:
    resolved_home = codex_home.resolve(strict=True)
    return (
        f"permissions.{CODEX_REVIEW_PERMISSION_PROFILE}="
        "{ extends=\":read-only\", "
        f"filesystem={{ {json.dumps(str(resolved_home))}=\"deny\" }}, "
        "network={ enabled=false } }"
    )


def codex_review_exec_args(
    command: list[str],
    *,
    cwd: Path,
    output_path: Path,
    codex_home: Path,
    model: str = "",
) -> list[str]:
    args = [
        *command,
        "--ask-for-approval",
        "never",
        "exec",
        "--ignore-user-config",
        "--strict-config",
        "-c",
        f'default_permissions="{CODEX_REVIEW_PERMISSION_PROFILE}"',
        "-c",
        codex_review_permission_profile_override(codex_home),
        "--ephemeral",
        "--skip-git-repo-check",
        "-C",
        str(cwd),
        "--output-last-message",
        str(output_path),
    ]
    if model:
        args.extend(["-m", model])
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

    directory_owner_bits = stat.S_IRUSR | stat.S_IXUSR | (stat.S_IWUSR if writable else 0)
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
