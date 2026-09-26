"""Independent full-source acceptance comparison for Rockingest E2E exports.

The source inventories are produced from the supplied PDF and live source
site. This program reads application output but never supplies it to the
parser or the built-in Codex agents.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

ROUTE_TYPES = {"boulder_problem", "sport_route", "multipitch_route"}
NAME_HEADERS = {"name", "route name", "nome", "nome da via", "via"}
GRADE_HEADERS = {"grade", "grau", "difficulty", "dificuldade", "cotação", "cotacao"}
KNOWN_PROSE_SECTOR_CLAIMS = {
    "s: a / lobo mau the main wall of the bay.",
    "baieta - from either espinhaço or pirolita parking area, follow the obvious trail.",
    "perdido (hard lines on solid rock)",
    "es: a / lobo mau a parede principal da baía.",
    "es recomendados",
    "es de cabo da roca",
    "perdido (linhas duras em rocha sólida)",
}


def norm(value: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().split())


def url_key(value: str) -> tuple:
    parts = urlsplit(value)
    return (parts.scheme, parts.netloc, unicodedata.normalize("NFC", unquote(parts.path or "/")),
            tuple(sorted(parse_qsl(parts.query, keep_blank_values=True))))


def cell(row: dict, index: int) -> str:
    return str(next((item.get("text", "") for item in row.get("cells", [])
                    if item.get("columnIndex") == index), "")).strip()


def headers(table: dict) -> list[str]:
    return [str(item.get("text", "")) if isinstance(item, dict) else str(item)
            for item in table.get("headers", [])]


def route_tables(artifact: dict) -> list[dict]:
    result = []
    for table in artifact.get("tables", []):
        values = [norm(value) for value in headers(table)]
        if any(value in NAME_HEADERS for value in values) and any(value in GRADE_HEADERS for value in values):
            result.append(table)
    return result


def route_rows(table: dict) -> list[dict]:
    names = [norm(value) for value in headers(table)]
    name_index = next(index for index, value in enumerate(names) if value in NAME_HEADERS)
    return [row for row in table.get("rows", []) if cell(row, name_index)
            and not any(item.get("header") or item.get("columnHeader") for item in row.get("cells", []))]


def field(payload: dict, key: str) -> str:
    value = payload.get(key)
    return str(value.get("value") or "") if isinstance(value, dict) else ""


def cites_full_source_row(candidate: dict, source_row: str) -> bool:
    return any(norm(source_row) in norm(citation.get("sourceText"))
               for citation in candidate.get("sourceCitations", []) if isinstance(citation, dict))


def kind_from_fields(fields: dict, source_url: str = "") -> str | None:
    values = " ".join(str(value) for key, value in fields.items()
                      if norm(key) in {"style", "estilo", "type", "tipo", "single/multipitch",
                                       "single/multipitch/boulder"}).casefold()
    if re.search(r"\b(?:boulder|bloco)\b", values):
        return "boulder_problem"
    if re.search(r"\bmultipitch\b", values):
        return "multipitch_route"
    if re.search(r"\b(?:single|sport|traditional|trad|adventure)\b", values):
        return "sport_route"
    if urlsplit(source_url).path.rstrip("/").endswith("/boulder"):
        return "boulder_problem"
    return None


def compare_site(source: dict, app: dict, issues: list[dict], matched_ids: set[str] | None = None) -> dict:
    snapshot = app.get("site") or {}
    if snapshot.get("snapshotStatus") != "completed":
        issues.append({"source": "site", "code": "snapshot_incomplete", "status": snapshot.get("snapshotStatus")})
    expected_pages = {url_key(page["url"]): page for page in source["pages"]}
    actual_pages = {url_key(page["sourceUrl"]): page for page in snapshot.get("pages", [])}
    for key, expected in expected_pages.items():
        actual = actual_pages.get(key)
        if actual is None:
            issues.append({"source": "site", "code": "missing_page", "url": expected["url"]})
            continue
        path = urlsplit(expected["url"]).path
        is_primary_portuguese_page = "/en/" not in path and not urlsplit(expected["url"]).query
        place_type = ("area" if "/norte-zonas/" in path else
                      "sector" if "/sectores/" in path else None)
        if is_primary_portuguese_page and place_type and expected.get("headings"):
            printed_name = expected["headings"][0]
            place_matches = [candidate for candidate in actual.get("candidates", [])
                             if candidate.get("entityType") == place_type
                             and norm(field(candidate.get("rawPayload") or {}, "name")
                                      or candidate.get("displayName")) == norm(printed_name)
                             and any(norm(printed_name) in norm(citation.get("sourceText"))
                                     for citation in candidate.get("sourceCitations", [])
                                     if isinstance(citation, dict))]
            if len(place_matches) != 1:
                issues.append({"source": "site", "code": "place_candidate_count", "url": expected["url"],
                               "entityType": place_type, "name": printed_name,
                               "actual": len(place_matches)})
            elif matched_ids is not None:
                matched_ids.add(str(place_matches[0].get("id")))
        expected_tables = expected["tables"]
        actual_tables = route_tables(actual.get("artifact") or {})
        matched_route_candidates: set[int] = set()
        if len(expected_tables) != len(actual_tables):
            issues.append({"source": "site", "code": "route_table_count", "url": expected["url"],
                           "expected": len(expected_tables), "actual": len(actual_tables)})
        for expected_table, actual_table in zip(expected_tables, actual_tables):
            rows = route_rows(actual_table)
            if len(rows) != len(expected_table["rows"]):
                issues.append({"source": "site", "code": "route_row_count", "url": expected["url"],
                               "expected": len(expected_table["rows"]), "actual": len(rows)})
            table_key = actual_table.get("tableKey") or actual_table.get("renderedTableKey")
            actual_headers = headers(actual_table)
            for row_number, (original, captured) in enumerate(zip(expected_table["rows"], rows)):
                fields = original["fields"]
                original_values = list(fields.values())
                if len(original_values) != len(actual_headers) or any(
                        norm(value) != norm(cell(captured, index)) for index, value in enumerate(original_values)):
                    issues.append({"source": "site", "code": "captured_row_differs", "url": expected["url"],
                                   "row": row_number, "name": next((value for key, value in fields.items()
                                                        if norm(key) in NAME_HEADERS), "")})
                matching = [candidate for candidate in actual.get("candidates", [])
                            if candidate.get("entityType") in ROUTE_TYPES
                            and (candidate.get("normalizedPayload") or {}).get("tableKey") == table_key
                            and (candidate.get("normalizedPayload") or {}).get("renderedTableRowIndex") == captured.get("rowIndex")]
                if len(matching) != 1:
                    issues.append({"source": "site", "code": "candidate_count", "url": expected["url"],
                                   "row": row_number, "actual": len(matching)})
                    continue
                candidate = matching[0]
                matched_route_candidates.add(id(candidate))
                if matched_ids is not None:
                    matched_ids.add(str(candidate.get("id")))
                if not cites_full_source_row(candidate, str(captured.get("text") or "")):
                    issues.append({"source": "site", "code": "candidate_citation", "url": expected["url"], "row": row_number})
                payload = candidate.get("rawPayload") or {}
                source_name = next((str(value) for key, value in fields.items() if norm(key) in NAME_HEADERS), "")
                candidate_name = field(payload, "name") or candidate.get("displayName", "")
                if norm(source_name).removesuffix(" copiar") != norm(candidate_name) and not (
                        source_name in {"?", "??"} and (candidate.get("normalizedPayload") or {}).get("sourceNameState") == "source_placeholder"):
                    issues.append({"source": "site", "code": "candidate_name", "url": expected["url"], "row": row_number})
                grade = next((str(value) for key, value in fields.items() if norm(key) in GRADE_HEADERS), "")
                grade_value = field(payload, "grade")
                grade_raw = str((payload.get("grade") or {}).get("raw") or "")
                variants = (payload.get("tableContext") or {}).get("gradeVariants") or []
                if grade and norm(grade) not in {norm(grade_value), norm(grade_raw)} and not (
                        grade_value and norm(grade).startswith(norm(grade_value) + " (")) and not any(
                        norm(grade) == norm(item.get("rawValue")) for item in variants) and not (
                        grade.startswith("Proj.") and "proj" in norm(field(payload, "description"))):
                    issues.append({"source": "site", "code": "candidate_grade", "url": expected["url"], "row": row_number})
                opened_by = str(fields.get("Opened by") or "").strip()
                if opened_by and opened_by not in {"?", "-"} and norm(opened_by) not in norm(field(payload, "firstAscent")):
                    issues.append({"source": "site", "code": "candidate_first_ascent",
                                   "url": expected["url"], "row": row_number,
                                   "name": source_name, "openedBy": opened_by})
                columns = (payload.get("tableContext") or {}).get("sourceColumns") or []
                # Candidate source columns must exactly match the immutable
                # rendered DOM cells. The separate captured_row_differs check
                # compares those cells with the original page while allowing
                # HTML whitespace folding (including nonbreaking spaces).
                expected_columns = [{"columnIndex": index, "header": header,
                                     "rawValue": cell(captured, index)}
                                    for index, header in enumerate(actual_headers)]
                if columns != expected_columns:
                    issues.append({"source": "site", "code": "candidate_columns", "url": expected["url"], "row": row_number})
                required_kind = kind_from_fields(fields, expected["url"])
                if required_kind and candidate.get("entityType") != required_kind:
                    issues.append({"source": "site", "code": "candidate_kind", "url": expected["url"], "row": row_number,
                                   "expected": required_kind, "actual": candidate.get("entityType")})
                if "/sectores/" in path and expected.get("headings"):
                    sector_name = expected["headings"][0]
                    if norm(field(payload, "sectorName")) != norm(sector_name):
                        issues.append({"source": "site", "code": "candidate_sector", "url": expected["url"],
                                       "row": row_number, "expected": sector_name,
                                       "actual": field(payload, "sectorName")})
        for candidate in actual.get("candidates", []):
            if candidate.get("entityType") in ROUTE_TYPES and id(candidate) not in matched_route_candidates:
                issues.append({"source": "site", "code": "unexpected_candidate", "url": expected["url"],
                               "name": candidate.get("displayName"), "candidateId": candidate.get("id")})
            if candidate.get("entityType") == "sector" and norm(candidate.get("displayName")) in KNOWN_PROSE_SECTOR_CLAIMS:
                issues.append({"source": "site", "code": "unexpected_place_candidate", "url": expected["url"],
                               "name": candidate.get("displayName"), "candidateId": candidate.get("id")})
    for key, actual in actual_pages.items():
        if key not in expected_pages:
            issues.append({"source": "site", "code": "unexpected_page", "url": actual["sourceUrl"]})
    return {"expectedPages": len(expected_pages), "capturedPages": len(actual_pages),
            "expectedRouteRows": sum(len(table["rows"]) for page in source["pages"] for table in page["tables"])}


def compare_pdf(source: dict, app: dict, issues: list[dict], matched_ids: set[str] | None = None) -> dict:
    document = app.get("pdf") or {}
    if source["pdfSha256"] != document.get("sourceSha256"):
        issues.append({"source": "pdf", "code": "wrong_source_hash"})
    page_map = {page["pageNumber"]: page for page in document.get("pages", [])}
    cover = page_map.get(1)
    if cover is not None:
        title = "BLOCOS DA BAÍA DO MEXILHOEIRO"
        area_name = "Baía do Mexilhoeiro"
        if norm(title) not in norm((cover.get("artifact") or {}).get("nativeLayoutText")):
            issues.append({"source": "pdf", "code": "area_heading_not_captured", "page": 1})
        area_matches = [candidate for candidate in cover.get("candidates", [])
                        if candidate.get("entityType") == "area"
                        and norm(field(candidate.get("rawPayload") or {}, "name")
                                 or candidate.get("displayName")) == norm(area_name)
                        and any(norm(title) in norm(citation.get("sourceText"))
                                for citation in candidate.get("sourceCitations", [])
                                if isinstance(citation, dict))]
        if len(area_matches) != 1:
            issues.append({"source": "pdf", "code": "place_candidate_count", "page": 1,
                           "entityType": "area", "name": area_name, "actual": len(area_matches)})
        elif matched_ids is not None:
            matched_ids.add(str(area_matches[0].get("id")))
    sector_by_page = {row["pageNumber"]: row["sector"] for row in source["routes"]}
    for page_number, sector_name in sorted(sector_by_page.items()):
        page = page_map.get(page_number)
        if page is None:
            continue
        printed_heading = f"SECTOR {page_number - 1}: {sector_name}"
        native_text = (page.get("artifact") or {}).get("nativeLayoutText") or ""
        if norm(printed_heading) not in norm(native_text):
            issues.append({"source": "pdf", "code": "sector_heading_not_captured",
                           "page": page_number, "name": sector_name})
        matches = [candidate for candidate in page.get("candidates", [])
                   if candidate.get("entityType") == "sector"
                   and norm(field(candidate.get("rawPayload") or {}, "name")
                            or candidate.get("displayName")) == norm(sector_name)
                   and any(norm(printed_heading) in norm(citation.get("sourceText"))
                           for citation in candidate.get("sourceCitations", [])
                           if isinstance(citation, dict))]
        if len(matches) != 1:
            issues.append({"source": "pdf", "code": "place_candidate_count", "page": page_number,
                           "entityType": "sector", "name": sector_name, "actual": len(matches)})
        elif matched_ids is not None:
            matched_ids.add(str(matches[0].get("id")))
    matched_candidates: dict[int, set[int]] = {}
    for original in source["routes"]:
        page = page_map.get(original["pageNumber"])
        if page is None:
            issues.append({"source": "pdf", "code": "missing_page", "page": original["pageNumber"]})
            continue
        candidates = [candidate for candidate in page.get("candidates", [])
                      if candidate.get("entityType") == "boulder_problem"]
        name = norm(original["name"])
        matching = [candidate for candidate in candidates if norm(field(candidate.get("rawPayload") or {}, "name")
                    or candidate.get("displayName")) == name]
        if original["name"] in {"?", "??"}:
            matching = [candidate for candidate in candidates if
                        str(field(candidate.get("rawPayload") or {}, "sourceLabel")) == str(original["label"])
                        and (candidate.get("normalizedPayload") or {}).get("sourceNameState") == "source_placeholder"]
        if len(matching) != 1:
            issues.append({"source": "pdf", "code": "candidate_count", "page": original["pageNumber"],
                           "name": original["name"], "label": original["label"], "actual": len(matching)})
            continue
        matched_candidates.setdefault(original["pageNumber"], set()).add(id(matching[0]))
        if matched_ids is not None:
            matched_ids.add(str(matching[0].get("id")))
        if not cites_full_source_row(matching[0], original["sourceLine"]):
            issues.append({"source": "pdf", "code": "citation", "page": original["pageNumber"], "name": original["name"]})
        payload = matching[0].get("rawPayload") or {}
        if norm(field(payload, "sectorName")) != norm(original["sector"]):
            issues.append({"source": "pdf", "code": "candidate_sector", "page": original["pageNumber"],
                           "name": original["name"], "expected": original["sector"],
                           "actual": field(payload, "sectorName")})
        if str(field(payload, "sourceLabel")) != str(original["label"]):
            issues.append({"source": "pdf", "code": "source_label", "page": original["pageNumber"], "name": original["name"]})
        if bool(field(payload, "sitStart")) != bool(original["sitStart"]):
            issues.append({"source": "pdf", "code": "sit_start", "page": original["pageNumber"], "name": original["name"]})
        stars = str(field(payload, "classification") or "").count("∗") + str(field(payload, "classification") or "").count("*")
        if (original["stars"] is None and stars) or (original["stars"] is not None and stars != original["stars"]):
            issues.append({"source": "pdf", "code": "classification", "page": original["pageNumber"], "name": original["name"]})
        grade = field(payload, "grade")
        grade_raw = str((payload.get("grade") or {}).get("raw") or "")
        source_grade = original["grade"]
        if source_grade and norm(source_grade) not in {norm(grade), norm(grade_raw)} and not (
                source_grade == "Proj." and "proj" in norm(field(payload, "description"))):
            issues.append({"source": "pdf", "code": "grade", "page": original["pageNumber"], "name": original["name"]})
        description = field(payload, "description")
        if original["description"] and norm(original["description"]) not in norm(description):
            issues.append({"source": "pdf", "code": "description", "page": original["pageNumber"], "name": original["name"]})
        first_ascent = field(payload, "firstAscent")
        if original["firstAscent"] and norm(original["firstAscent"]) not in norm(first_ascent):
            issues.append({"source": "pdf", "code": "first_ascent", "page": original["pageNumber"], "name": original["name"]})
        safety = (matching[0].get("normalizedPayload") or {}).get("safetyWarnings") or []
        if original["expo"] and ("expo!" not in norm(description) or "EXPO" not in safety):
            issues.append({"source": "pdf", "code": "expo_warning", "page": original["pageNumber"], "name": original["name"]})
    for page_number, page in page_map.items():
        for candidate in page.get("candidates", []):
            if candidate.get("entityType") in ROUTE_TYPES and id(candidate) not in matched_candidates.get(page_number, set()):
                issues.append({"source": "pdf", "code": "unexpected_candidate", "page": page_number,
                               "name": candidate.get("displayName"), "candidateId": candidate.get("id")})
    return {"expectedPages": 5, "capturedPages": len(page_map), "expectedRoutes": len(source["routes"]),
            "descriptions": sum(bool(row["description"]) for row in source["routes"]),
            "firstAscents": sum(bool(row["firstAscent"]) for row in source["routes"]),
            "expoWarnings": sum(row["expo"] for row in source["routes"])}


def compare_agent_proposals(site_source: dict, pdf_source: dict, app: dict,
                            matched_ids: set[str], issues: list[dict]) -> None:
    """Check the built-in agent's actual review output, including edited facts."""
    effective: dict[str, dict] = {}
    for kind in ("site", "pdf"):
        document = app.get(kind) or {}
        pages = []
        for page in document.get("pages", []):
            edited_candidates = []
            for candidate in page.get("candidates", []):
                proposal = candidate.get("proposal")
                candidate_id = str(candidate.get("id"))
                if not isinstance(proposal, dict):
                    issues.append({"source": kind, "code": "agent_proposal_missing", "candidateId": candidate_id})
                    edited_candidates.append(candidate)
                    continue
                decision = proposal.get("decision")
                if not isinstance(decision, dict) or decision.get("candidateId") != candidate_id:
                    issues.append({"source": kind, "code": "agent_proposal_invalid", "candidateId": candidate_id})
                    edited_candidates.append(candidate)
                    continue
                action = decision.get("decision")
                if action not in {"approved", "edited", "rejected", "needs_more_context"} or not str(decision.get("rationale") or "").strip():
                    issues.append({"source": kind, "code": "agent_proposal_invalid", "candidateId": candidate_id})
                if decision.get("checkedCitations") is not True:
                    issues.append({"source": kind, "code": "agent_citations_unchecked", "candidateId": candidate_id})
                payload = candidate.get("rawPayload") or {}
                unknown = field(payload, "name") in {"?", "??"} or field(payload, "grade") in {"?", "??"}
                if candidate_id in matched_ids and action not in {"approved", "edited"}:
                    if not (unknown and action == "needs_more_context" and decision.get("requiresHuman") is True):
                        issues.append({"source": kind, "code": "agent_source_fact_not_reviewable", "candidateId": candidate_id,
                                       "decision": action})
                edited = proposal.get("editedPayload") or decision.get("editedPayload")
                if action == "edited":
                    if not isinstance(edited, dict):
                        issues.append({"source": kind, "code": "agent_edit_invalid", "candidateId": candidate_id})
                    else:
                        candidate = {**candidate, "rawPayload": edited}
                if action in {"approved", "edited"} or (
                        candidate_id in matched_ids and unknown and action == "needs_more_context"
                        and decision.get("requiresHuman") is True):
                    edited_candidates.append(candidate)
            pages.append({**page, "candidates": edited_candidates})
        effective[kind] = {**document, "pages": pages}
    proposed_issues: list[dict] = []
    compare_site(site_source, effective, proposed_issues)
    compare_pdf(pdf_source, effective, proposed_issues)
    field_codes = {"candidate_count", "place_candidate_count", "unexpected_candidate", "unexpected_place_candidate", "candidate_name", "candidate_grade", "candidate_first_ascent", "candidate_sector",
                   "candidate_columns", "candidate_kind", "candidate_citation", "grade", "description",
                   "first_ascent", "expo_warning", "citation", "source_label", "sit_start", "classification"}
    issues.extend({**issue, "code": "agent_" + issue["code"]} for issue in proposed_issues
                  if issue["code"] in field_codes)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-inventory", required=True)
    parser.add_argument("--pdf-inventory", required=True)
    parser.add_argument("--app-export", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--require-agent-proposals", action="store_true")
    args = parser.parse_args()
    load = lambda path: json.loads(Path(path).read_text(encoding="utf-8"))
    app = load(args.app_export)
    issues: list[dict] = []
    site_source = load(args.site_inventory)
    pdf_source = load(args.pdf_inventory)
    matched_ids: set[str] = set()
    summary = {"site": compare_site(site_source, app, issues, matched_ids),
               "pdf": compare_pdf(pdf_source, app, issues, matched_ids)}
    if args.require_agent_proposals:
        compare_agent_proposals(site_source, pdf_source, app, matched_ids, issues)
    report = {"passed": not issues,
              "appExportSha256": hashlib.sha256(Path(args.app_export).read_bytes()).hexdigest(),
              "summary": summary, "issueCounts": dict(Counter(item["code"] for item in issues)),
              "issues": issues}
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"passed": not issues, "summary": summary, "issueCounts": report["issueCounts"]}))
    raise SystemExit(0 if not issues else 1)


if __name__ == "__main__":
    main()
