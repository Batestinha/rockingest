"""Seal only the original images missing from a separately approved gallery reference."""
import argparse
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import httpx
from PIL import Image

from rockingest_engine import capture
from rockingest_engine.web_gallery import IMAGE_SLUG, MEDIA_ORIGIN


def stamp():
    return datetime.now(timezone.utc).isoformat()


def fetch_item(client, directory, item):
    slug = item["slug"]
    if not IMAGE_SLUG.fullmatch(slug):
        raise ValueError("Invalid image reference")
    url = MEDIA_ORIGIN + slug
    receipt_file = directory / (slug + ".json")
    image_file = directory / slug
    if receipt_file.exists():
        receipt = json.loads(receipt_file.read_bytes())
        if receipt["url"] != url or hashlib.sha256(image_file.read_bytes()).hexdigest() != receipt["sha256"]:
            raise ValueError("Saved capture differs from its receipt")
        return receipt

    def approved_url(target):
        if target != url:
            raise ValueError("Image redirected away from the approved URL")
        return capture.public_url(target)

    returned = capture.fetch(url, image_only=True, client=client, validate=approved_url)
    data = returned.get("data")
    if not data or returned["url"] != url:
        raise ValueError("Publisher did not return the requested image")
    with Image.open(io.BytesIO(data)) as photo:
        dimensions, fmt = list(photo.size), photo.format
        photo.verify()
    if dimensions != item["declaredPixels"]:
        raise ValueError(f"Original dimensions differ for {slug}: {dimensions} / {item['declaredPixels']}")
    receipt = {"slot": item["slot"], "title": item["title"], "slug": slug, "url": url, "fetchedAtUtc": stamp(),
               "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "mediaType": returned["media"],
               "format": fmt, "pixels": dimensions}
    image_file.write_bytes(data)
    temp = receipt_file.with_suffix(".tmp")
    temp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    temp.replace(receipt_file)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("staging", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reference-sha256", required=True)
    args = parser.parse_args()
    ref_bytes = args.reference.read_bytes()
    if hashlib.sha256(ref_bytes).hexdigest() != args.reference_sha256:
        raise ValueError("The selected reference changed")
    ref = json.loads(ref_bytes)
    items = {x["slug"]: x for x in ref["pages"]["pt"]["publisherItems"]}
    missing = [items[slug] for slug in ref["missing"]]
    if len(set(ref["missing"])) != len(missing) or any(ref["originals"][x["slug"]] for x in missing):
        raise ValueError("Invalid frozen missing-image list")
    args.staging.mkdir(exist_ok=True)
    receipts, errors = [], {}
    with httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False, verify=capture.tls_context(),
                      headers={"User-Agent": "Rockingest/2 source-capture"}) as client:
        for item in missing:
            try:
                receipts.append(fetch_item(client, args.staging, item))
            except (OSError, httpx.HTTPError, capture.CaptureError, ValueError) as error:
                errors[item["slug"]] = str(error)
    if errors:
        raise SystemExit(json.dumps({"captured": len(receipts), "errors": errors}, ensure_ascii=False))
    manifest = {"schema": "rockingest.cabo-gallery-supplement.v1", "observedAtUtc": stamp(),
                "sourceArchiveSha256": ref["sourceArchiveSha256"], "sourceReferenceSha256": args.reference_sha256,
                "images": receipts}
    with ZipFile(args.output, "x", compression=ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        for receipt in receipts:
            archive.write(args.staging / receipt["slug"], "sha256/" + receipt["sha256"])
    print(json.dumps({"captured": len(receipts), "imageBytes": sum(x["bytes"] for x in receipts)}))


if __name__ == "__main__":
    main()
