"""Compare QA's ingested Cabo pages with an inventory made from sealed HTML bytes."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def display(value: object) -> str:
    return re.sub(r"[\s\u200b]+", " ", str(value or "")).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--independent", required=True, type=Path)
    parser.add_argument("--qa-pages", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    independent = json.loads(args.independent.read_text())
    qa_pages = [json.loads(line) for line in args.qa_pages.read_text().splitlines()]
    source_pages = independent["pages"]
    assert len(source_pages) == len(qa_pages) == 121
    issues: list[dict] = []
    checked_rows = 0
    checked_headings = 0
    for number, (source, qa) in enumerate(zip(source_pages, qa_pages, strict=True), 1):
        assert qa["page_number"] == number
        if qa["source"]["rawHtmlSha256"] != source["sha256"]:
            issues.append({"page": number, "kind": "raw_html_sha256"})
        if qa["source_url"] != source["finalUrl"]:
            issues.append({"page": number, "kind": "source_url"})
        headings = [display(section["heading"]) for section in qa["sections"]
                    if section.get("headingLevel") in (1, 2, 3)]
        expected_headings = [display(value) for value in source["headings"]]
        if headings != expected_headings:
            issues.append({"page": number, "kind": "headings", "actual": headings,
                           "expected": expected_headings})
        checked_headings += len(expected_headings)
        native_tables = {table["tableIndex"]: table for table in qa["tables"]}
        expected_tables = {table["tableIndex"]: table for table in source["tables"]}
        if set(native_tables) != set(expected_tables):
            issues.append({"page": number, "kind": "table_indices"})
        for index in sorted(set(native_tables) & set(expected_tables)):
            native = native_tables[index]
            expected = expected_tables[index]
            if [display(value) for value in native["headers"]] != [display(value) for value in expected["headers"]]:
                issues.append({"page": number, "table": index, "kind": "headers"})
            native_rows = [[display(cell["text"]) for cell in row["cells"]]
                           for row in native["rows"] if not any(cell["header"] for cell in row["cells"])]
            expected_rows = [[display(row["fields"].get(header, "")) for header in expected["headers"]]
                             for row in expected["rows"]]
            if native_rows != expected_rows:
                issues.append({"page": number, "table": index, "kind": "route_rows",
                               "nativeCount": len(native_rows), "expectedCount": len(expected_rows)})
            checked_rows += len(expected_rows)
    assert checked_rows == 862
    result = {"schemaVersion": "rockingest.cabo-source-inventory-check.v1",
              "independentSha256": sha256(args.independent), "qaPagesSha256": sha256(args.qa_pages),
              "pages": len(source_pages), "headings": checked_headings,
              "routeRows": checked_rows, "issues": issues}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: value for key, value in result.items() if key != "issues"} |
                     {"issueCount": len(issues)}, sort_keys=True))
    if issues:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
