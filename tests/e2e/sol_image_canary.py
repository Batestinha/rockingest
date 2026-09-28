"""Bounded Baía image canary in the real Codex child security boundary.

Mount the exact page-1 PNG at /source.png in an isolated automation container.
The container must receive only the reviewed subscription auth directory.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from climbing_ingest_worker.codex_environment import (
    codex_child_process_config,
    disposable_codex_directory,
    prepare_codex_workspace,
)
from climbing_ingest_worker.codex_review import _run_codex_exec_locked


EXPECTED_IMAGE_SHA256 = "4a601d1285740e5965289666d2d29c731bed69f90dad1c984ada49faa6c016bd"


def main() -> None:
    with disposable_codex_directory(prefix="qa-sol-visual-") as workspace:
        page = workspace / "page.png"
        with Path("/source.png").open("rb") as source, page.open("wb") as target:
            shutil.copyfileobj(source, target)
        if hashlib.sha256(page.read_bytes()).hexdigest() != EXPECTED_IMAGE_SHA256:
            raise RuntimeError("QA Baía image digest differs from the sealed original")
        prepare_codex_workspace(workspace, codex_child_process_config(), writable=False)
        answer = _run_codex_exec_locked(
            "Open page.png with the image inspection tool. Count the white numbered "
            "circles along the coastline. Answer with the count only. If the image "
            "tool fails to open the image, answer IMAGE_ACCESS_FAILED.",
            timeout_seconds=75,
            cwd=workspace,
            run_id="qa-baia-page-1-sol-visual-canary",
            model_override="gpt-5.6-sol",
            reasoning_effort="high",
        )
        if answer.strip() != "4":
            raise RuntimeError(f"Sol visual canary did not match the source image: {answer[:200]}")
        print("Sol visual canary passed: 4", flush=True)


if __name__ == "__main__":
    main()
