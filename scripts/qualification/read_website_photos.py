"""Inspect a sector gallery from sealed source bytes; report every supplied or missing placement."""
import argparse
import hashlib
import io
import json
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image

from rockingest_engine.web_gallery import media_slug
from rockingest_engine.web_sector_reading import caption_rows
from read_sector_website import captured
from solid_web_lines import isolated_routes


def body(archive, sha):
    raw = archive.read("sha256/" + sha)
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("Image bytes differ from the seal")
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sector_url")
    parser.add_argument("output", type=Path)
    parser.add_argument("--supplement", type=Path)
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--last", type=int, required=True)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True)
    with ZipFile(args.archive) as archive:
        raw_manifest = archive.read("manifest.json")
        manifest = json.loads(raw_manifest)
        record = next(r for r in manifest["documents"] if r["url"] == args.sector_url and not r.get("alias"))
        page = captured(archive, record)
        members = defaultdict(list)
        for original in manifest["originals"]:
            if original.get("image") and (slug := media_slug(original["url"])):
                members[slug].append(original)
        supplemental = {}
        if args.supplement:
            with ZipFile(args.supplement) as z:
                details = json.loads(z.read("manifest.json"))
            for item in details["images"]:
                if media_slug(item["url"]) != item["slug"] or item["slug"] in supplemental:
                    raise ValueError("Inconsistent supplement member")
                supplemental[item["slug"]] = item
        for block in page["blocks"]:
            gallery = block.get("galleryItem")
            if not gallery:
                continue
            slot, slug = gallery["index"] + 1, gallery["slug"]
            if not args.first <= slot <= args.last:
                continue
            output = {"slot": slot, "slug": slug, "title": gallery["title"], "caption": gallery["caption"],
                      "frozenManifestSha256": hashlib.sha256(raw_manifest).hexdigest(), "sourceUrl": record["url"]}
            originals = members[slug]
            if originals:
                selected = next((r for r in originals if r["url"] == gallery["assetUrl"]), originals[0])
                sha = selected["original"]
                raw = body(archive, sha)
                output.update(evidenceSource="frozen", originalSha256=sha, imageUrl=selected["url"])
            elif slug in supplemental:
                item = supplemental[slug]
                with ZipFile(args.supplement) as z:
                    raw = body(z, item["sha256"])
                output.update(evidenceSource="supplement", originalSha256=item["sha256"], imageUrl=item["url"])
            else:
                raw = None
                output.update(evidenceSource="missing")
            if raw:
                with Image.open(io.BytesIO(raw)) as photo:
                    output["pixels"] = list(photo.size)
                    if list(caption_rows(gallery["caption"])):
                        output.update(isolated_routes(np.asarray(photo.convert("RGB"))))
                        output["reading"] = "coloured_route_marks"
                    else:
                        output["reading"] = "no_numbered_text_legend"
            dest = args.output / f"slot-{slot:02d}.json"
            dest.with_suffix(".tmp").write_text(json.dumps(output, ensure_ascii=False) + "\n")
            dest.with_suffix(".tmp").replace(dest)
            print(slot, output["evidenceSource"], len(output.get("lines", [])), flush=True)


if __name__ == "__main__":
    main()
