"""Replay the production website capture entry point on a sector's sealed input bytes."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from rockingest_engine import blobs, web_documents


def table_rows(inventory):
    return [(b["html"], b["headers"], b["sourceSha256"], b.get("stateSha256"), b.get("stateRow"))
            for b in inventory["blocks"] if b["kind"] == "row"]


def replay(archive, trial):
    manifest_bytes = archive.read("manifest.json")
    if hashlib.sha256(manifest_bytes).hexdigest() != trial["sourceManifestSha256"]:
        raise ValueError("Different source manifest")
    path = urlsplit(trial["development"]["url"]).path
    result = {}
    for doc in json.loads(manifest_bytes)["documents"]:
        if doc.get("alias") or urlsplit(doc["url"]).path.removeprefix("/en") != path:
            continue
        previous = json.loads(archive.read("sha256/" + doc["inventory"]))
        for sha in (doc["inventory"], previous["originalSha256"], previous["assembledHtmlSha256"]):
            if blobs.put(archive.read("sha256/" + sha)) != sha:
                raise ValueError("Input original does not match " + sha)
        actual = web_documents.capture_page({"url": doc["url"], "blob": previous["originalSha256"]},
                                            prior_inventory=doc["inventory"])
        inv = actual["inventory"]
        queue = {asset["url"] for asset in actual["assets"]}
        gallery = [{"slug": g["slug"], "title": g["title"], "captionSha256": hashlib.sha256(g["caption"].encode()).hexdigest(),
                    "inAssetList": g["assetUrl"] in queue, "sourceSha256": b["sourceSha256"]}
                   for b in inv["blocks"] if (g := b.get("galleryItem"))]
        result[doc["language"]] = {"inventorySha256": actual["inventoryBlob"], "rawHtmlSha256": inv["originalSha256"],
                                   "gallery": gallery, "rows": inv["coverage"]["tableRows"],
                                   "unchangedTableRowsAndCitations": table_rows(previous) == table_rows(inv)}
    return {"pages": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("archive", "trial", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    with ZipFile(args.archive) as archive:
        result = replay(archive, json.loads(args.trial.read_bytes()))
    args.output.write_text(json.dumps(result, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
