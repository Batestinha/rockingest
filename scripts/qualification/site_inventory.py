"""Independent, source-only inventory for a Cabo da Roca qualification run.

Run this in an isolated Python container. The output is evidence for an E2E
comparison, never an input to Rockingest extraction or its Codex agents.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx
from bs4 import BeautifulSoup

ORIGIN = "https://www.cabodaroca.pt"
ROOT_SITEMAPS = (f"{ORIGIN}/sitemap.xml", f"{ORIGIN}/en_en-sitemap.xml")
NAME_HEADERS = {"name", "route name", "nome", "nome da via", "via"}
GRADE_HEADERS = {"grade", "grau", "difficulty", "dificuldade", "cotação", "cotacao"}


def allowed(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "www.cabodaroca.pt" or parts.username or parts.password:
        raise ValueError(f"out-of-scope source URL: {url}")
    return url


def get(client: httpx.Client, url: str) -> bytes:
    for attempt in range(4):
        try:
            response = client.get(allowed(url), follow_redirects=True, timeout=45)
            allowed(str(response.url))
            response.raise_for_status()
            time.sleep(0.25)
            return response.content
        except (httpx.TransportError, httpx.HTTPStatusError):
            if attempt == 3:
                raise
            time.sleep(1 + attempt * 2)
    raise AssertionError("unreachable")


def sitemap_pages(client: httpx.Client) -> list[str]:
    pages: list[str] = []
    queue = deque(ROOT_SITEMAPS)
    seen: set[str] = set()
    while queue:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        root = ElementTree.fromstring(get(client, url))
        locations = [entry.text for entry in root.findall(".//{*}loc") if entry.text]
        if root.tag.endswith("sitemapindex"):
            queue.extend(allowed(location) for location in locations)
        elif root.tag.endswith("urlset"):
            pages.extend(allowed(location) for location in locations)
        else:
            raise ValueError(f"unrecognized sitemap format: {url}")
    return list(dict.fromkeys(pages))


def page_inventory(url: str, data: bytes) -> tuple[dict, list[str]]:
    soup = BeautifulSoup(data, "html.parser")
    next_urls = [allowed(urljoin(url, link["href"])) for link in soup.select('link[rel~="next"][href]')]
    tables = []
    for index, table in enumerate(soup.select("table")):
        rows = table.select("tr")
        if not rows:
            continue
        headers = [cell.get_text(" ", strip=True) for cell in rows[0].select("th,td")]
        normalized = [value.casefold().strip() for value in headers]
        if not (any(value in NAME_HEADERS for value in normalized) and any(value in GRADE_HEADERS for value in normalized)):
            continue
        data_rows = []
        for row in rows[1:]:
            cells = [cell.get_text(" ", strip=True) for cell in row.select("th,td")]
            if not any(cells):
                continue
            values = {header: cells[position] if position < len(cells) else "" for position, header in enumerate(headers)}
            if not any(values.get(header, "") for header in headers if header.casefold().strip() in NAME_HEADERS):
                continue
            data_rows.append({"rowIndex": len(data_rows), "fields": values})
        tables.append({"tableIndex": index, "headers": headers, "rows": data_rows})
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    headings = [heading.get_text(" ", strip=True) for heading in soup.select("h1,h2,h3")]
    return ({"url": url, "sha256": hashlib.sha256(data).hexdigest(), "title": title,
             "headings": headings, "tables": tables, "next": next_urls}, next_urls)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--capture-manifest", type=Path)
    parser.add_argument("--capture-archive", type=Path)
    args = parser.parse_args()
    if bool(args.capture_manifest) != bool(args.capture_archive):
        parser.error("--capture-manifest and --capture-archive must be supplied together")
    provenance = {}
    if args.capture_manifest:
        manifest_bytes = args.capture_manifest.read_bytes()
        capture = json.loads(manifest_bytes)
        if capture.get("status") != "completed":
            raise ValueError("Independent inventory requires a complete capture")
        pages = []
        seen = set()
        with ZipFile(args.capture_archive) as archive:
            if archive.read("manifest.json") != manifest_bytes:
                raise ValueError("Capture archive manifest differs from the sealed manifest")
            for captured in capture["pages"]:
                url = allowed(captured["finalUrl"])
                page_identity = captured["normalizedUrl"]
                identity_parts = urlsplit(page_identity)
                if identity_parts.scheme != "https" or identity_parts.netloc not in {
                    "cabodaroca.pt", "www.cabodaroca.pt"}:
                    raise ValueError(f"Out-of-scope captured page identity: {page_identity}")
                if page_identity in seen:
                    raise ValueError(f"Duplicate captured page: {page_identity}")
                seen.add(page_identity)
                raw = captured["rawHtml"]
                if raw["storagePath"] != f"blobs/sha256/{raw['sha256'][:2]}/{raw['sha256']}":
                    raise ValueError(f"Invalid HTML entry binding: {url}")
                data = archive.read(raw["storagePath"])
                if hashlib.sha256(data).hexdigest() != raw["sha256"] or len(data) != raw["sizeBytes"]:
                    raise ValueError(f"Captured HTML differs from manifest: {url}")
                page, _ = page_inventory(url, data)
                page["url"] = page_identity
                page["finalUrl"] = url
                pages.append(page)
        base_urls = []
        archive_digest = hashlib.sha256()
        with args.capture_archive.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                archive_digest.update(chunk)
        provenance = {"sourceManifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
                      "sourceArchiveSha256": archive_digest.hexdigest(),
                      "retrievedAt": capture["retrievedAt"]}
    else:
        with httpx.Client(headers={"User-Agent": "RockingestQualification/1.0 (source-only audit)"}) as client:
            base_urls = sitemap_pages(client)
            queue = deque([ORIGIN + "/", *base_urls])
            pages = []
            seen = set()
            while queue:
                url = allowed(queue.popleft())
                if url in seen:
                    continue
                seen.add(url)
                if len(seen) > 5000:
                    raise RuntimeError("unexpected source size above 5000 pages")
                page, next_urls = page_inventory(url, get(client, url))
                pages.append(page)
                queue.extend(next_urls)
    manifest = {"schemaVersion": 1, "origin": ORIGIN, "baseSitemapUrls": base_urls,
                "pages": pages, **provenance}
    with open(args.output, "w", encoding="utf-8") as output:
        json.dump(manifest, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"baseSitemapPages": len(base_urls), "capturedPages": len(pages),
      "routeTables": sum(len(page["tables"]) for page in pages),
      "routeRows": sum(len(table["rows"]) for page in pages for table in page["tables"]),
      "ptAreas": sum("/norte-zonas/" in url and "/en/" not in url for url in base_urls),
      "ptSectors": sum("/sectores/" in url and "/en/" not in url for url in base_urls)}))


if __name__ == "__main__":
    main()
