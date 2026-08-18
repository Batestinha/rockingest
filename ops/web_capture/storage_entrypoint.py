from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import NoReturn


def fail(message: str) -> NoReturn:
    print(f"web_capture storage bootstrap: {message}", file=sys.stderr)
    raise SystemExit(78)


def directory_stat(path: Path, *, required: bool) -> os.stat_result | None:
    try:
        value = path.lstat()
    except FileNotFoundError:
        if required:
            fail(f"required directory does not exist: {path}")
        return None
    if not stat.S_ISDIR(value.st_mode):
        fail(f"path must be a real directory, not a file or symlink: {path}")
    return value


def main() -> None:
    if len(sys.argv) < 2:
        fail("no worker command was provided")

    storage_root = Path(os.environ.get("STORAGE_DIR", "/app/storage"))
    storage_stat = directory_stat(storage_root, required=True)
    assert storage_stat is not None
    capture_root = storage_root / "web-capture"
    capture_stat = directory_stat(capture_root, required=False)
    owner = capture_stat or storage_stat

    if owner.st_uid == 0 or owner.st_gid == 0:
        fail(
            f"{capture_root if capture_stat else storage_root} has root ownership "
            f"({owner.st_uid}:{owner.st_gid}); "
            "prepare the host directory with ops/web_capture/prepare-storage.sh "
            "and assign only storage/web-capture to a non-root service owner"
        )

    try:
        os.setgroups([])
        os.setgid(owner.st_gid)
        os.setuid(owner.st_uid)
    except PermissionError as error:
        fail(f"could not adopt storage owner {owner.st_uid}:{owner.st_gid}: {error}")

    # Evidence must remain readable by the ingestion worker sharing this mount.
    os.umask(0o022)
    try:
        capture_root.mkdir(mode=0o755, exist_ok=True)
    except OSError as error:
        fail(f"could not create {capture_root} as {owner.st_uid}:{owner.st_gid}: {error}")
    if not os.access(capture_root, os.W_OK | os.X_OK):
        fail(f"capture directory is not writable as {owner.st_uid}:{owner.st_gid}: {capture_root}")

    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
