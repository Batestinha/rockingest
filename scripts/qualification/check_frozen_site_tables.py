"""Check Rockingest's sealed website inventory against independently decoded source HTML."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from bs4 import BeautifulSoup

from check_cabo_source_inventory import display
from site_inventory import GRADE_HEADERS, NAME_HEADERS


def compare_tables(page, inventory):
    errors = []
    counts = {"tables": 0, "rows": 0, "cells": 0, "matchedCells": 0, "matchedRowCitations": 0}
    groups = {}
    for block in inventory["blocks"]:
        if block["kind"] != "row":
            continue
        normalized = {display(key).casefold() for key in block["headers"]}
        if normalized & NAME_HEADERS and normalized & GRADE_HEADERS:
            groups.setdefault(block["tablePath"], []).append(block)
    expected = page["tables"]
    if len(expected) != len(groups):
        errors.append({"issue": "table_count", "expected": len(expected), "actual": len(groups)})
    for table, blocks in zip(expected, groups.values()):
        counts["tables"] += 1
        headers = table["headers"]
        states = {s["page"]: s["htmlSha256"] for s in table.get("capturedStates", ())}
        if len(table["rows"]) != len(blocks):
            errors.append({"table": table["tableIndex"], "issue": "row_count", "expected": len(table["rows"]), "actual": len(blocks)})
        for row, block in zip(table["rows"], blocks):
            key = {"table": table["tableIndex"], "row": row["rowIndex"]}
            counts["rows"] += 1
            citation = (
                block.get("sourceUrl") == inventory["url"]
                and block.get("sourceSha256") == page["sha256"]
                and bool(block.get("domPath"))
            )
            if "statePage" in row:
                citation = citation and block.get("stateSha256") == states[row["statePage"]] and block.get("stateRow") == row["stateRow"]
            if citation:
                counts["matchedRowCitations"] += 1
            else:
                errors.append({**key, "issue": "row_citation"})
            content = BeautifulSoup(block["html"], "html.parser").find("dl")
            terms = content.find_all("dt", recursive=False) if content else []
            values = content.find_all("dd", recursive=False) if content else []
            columns = [display(t.get_text(" ", strip=True)) for t in terms]
            if columns != headers or block["headers"] != headers or len(values) != len(headers):
                errors.append({**key, "issue": "columns"})
                continue
            for name, value in zip(headers, values, strict=True):
                counts["cells"] += 1
                actual = display(value.get_text(" ", strip=True))
                wanted = display(row["fields"][name])
                if actual == wanted:
                    counts["matchedCells"] += 1
                else:
                    errors.append({**key, "issue": "cell", "column": name, "expected": wanted, "actual": actual})
    return counts, errors


def check(reference, path):
    pages = {(p["url"], p["language"]): p for p in reference["pages"]}
    if len(pages) != len(reference["pages"]):
        raise ValueError("duplicate reference document")
    findings = []
    results = []
    with ZipFile(path) as archive:
        def member(key, expected, limit):
            info = archive.getinfo(key)
            if info.file_size > limit:
                raise ValueError("website member exceeds its read bound")
            data = archive.read(info)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("website member does not match the frozen source")
            return json.loads(data)

        manifest = member("manifest.json", reference["sourceManifestSha256"], 8 * 1024**2)
        native = {}
        for document in manifest["documents"]:
            key = document["url"], document["language"]
            if key in native and native[key] != document["inventory"]:
                raise ValueError("different captures claim the same document")
            native[key] = document["inventory"]
        if native != {key: page["inventorySha256"] for key, page in pages.items()}:
            raise ValueError("the captured document set differs from the reference")
        for key, page in pages.items():
            sha = native[key]
            inventory = member("sha256/" + sha, sha, 16 * 1024**2)
            if ((inventory["url"], inventory["language"]) != key
                    or inventory["originalSha256"] != page["sha256"]
                    or not inventory["coverage"]["complete"]):
                raise ValueError("the native inventory cannot be bound to its source HTML")
            counts, errors = compare_tables(page, inventory)
            results.append({"url": key[0], "language": key[1], "inventorySha256": sha, **counts})
            findings.extend({"url": key[0], "language": key[1], **error} for error in errors)
    totals = {k: sum(row[k] for row in results) for k in ("rows", "tables", "cells", "matchedCells", "matchedRowCitations")}
    return {"scope": "Native website capture of displayed route-table cells and their row citations", "checkedOwnerDeliveries": False,
            "sourceArchiveSha256": reference["sourceArchiveSha256"], "sourceManifestSha256": reference["sourceManifestSha256"],
            "documents": len(pages), "totals": totals, "captureMatchedIndependentTables": bool(totals["rows"] and not findings),
            "findingCount": len(findings), "firstFindings": findings[:40], "documentResults": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--independent", type=Path, required=True)
    parser.add_argument("--frozen-members", type=Path, required=True,
                        help="The original archive or a copy of its manifest and named native inventory members")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = args.independent.read_bytes()
    result = check(json.loads(data), args.frozen_members)
    result["independentTablesSha256"] = hashlib.sha256(data).hexdigest()
    with args.output.open("x", encoding="utf-8") as target:
        json.dump(result, target, ensure_ascii=False, indent=2)
        target.write("\n")
    print(json.dumps({k: result[k] for k in ("captureMatchedIndependentTables", "documents", "totals", "findingCount")}))
    raise SystemExit(0 if result["captureMatchedIndependentTables"] else 1)
