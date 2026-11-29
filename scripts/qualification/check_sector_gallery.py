"""Read the sealed sector page's own Wix collection and verify its original image bodies."""
import argparse
import hashlib
import io
import json
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

from PIL import Image


def sha(data):
    return hashlib.sha256(data).hexdigest()


class PageData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.reading = False
        self.script = []
        self.canonical = None

    def handle_starttag(self, tag, attrs):
        info = dict(attrs)
        if tag == "script":
            self.reading = info.get("id") == "wix-warmup-data"
        elif tag == "link" and info.get("rel") == "canonical":
            self.canonical = info["href"]

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False

    def handle_data(self, text):
        if self.reading:
            self.script.append(text)


def sealed(archive, name):
    body = archive.read("sha256/" + name)
    if sha(body) != name:
        raise ValueError("Mismatched archived body " + name)
    return body


def asset_key(url):
    parts = urlsplit(url)
    if parts.hostname == "static.wixstatic.com" and parts.path.startswith("/media/"):
        return unquote(parts.path.split("/")[2])


def image_record(archive, original):
    body = sealed(archive, original["original"])
    with Image.open(io.BytesIO(body)) as image:
        size, fmt = list(image.size), image.format
        image.verify()
    return {"url": original["url"], "bodySha256": original["original"], "bytes": len(body),
            "format": fmt, "pixels": size, "normalizedSha256": original["image"]}


def read_reference(archive, selector):
    manifest_bytes = archive.read("manifest.json")
    if sha(manifest_bytes) != selector["sourceManifestSha256"]:
        raise ValueError("Different source manifest")
    manifest = json.loads(manifest_bytes)
    originals = defaultdict(list)
    for original in manifest["originals"]:
        if original["image"] and asset_key(original["url"]):
            originals[asset_key(original["url"])].append(original)
    path = urlsplit(selector["development"]["url"]).path
    result = {"schema": "rockingest.sector-gallery-reference.v1",
              "sourceArchiveSha256": selector["sourceArchiveSha256"],
              "sourceManifestSha256": sha(manifest_bytes), "pages": {}, "originals": {}}
    for doc in manifest["documents"]:
        if doc.get("alias") or urlsplit(doc["url"]).path.removeprefix("/en") != path:
            continue
        inv = json.loads(sealed(archive, doc["inventory"]))
        original = next(row["original"] for row in manifest["originals"] if row["url"] == doc["url"])
        if original != inv["originalSha256"]:
            raise ValueError("Page original differs from the manifest")
        raw = PageData()
        raw.feed(sealed(archive, original).decode("utf-8"))
        if raw.canonical != doc["url"]:
            raise ValueError("Source page canonical URL differs")
        collections = json.loads("".join(raw.script))["appsWarmupData"]["dataBinding"]["dataStore"]["recordsByCollectionId"]
        records = [r for values in collections.values() for r in values.values() if r.get("mediagallery")
                   and r.get("link-norte-sect-title") == path]
        if len(records) != 1:
            raise ValueError("Cannot identify one source-owned sector record")
        items = []
        for position, entry in enumerate(records[0]["mediagallery"], 1):
            slug = entry["slug"]
            if entry["src"].split("/")[3] != slug or entry["type"] != "image":
                raise ValueError("Inconsistent published media ID")
            if slug not in result["originals"]:
                result["originals"][slug] = [image_record(archive, row) for row in originals[slug]]
            items.append({"slot": position, "slug": slug, "title": entry.get("title", ""),
                          "captionSha256": sha((entry.get("description") or "").encode()),
                          "declaredPixels": [entry["settings"]["width"], entry["settings"]["height"]]})
        old_assets = {asset_key(url) for url in inv["assets"]}
        page = {"url": doc["url"], "rawHtmlSha256": original, "oldInventorySha256": doc["inventory"],
                "sourceRecord": records[0]["_id"], "publisherItems": items,
                "capturedSectorItems": sum(x["slug"] in old_assets for x in items),
                "oldInventoryMarkedComplete": inv["coverage"]["complete"],
                "oldGalleryCaptionRecords": sum("galleryItem" in b for b in inv["blocks"])}
        if doc["language"] in result["pages"]:
            raise ValueError("Multiple sector pages in one language")
        result["pages"][doc["language"]] = page
    if set(result["pages"]) != {"pt", "en"}:
        raise ValueError("Missing language")
    result["missing"] = [key for key, bodies in result["originals"].items() if not bodies]
    return result


