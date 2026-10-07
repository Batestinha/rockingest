"""Build a test fixture directly from frozen originals, never a QA export."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import uuid


def identifier(value: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, value))


def sections(blocks: list[dict], page_key: str) -> list[dict]:
    result: list[dict] = []
    for block in blocks:
        tag = block.get("tag", "")
        # The frozen heading inventory uses h1–h3. Lower heading levels on
        # this site also hold descriptive prose, which remains section text.
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123":
            result.append({"sectionKey": f"{page_key}:section:{len(result)}",
                           "heading": block["text"], "headingLevel": int(tag[1]),
                           "domPath": block.get("domPath", ""), "bodyText": ""})
        elif result and block.get("text"):
            current = result[-1]
            current["bodyText"] += ("\n" if current["bodyText"] else "") + block["text"]
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--site-inventory", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_bytes())
    gold = json.loads(args.site_inventory.read_bytes())
    expected: dict[str, list[str]] = {}
    for page in gold["pages"]:
        expected.setdefault(page["sha256"], []).append(page["url"])
    site_pages = []
    for captured in manifest["pages"]:
        sha = captured["rawHtml"]["sha256"]
        urls = expected[sha]
        url = captured["url"] if captured["url"] in urls else urls[0]
        urls.remove(url)
        page_key = captured["pageKey"]
        tables = [{**table, "tableKey": f"{page_key}:table:{index}"}
                  for index, table in enumerate(captured["tables"])]
        site_pages.append({"id": identifier(f"{captured['pageNumber']}:{sha}"),
                           "pageNumber": captured["pageNumber"], "sourceUrl": url,
                           "rawSha256": sha,
                           "artifact": {"source": {"kind": "web_snapshot", "rawHtmlSha256": sha},
                                        "tables": tables, "sections": sections(captured["textBlocks"], page_key)}})
    if any(expected.values()):
        raise ValueError("The manifest omitted one or more gold source pages")
    source = args.pdf.read_bytes()
    layout = subprocess.check_output(["pdftotext", "-layout", str(args.pdf), "-"]).decode("utf-8")
    pdf_pages = [{"id": identifier(f"{hashlib.sha256(source).hexdigest()}:page:{index}"),
                  "pageNumber": index, "artifact": {"mediaType": "application/pdf",
                  "nativeLayoutText": text}}
                 for index, text in enumerate(layout.split("\f")[:5], start=1)]
    value = {"schemaVersion": 1,
             "site": {"pages": site_pages},
             "pdf": {"sourceSha256": hashlib.sha256(source).hexdigest(), "pages": pdf_pages}}
    args.output.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"sitePages": len(site_pages), "pdfPages": len(pdf_pages),
                      "pdfSha256": value["pdf"]["sourceSha256"]}))


if __name__ == "__main__":
    main()
