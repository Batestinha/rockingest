"""Compare a downloaded approved v2 topo export with an independent gold inventory."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def display(value: object) -> str:
    return re.sub(r"[\s\u200b]+", " ", str(value or "")).strip()


def check_common(artifact: dict, *, pending_review: bool = False) -> tuple[dict[str, dict], list[dict]]:
    assert artifact["schemaVersion"] == "rockingest.topo-export.v2"
    assert artifact["review"]["status"] == ("pending" if pending_review else "approved")
    assert artifact["verification"]["ready"] is True
    assert artifact["verification"]["issues"] == []
    assert artifact["independentReceipt"]["issues"] == []
    units = {unit["key"]: unit for unit in artifact["inventory"]["units"]}
    assert len(units) == len(artifact["inventory"]["units"])
    assessments = artifact["imageAssessments"]
    assert len({(item["pageId"], item["regionKey"]) for item in assessments}) == len(assessments)
    assert all(item["decision"] not in ("unresolved", None) for item in assessments)
    for region in (unit for unit in units.values() if unit["kind"] == "image_region"):
        assert any(item["pageId"] == region["pageId"] and
                   item["regionKey"] == str(region["locator"]["imageRegionIndex"])
                   for item in assessments), ("Unassessed image region", region["key"])
    return units, assessments


def check_baia(artifact: dict, inventory: dict, units: dict[str, dict]) -> int:
    assert artifact["source"]["sha256"] == inventory["pdfSha256"]
    records = [record for record in artifact["records"] if record["kind"] == "boulder_problem"]
    assert len(records) == len(inventory["routes"]) == 76
    for index, (record, printed) in enumerate(zip(records, inventory["routes"], strict=True), 1):
        fields = record["fields"]
        unit = units[record["sourceUnitKey"]]
        assert unit["kind"] == "route_row" and unit["pageNumber"] == printed["pageNumber"], index
        for field in ("name", "label", "grade", "description", "firstAscent"):
            assert display(fields.get(field)) == display(printed.get(field)), (index, field)
        assert fields["sitStart"] is printed["sitStart"], index
        assert len(fields["classification"]) == (printed["stars"] or 0), index
        assert ("EXPO" in fields["safetyWarnings"]) is printed["expo"], index
        for field in ("name", "label", "grade"):
            citation = record["citations"].get(field)
            if not fields.get(field):
                assert fields[field + "State"] == "printed_blank", (index, field)
                assert citation is None, (index, field)
                continue
            assert citation and citation["sourceUnitKey"] == unit["key"] and \
                citation["pageId"] == unit["pageId"] and citation["sourceText"] == unit["rawText"], \
                (index, field)
    return len(records)


def printed_cabo_rows(fixture: dict) -> dict[tuple[int, str, int], list[tuple[int, str, str]]]:
    result = {}
    for page in fixture["site"]["pages"]:
        for table in page["artifact"]["tables"]:
            headers = table["headers"]
            for row in table["rows"]:
                if any(cell["header"] for cell in row["cells"]):
                    continue
                key = (page["pageNumber"], table["tableKey"], row["rowIndex"])
                assert key not in result, key
                result[key] = [(cell["columnIndex"], headers[cell["columnIndex"]],
                                display(cell["text"])) for cell in row["cells"]]
    return result


def independent_cabo_rows(inventory: dict) -> dict[tuple[int, int, int], list[tuple[int, str, str]]]:
    assert len(inventory["pages"]) == 121
    result = {}
    for page_number, page in enumerate(inventory["pages"], 1):
        for table in page["tables"]:
            headers = table["headers"]
            for row in table["rows"]:
                key = (page_number, table["tableIndex"], row["rowIndex"] + 1)
                assert key not in result, key
                result[key] = [(index, header, display(row["fields"].get(header, "")))
                               for index, header in enumerate(headers)]
    assert len(result) == 862
    return result


def check_cabo(artifact: dict, fixture: dict, independent: dict, manifest: dict,
               units: dict[str, dict], assessments: list[dict]) -> int:
    assert artifact["source"]["sha256"] == \
        "c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3"
    expected = printed_cabo_rows(fixture)
    assert len(expected) == 862
    independent_rows = independent_cabo_rows(independent)
    assert len(independent["pages"]) == len(fixture["site"]["pages"]) == 121
    assert manifest["schemaVersion"] == "web-capture-v1"
    assert manifest["status"] == "completed" and len(manifest["pages"]) == 121
    assert manifest["derivedFrom"]["manifestSha256"] == \
        "2068ace85502a4ba0bc5b0fcaf6e91a187cae518a01ee61b1662108684e993c4"
    page_numbers = {unit["pageId"]: unit["pageNumber"] for unit in units.values()}
    assert set(page_numbers.values()) == set(range(1, 122))
    image_regions = {(unit["pageId"], str(unit["locator"]["imageRegionIndex"])): unit
                     for unit in units.values() if unit["kind"] == "image_region"}
    assert len(image_regions) == 2049
    fallback_pages = {(page_id, "page") for page_id in page_numbers
                      if not any(region_page_id == page_id for region_page_id, _ in image_regions)}
    assert {(page_numbers[page_id], key) for page_id, key in fallback_pages} == \
        {(30, "page"), (70, "page")}
    expected_assessments = set(image_regions) | fallback_pages
    assert {(item["pageId"], item["regionKey"]) for item in assessments} == expected_assessments
    for assessment in assessments:
        page_number = page_numbers[assessment["pageId"]]
        page = manifest["pages"][page_number - 1]
        assert page["pageNumber"] == page_number
        assert assessment["imageSha256"] == page["visualEvidence"]["sha256"]
        decision, labels = assessment["decision"], assessment["labels"]
        assert decision in ("cited_labels", "no_route_labels", "unlinked_labels")
        assert (not labels) if decision == "no_route_labels" else bool(labels)
        asset_sha = assessment.get("sourceAssetSha256")
        if decision == "unlinked_labels":
            assert asset_sha in {asset["sha256"] for asset in page["relevantAssets"]}
        else:
            assert asset_sha is None
    for page_number, page in enumerate(independent["pages"], 1):
        headings = [display(unit["rawText"]) for unit in artifact["inventory"]["units"]
                    if unit["kind"] == "place_heading" and unit["pageNumber"] == page_number]
        assert headings == [display(heading) for heading in page["headings"]], \
            (page_number, "headings")
        for unit in artifact["inventory"]["units"]:
            if unit["pageNumber"] == page_number and unit["kind"] in ("place_heading", "route_row"):
                assert unit["locator"]["sourceUrl"] == page["finalUrl"], \
                    (page_number, "source URL")
    routes = [record for record in artifact["records"] if record["kind"] in
              ("sport_route", "multipitch_route", "boulder_problem")]
    assert len(routes) == 862
    seen = set()
    seen_independent = set()
    records_by_key = {record["key"]: record for record in artifact["records"]}
    for record in routes:
        unit = units[record["sourceUnitKey"]]
        assert unit["kind"] == "route_row"
        locator = unit["locator"]
        key = (unit["pageNumber"], locator["tableKey"], locator["rowIndex"])
        assert key in expected and key not in seen, key
        seen.add(key)
        actual = [(column["columnIndex"], column["header"], display(column["rawValue"]))
                  for column in record["fields"]["sourceColumns"]]
        assert actual == expected[key], key
        table_index = re.search(r":table:(\d+)$", locator["tableKey"])
        assert table_index, key
        independent_key = (unit["pageNumber"], int(table_index[1]), locator["rowIndex"])
        assert independent_key in independent_rows and independent_key not in seen_independent, key
        seen_independent.add(independent_key)
        assert actual == independent_rows[independent_key], (key, "independent table cells")
        assert record["extraction"] in ("codex", "human"), key
        printed = {display(column["header"]).casefold(): display(column["rawValue"])
                   for column in record["fields"]["sourceColumns"]}
        for field, headers in {"name": ("route name", "nome da via", "via", "name", "nome"),
                               "grade": ("grade", "grau", "difficulty", "dificuldade", "cotacao"),
                               "label": ("#", "number", "número", "numero"),
                               "firstAscent": ("opened by", "first ascent", "1ª ascensão", "primeira ascensão"),
                               "sectorName": ("sub sector", "subsector", "sub setor", "subsetor")}.items():
            source_value = next((printed[header] for header in headers if header in printed), "")
            assert display(record["fields"].get(field)) == source_value, (key, field)
        for parent_field, kind, name_field in (("parentAreaRecordKey", "area", "areaName"),
                                                ("parentSectorRecordKey", "sector", "sectorName")):
            parent_key = record["fields"].get(parent_field)
            if parent_key:
                parent = records_by_key[parent_key]
                assert parent["kind"] == kind and \
                    display(parent["fields"]["name"]) == display(record["fields"][name_field]) \
                    and units[parent["sourceUnitKey"]]["pageNumber"] == unit["pageNumber"], \
                    (key, parent_field)
        for field in ("name", "grade", "label", "firstAscent"):
            citation = record["citations"].get(field)
            assert citation and citation["sourceUnitKey"] == unit["key"] and \
                citation["pageId"] == unit["pageId"] and citation["sourceText"] == unit["rawText"], \
                (key, field)
    assert seen == set(expected)
    assert seen_independent == set(independent_rows)
    return len(routes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True, type=Path)
    parser.add_argument("--gold", required=True, type=Path)
    parser.add_argument("--independent", type=Path,
                        help="Independent source inventory, required for Cabo")
    parser.add_argument("--sealed-manifest", type=Path,
                        help="Exact sealed visual manifest, required for Cabo")
    parser.add_argument("--source", choices=("baia", "cabo"), required=True)
    parser.add_argument("--pending-review", action="store_true",
                        help="Qualify extraction before human approval; all source verification gates still apply")
    arguments = parser.parse_args()
    artifact = json.loads(arguments.artifact.read_text())
    gold = json.loads(arguments.gold.read_text())
    units, assessments = check_common(artifact, pending_review=arguments.pending_review)
    if arguments.source == "cabo" and (arguments.independent is None or
                                       arguments.sealed_manifest is None):
        parser.error("--independent and --sealed-manifest are required for Cabo")
    if arguments.sealed_manifest is not None and arguments.source == "cabo":
        assert digest(arguments.sealed_manifest) == \
            "3e2e143669545fdb7ca42dd538f03a9415dd1764812ac4fae4d3704771f4fe8d"
    route_count = (check_baia(artifact, gold, units) if arguments.source == "baia"
                   else check_cabo(artifact, gold, json.loads(arguments.independent.read_text()),
                                   json.loads(arguments.sealed_manifest.read_text()),
                                   units, assessments))
    print(json.dumps({"schemaVersion": "rockingest.topo-export-gold-check.v1",
                      "source": arguments.source, "artifactSha256": digest(arguments.artifact),
                      "goldSha256": digest(arguments.gold), "routeRows": route_count,
                      "reviewStatus": artifact["review"]["status"],
                      **({"independentSha256": digest(arguments.independent)}
                         if arguments.independent else {}),
                      **({"sealedManifestSha256": digest(arguments.sealed_manifest)}
                         if arguments.sealed_manifest else {}),
                      "imageAssessments": len(assessments), "issues": 0}, sort_keys=True))


if __name__ == "__main__":
    main()