def compare(reference, output):
    observations = output["pages"]
    checks = {}
    for lang, page in reference["pages"].items():
        replay = observations[lang]
        expected = [(x["slug"], x["title"], x["captionSha256"]) for x in page["publisherItems"]]
        observations_in_order = [(x["slug"], x["title"], x["captionSha256"]) for x in replay["gallery"]]
        checks[lang] = {
            "pageHashMatches": replay["rawHtmlSha256"] == page["rawHtmlSha256"],
            "allOrderedCaptionsMatch": observations_in_order == expected,
            "allAssetsRequested": all(x["inAssetList"] for x in replay["gallery"]),
            "allSourceCitationsMatch": all(x["sourceSha256"] == page["rawHtmlSha256"] for x in replay["gallery"]),
            "allRowsAndStateCitationsPreserved": replay["unchangedTableRowsAndCitations"],
            "newInventorySha256": replay["inventorySha256"],
            "count": len(observations_in_order), "rows": replay["rows"]}
    return checks


def score_supplement(reference, archive, reference_sha):
    document = json.loads(archive.read("manifest.json"))
    if (document["sourceArchiveSha256"] != reference["sourceArchiveSha256"] or
            document["sourceReferenceSha256"] != reference_sha):
        raise ValueError("Supplement does not cite this frozen reference")
    verified = {}
    pages = reference["pages"]
    files = {"manifest.json"}
    for row in document["images"]:
        slug = row["slug"]
        key = "sha256/" + row["sha256"]
        if slug in verified or slug not in reference["missing"] or row["url"] != "https://static.wixstatic.com/media/" + slug:
            raise ValueError("Unexpected supplemental original")
        data = sealed(archive, row["sha256"])
        with Image.open(io.BytesIO(data)) as image:
            pixels = list(image.size)
            image.verify()
        if len(data) != row["bytes"] or row["pixels"] != pixels or any(
                (p["publisherItems"][row["slot"] - 1]["slug"], p["publisherItems"][row["slot"] - 1]["declaredPixels"])
                != (slug, pixels) for p in pages.values()):
            raise ValueError("Captured original differs from the declared gallery item")
        verified[slug] = row["sha256"]
        files.add(key)
    if set(verified) != set(reference["missing"]) or sorted(archive.namelist()) != sorted(files):
        raise ValueError("Supplement membership differs from the frozen missing-image list")
    return {"sourceArchiveSha256": reference["sourceArchiveSha256"], "sourceReferenceSha256": reference_sha,
            "supplementObservedAtUtc": document["observedAtUtc"], "supplementOriginals": verified,
            "imageScores": {lang: {"publisherPlacements": len(p["publisherItems"]),
                           "inFrozenArchive": sum(bool(reference["originals"][x["slug"]]) for x in p["publisherItems"]),
                           "withSupplement": sum(bool(reference["originals"][x["slug"]]) or x["slug"] in verified
                                                 for x in p["publisherItems"])} for lang, p in pages.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--supplement", type=Path)
    args = parser.parse_args()
    with ZipFile(args.archive) as archive:
        reference = read_reference(archive, json.loads(args.trial.read_bytes()))
    result = reference if args.replay is None else compare(reference, json.loads(args.replay.read_bytes()))
    if args.supplement:
        reference_sha = sha((json.dumps(reference, ensure_ascii=False, indent=2) + "\n").encode())
        with ZipFile(args.supplement) as supplement:
            result = score_supplement(reference, supplement, reference_sha)
        result["supplementSha256"] = sha(args.supplement.read_bytes())
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    if args.replay and any(v is False for check in result.values() for v in check.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
