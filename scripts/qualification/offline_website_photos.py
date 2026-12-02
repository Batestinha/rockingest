#!/usr/bin/env python3
"""Run the website photo stage on chosen gallery slots, without a database or receiver.

This repeats what foreground_website_rows.py does before its first database
transaction: read the sector table, link single-pitch rows to their legends,
then call checked_plates, which reads each original and applies the same
pre-delivery verification. The per-slot readings land in --out for scoring.
"""
import argparse
import json
import time
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import read_sector
from read_sector_website import captured
from website_photo_sources import checked_plates


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True)
    parser.add_argument("--sector-url", required=True)
    parser.add_argument("--overview-path", action="append", default=[])
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--slots", required=True, type=lambda s: {int(v) for v in s.split(",")})
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    started = time.time()
    target = urlsplit(args.sector_url)
    with ZipFile(args.archive) as archive:
        manifest_bytes = archive.read("manifest.json")
        manifest = json.loads(manifest_bytes)
        records = [(i, r) for i, r in enumerate(manifest["documents"], 1) if not r.get("alias") and
                   urlsplit(r["url"]).netloc == target.netloc and
                   urlsplit(r["url"]).path in (target.path, "/en" + target.path)]
        docs = [(i, captured(archive, r)) for i, r in records]
        overview_paths = {v for path in args.overview_path for v in (path, "/en" + path)}
        overviews = [(i, captured(archive, r)) for i, r in enumerate(manifest["documents"], 1)
                     if not r.get("alias") and urlsplit(r["url"]).netloc == target.netloc
                     and urlsplit(r["url"]).path in overview_paths]
        readings = read_sector([d for _, d in docs], [d for _, d in overviews])
        checked = [e for e in readings["tableClimbs"] if len(e["table"]) == len(docs) and
                   all(r.get("publisherRecord") for r in e["table"]) and
                   len({(r["publisherRecord"]["sourceRowId"], digest(r["fields"])) for r in e["table"]}) == 1]
        primary = next(d for _, d in docs if d["url"] == args.sector_url)
        chosen = {**primary, "blocks": [b for b in primary["blocks"]
                                        if b.get("galleryItem") and b["galleryItem"]["index"] + 1 in args.slots]}
        args.out.mkdir(parents=True, exist_ok=True)
        import hashlib
        checked_plates(None, (hashlib.sha256(manifest_bytes).hexdigest(), manifest), chosen, None,
                       archive=archive, source_sha=args.source_sha, audit_directory=args.out, entries=checked)
    print("read %d slots in %.0f s" % (len(args.slots), time.time() - started))


if __name__ == "__main__":
    main()
