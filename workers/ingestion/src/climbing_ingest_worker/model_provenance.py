"""Exact offline model inputs; inference never downloads a mutable model ref."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .evidence import canonical_json, file_sha256

MODEL_DIRECTORY = Path("/opt/docling-models")
MODEL_LOCK = Path(__file__).with_name("model-lock.json")


def model_directory() -> Path:
    directory = Path(os.environ.get("ROCKINGEST_DOCLING_MODELS", str(MODEL_DIRECTORY)))
    if not directory.is_absolute() or directory.is_symlink() or directory.resolve() != directory:
        raise RuntimeError("Docling model directory must be an absolute immutable directory")
    return directory


def qualified_model_manifest(*, directory: Path | None = None, lock: Path = MODEL_LOCK) -> dict[str, Any]:
    directory = directory or model_directory()
    manifest = json.loads(lock.read_text(encoding="utf-8"))
    if manifest.get("schemaVersion") != "rockingest-docling-model-lock.v1":
        raise RuntimeError("Unknown qualified Docling model lock")
    for model in manifest["models"]:
        for item in model["files"]:
            filename = directory / item["path"]
            if (not filename.is_file() or filename.is_symlink() or not filename.resolve().is_relative_to(directory.resolve())
                    or filename.stat().st_size != item["bytes"] or file_sha256(filename) != item["sha256"]):
                raise RuntimeError(f"Qualified Docling model missing or changed: {item['path']}")
    qualified = {**manifest, "settings": {"device": "cpu", "threads": 1, "ocr": False, "keepEmptyLayoutClusters": True,
                                         "tableFormerMode": "accurate", "imageScale": 2}}
    return {**qualified, "manifestSha256": hashlib.sha256(canonical_json(qualified)).hexdigest()}
