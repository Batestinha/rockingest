from __future__ import annotations

import json
import hashlib
import os
import re
import signal
import stat
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


DEFAULT_CODEX_CHILD_UID = 10002
DEFAULT_CODEX_CHILD_GID = 10002
MAX_POSIX_ID = 2_147_483_647
MAX_CODEX_OUTPUT_BYTES = 16 * 1024 * 1024
CODEX_REVIEW_PERMISSION_PROFILE = "rockingest-read-only-review"

# The scoped proxy credential is the only secret admitted. Controller,
# database, GitHub, Platform, RockDB, and upstream OpenAI credentials are
# deliberately absent: this list is the complete child environment.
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
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "ROCKINGEST_MODEL_PROXY_TOKEN",
    "ROCKINGEST_MODEL_PROXY_BASE_URL",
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


def stage_codex_home(
    config: CodexChildProcessConfig,
    runtime_root: Path,
) -> dict[str, str]:
    """Create one empty disposable Codex home for proxy-only authentication."""

    proxy_token = config.environment.get("ROCKINGEST_MODEL_PROXY_TOKEN", "")
    proxy_base_url = config.environment.get("ROCKINGEST_MODEL_PROXY_BASE_URL", "")
    if not 16 <= len(proxy_token) <= 4096:
        raise RuntimeError("A bounded model-proxy token is required for Codex")
    parsed_base_url = urlsplit(proxy_base_url)
    if (
        parsed_base_url.scheme not in {"http", "https"}
        or not parsed_base_url.hostname
        or parsed_base_url.username
        or parsed_base_url.password
    ):
        raise RuntimeError("The model-proxy base URL is invalid")

    child_home = runtime_root / "home"
    child_codex_home = child_home / ".codex"
    child_tmp = runtime_root / "tmp"
    runtime_root.mkdir(mode=0o700)
    child_home.mkdir(mode=0o700)
    child_codex_home.mkdir(mode=0o700)
    child_tmp.mkdir(mode=0o700)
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


def codex_model_provider_override(*, proxy_base_url: str, workload: str, run_id: str) -> str:
    parsed = urlsplit(proxy_base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError("The Codex model-provider base URL is invalid")
    if workload not in {"runtime_review", "candidate_review", "parser_patch"}:
        raise RuntimeError("The Codex workload is invalid")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", run_id):
        raise RuntimeError("The Codex run identifier is invalid")
    normalized_url = proxy_base_url.rstrip("/")
    return (
        "model_providers.rockingest={"
        'name="Rockingest model budget proxy",'
        f"base_url={json.dumps(normalized_url)},"
        'env_key="ROCKINGEST_MODEL_PROXY_TOKEN",wire_api="responses",'
        "request_max_retries=0,stream_max_retries=0,"
        f'http_headers={{"x-rockingest-workload"={json.dumps(workload)},'
        f'"x-rockingest-run-id"={json.dumps(run_id)}}}}}'
    )


def codex_review_exec_args(
    command: list[str],
    *,
    cwd: Path,
    output_path: Path,
    codex_home: Path,
    model: str,
    proxy_base_url: str,
    workload: str,
    run_id: str,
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
        'model_provider="rockingest"',
        "-c",
        codex_model_provider_override(
            proxy_base_url=proxy_base_url,
            workload=workload,
            run_id=run_id,
        ),
        "-c",
        'shell_environment_policy={ inherit="all", exclude=["ROCKINGEST_MODEL_PROXY_TOKEN"] }',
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
    args.extend(["-m", model])
    args.append("-")
    return args


def parse_codex_jsonl_usage(jsonl: str) -> dict[str, int] | None:
    if len(jsonl.encode("utf-8")) > MAX_CODEX_OUTPUT_BYTES:
        return None
    terminal: dict[str, int] | None = None
    for raw_line in jsonl.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(event, dict) or event.get("type") != "turn.completed":
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            return None
        input_tokens = usage.get("input_tokens")
        cached_input_tokens = usage.get("cached_input_tokens", 0)
        output_tokens = usage.get("output_tokens")
        values = (input_tokens, cached_input_tokens, output_tokens)
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in values):
            return None
        if cached_input_tokens > input_tokens:
            return None
        terminal = {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "output_tokens": output_tokens,
        }
    return terminal


def record_codex_usage_cross_check(
    database_url: str,
    *,
    workload: str,
    run_id: str,
    model: str,
    jsonl: str,
) -> str:
    import psycopg

    codex = parse_codex_jsonl_usage(jsonl)
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            SELECT count(*)::integer,
                   count(*) FILTER (WHERE status = 'uncertain')::integer,
                   sum(input_tokens), sum(cached_input_tokens), sum(output_tokens)
              FROM model_usage_reservations
             WHERE workload = %s AND run_id = %s AND model = %s
            """,
            (workload, run_id, model),
        ).fetchone()
        request_count = int(row[0]) if row else 0
        uncertain_count = int(row[1]) if row else 0
        proxy_values = tuple(int(value) if value is not None else None for value in (row or (0, 0, None, None, None))[2:5])
        if codex is None:
            status = "codex_usage_missing"
        elif request_count == 0:
            status = "proxy_usage_missing"
        elif uncertain_count or any(value is None for value in proxy_values):
            status = "proxy_usage_uncertain"
        elif (
            codex["input_tokens"],
            codex["cached_input_tokens"],
            codex["output_tokens"],
        ) == proxy_values:
            status = "matched"
        else:
            status = "mismatch"
        conn.execute(
            """
            INSERT INTO codex_usage_cross_checks (
              workload, run_id, model, codex_cli_version,
              codex_input_tokens, codex_cached_input_tokens, codex_output_tokens,
              proxy_input_tokens, proxy_cached_input_tokens, proxy_output_tokens,
              proxy_request_count, comparison_status, jsonl_sha256
            ) VALUES (%s, %s, %s, '0.152.1', %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                workload,
                run_id,
                model,
                codex.get("input_tokens") if codex else None,
                codex.get("cached_input_tokens") if codex else None,
                codex.get("output_tokens") if codex else None,
                *proxy_values,
                request_count,
                status,
                hashlib.sha256(jsonl.encode("utf-8")).hexdigest(),
            ),
        )
    return status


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
