"""Copy the frozen Cabo capture into a separately sealed QA evidence set.

This reads only the selected manifest and its referenced original HTML blobs.
It refuses a different page set or changed bytes, including duplicate pages.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def replay(manifest_path: Path, blob_root: Path, inventory_path: Path, output: Path) -> dict:
    if output.exists():
        raise FileExistsError(f"QA replay already exists: {output}")
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    inventory = json.loads(inventory_path.read_bytes())
    pages = manifest["pages"]
    expected = inventory["pages"]
    if manifest.get("status") != "completed" or len(pages) != 121 or len(expected) != 121:
        raise ValueError("The frozen capture and gold inventory must each have 121 completed pages")
    observed = Counter((page["url"], page["rawHtml"]["sha256"]) for page in pages)
    wanted_hashes = Counter(page["sha256"] for page in expected)
    if Counter(sha for _, sha in observed.elements()) != wanted_hashes:
        raise ValueError("Frozen manifest HTML hashes differ from the gold inventory")
    if sum(len(table["rows"]) for page in expected for table in page["tables"]) != 862:
        raise ValueError("Gold inventory does not contain 862 printed rows")
    verified: dict[str, bytes] = {}
    for page in pages:
        ref = page["rawHtml"]
        sha = ref["sha256"]
        source = blob_root / sha[:2] / sha
        content = source.read_bytes()
        if digest(content) != sha or len(content) != ref["sizeBytes"]:
            raise ValueError(f"Original HTML bytes changed for {page['url']}")
        verified[sha] = content
    output.mkdir(parents=True)
    (output / "blobs").mkdir()
    for sha, content in verified.items():
        folder = output / "blobs" / sha[:2]
        folder.mkdir(exist_ok=True)
        target = folder / sha
        target.write_bytes(content)
        target.chmod(0o444)
    manifest_target = output / "manifest.json"
    manifest_target.write_bytes(manifest_bytes)
    manifest_target.chmod(0o444)
    receipt = {"schemaVersion": 1, "manifestSha256": digest(manifest_bytes),
               "inventorySha256": digest(inventory_path.read_bytes()),
               "pageCount": len(pages), "uniqueHtmlBlobs": len(verified),
               "routeRows": 862, "pageHashes": [page["rawHtml"]["sha256"] for page in pages]}
    receipt_target = output / "replay-receipt.json"
    receipt_target.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    receipt_target.chmod(0o444)
    for folder in (output / "blobs").iterdir():
        folder.chmod(0o555)
    (output / "blobs").chmod(0o555)
    output.chmod(0o555)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("manifest", "blob-root", "inventory", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(replay(args.manifest, args.blob_root, args.inventory, args.output), sort_keys=True))


if __name__ == "__main__":
    main()
