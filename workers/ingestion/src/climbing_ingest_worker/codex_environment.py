from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CODEX_CHILD_UID = 10002
DEFAULT_CODEX_CHILD_GID = 10002
MAX_POSIX_ID = 2_147_483_647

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

    paths = [root]
    paths.extend(path for path in root.rglob("*") if not path.is_symlink())
    for path in paths:
        path_stat = path.lstat()
        if not (stat.S_ISDIR(path_stat.st_mode) or stat.S_ISREG(path_stat.st_mode)):
            raise RuntimeError(f"Unsupported node in Codex workspace: {path}")
        os.chown(path, config.uid, config.gid, follow_symlinks=False)
        current_mode = stat.S_IMODE(path_stat.st_mode)
        if stat.S_ISDIR(path_stat.st_mode):
            mode = (current_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)) | directory_owner_bits
        else:
            mode = (current_mode & ~stat.S_IWOTH & ~stat.S_IWGRP) | file_owner_bits
            if not writable:
                mode &= ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
        os.chmod(path, mode, follow_symlinks=False)
