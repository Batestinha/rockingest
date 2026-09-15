#!/usr/bin/env python3
"""Installed authority helper, executed only in a trusted bounded container."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

# -I ignores candidate/environment import paths. This mount is installed,
# reviewed controller source; the candidate checkout is absent from this job.
sys.path.insert(0, "/controller-worker")

from climbing_ingest_worker.component_evaluation import stage_fixture_crops, validate_fixture  # noqa: E402


def stage(*, roots: list[Path], destination: Path, storage_root: Path) -> dict:
    fixtures = []
    fingerprints = []
    total = 0
    for root in roots:
        if not root.exists():
            continue
        for filename in sorted(root.rglob("*.json")):
            if filename.is_symlink() or not filename.is_file() or not filename.resolve().is_relative_to(root.resolve()):
                raise ValueError("Source fixture metadata must be a regular protected file")
            size = filename.stat().st_size
            total += size
            if size > 2 * 1024 * 1024 or total > 16 * 1024 * 1024 or len(fingerprints) >= 4096:
                raise ValueError("Protected fixture metadata exceeds staging bounds")
            data = filename.read_bytes()
            fingerprints.append({"path": str(filename), "sha256": hashlib.sha256(data).hexdigest()})
            fixture = json.loads(data)
            if fixture.get("schemaVersion") == "extraction-component-fixture.v1":
                validate_fixture(fixture)
                fixtures.append(filename)
    destination.mkdir(parents=True, exist_ok=True)
    crops = stage_fixture_crops(fixtures, destination, storage_root=storage_root)
    for fingerprint in fingerprints:
        if hashlib.sha256(Path(fingerprint["path"]).read_bytes()).hexdigest() != fingerprint["sha256"]:
            raise ValueError("Protected fixture metadata changed during staging")
    receipt = {"schemaVersion": "rockingest-component-staging.v1", "fixtures": fingerprints,
               "crops": [{"name": filename.name, "sha256": hashlib.sha256(filename.read_bytes()).hexdigest(),
                          "bytes": filename.stat().st_size} for filename in crops]}
    (destination / "receipt.json").write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("The authority staging helper takes no candidate arguments")
    stage(roots=[Path("/fixtures/triggers"), Path("/fixtures/protected/fixtures"), Path("/fixtures/protected/generated")],
          destination=Path("/staged"), storage_root=Path("/var/lib/rockingest/evidence"))
