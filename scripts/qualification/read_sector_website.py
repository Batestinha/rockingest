"""Read one sector from the frozen website through the current Rockingest capture path."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from rockingest_engine import blobs, web_documents
from rockingest_engine.web_sector_reading import published_pitch_links, published_rows, read_sector


def captured(archive, record, *, frozen_only=False):
    if frozen_only:
        from rockingest_engine.website_sector_capture import frozen_page
        inventory, data = frozen_page(archive, record)
        stage_originals(archive, record, inventory)
        inventory["datasetRows"] = published_rows(data)
        inventory["datasetPitchLinks"] = published_pitch_links(data, inventory["url"])
        return inventory
    previous = json.loads(archive.read("sha256/" + record["inventory"]))
    stage_originals(archive, record, previous)
    inventory = web_documents.capture_page({"url": record["url"], "blob": previous["originalSha256"]},
                                           prior_inventory=record["inventory"])["inventory"]
    data = []
    for item in inventory["coverage"]["browser"].get("datasets", ()):
        sha = item["blob"]
        body = archive.read("sha256/" + sha)
        if hashlib.sha256(body).hexdigest() != sha:
            raise ValueError("Captured data response changed")
        data.append((sha, json.loads(body)))
    inventory["datasetRows"] = published_rows(data)
    inventory["datasetPitchLinks"] = published_pitch_links(data, inventory["url"])
    return inventory


def stage_originals(archive, record, previous):
    for sha in filter(None, (record["inventory"], previous["originalSha256"], previous.get("assembledHtmlSha256"))):
        if blobs.put(archive.read("sha256/" + sha)) != sha:
            raise ValueError("Mismatched archive member")


def with_trusted_catalogue(page):
    if page.get('frozenCatalogueUsable',True):
        return page
    return {**page, 'blocks':[b for b in page['blocks'] if b['kind']!='row']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sector_url")
    parser.add_argument("output", type=Path)
    parser.add_argument("--overview-path", action="append", default=[])
    args = parser.parse_args()
    sector = urlsplit(args.sector_url)
    sector_pages, overview_pages = [], []
    with ZipFile(args.archive) as archive:
        for record in json.loads(archive.read("manifest.json"))["documents"]:
            target = urlsplit(record["url"])
            if record.get("alias") or target.netloc != sector.netloc:
                continue
            path = target.path.removeprefix("/en/")
            if not path.startswith("/"):
                path = "/" + path
            if path == sector.path:
                sector_pages.append(captured(archive, record))
            elif path in args.overview_path:
                overview_pages.append(captured(archive, record))
    if not sector_pages:
        raise ValueError("Sector missing from the website archive")
    outcome = read_sector(sector_pages, overview_pages)
    args.output.write_text(json.dumps(outcome, ensure_ascii=False) + "\n")
    print(json.dumps({k: len(v) for k, v in outcome.items()}, sort_keys=True))


if __name__ == "__main__":
    main()
