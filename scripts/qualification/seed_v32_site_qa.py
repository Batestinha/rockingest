"""Admit source-verified built-in site review findings to isolated QA auto-patching.

This script never authors a review finding or changes a parser candidate.
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from compare_sources import kind_from_fields, norm

RUN_ID = "178ca330-bf94-43a6-85a4-5f863ad351ad"
VERSION = "worker-heuristic-v32"
GAP_KEY = "qa:site-v32:verified-place-row-and-typed-fields"
SELECTED_PAGES = (10, 43, 54)
PLACE_NAMES = {43: {"Biscaia", "Figueira do Guincho", "Tornadinho"},
               54: {"LOBO MAU", "ALTO LOBO MAU", "CONTRA LOBO", "PROMONTÓRIO",
                    "MAMINHAS", "BAIA DAS CAIXAS"}}
ROUTE_TYPES = {"sport_route", "multipitch_route", "boulder_problem"}


def source_row(page: dict, fact: dict) -> tuple[dict, dict]:
    for table in page["artifact"].get("tables", []):
        if fact.get("tableKey") not in (table.get("tableKey"), table.get("renderedTableKey")):
            continue
        matches = [row for row in table.get("rows", [])
                   if row.get("rowIndex") == fact.get("renderedTableRowIndex")]
        assert len(matches) == 1, (page["page_number"], fact)
        row = matches[0]
        assert row["text"] == fact["sourceText"]
        headers = table["headers"]
        cells = {cell["columnIndex"]: cell.get("text", "")
                 for cell in row.get("cells", []) if isinstance(cell, dict)}
        return table, {header: cells.get(i, "") for i, header in enumerate(headers)}
    raise AssertionError((page["page_number"], fact.get("tableKey")))


def verify(conn: psycopg.Connection, row: dict, inventory: dict) -> None:
    page = row["page_number"]
    source = next(p for p in inventory["pages"] if p["url"] == row["source_url"])
    fact = ((row["current_value_json"] if row["finding_type"] == "wrong_candidate"
             else row["suggested_value_json"]) or {}).get("expectedFact") or {}
    assert row["deterministic_parser_version"] == VERSION
    assert fact["extractionVersion"] == VERSION
    assert fact["sourcePageId"] == row["source_page_id"]
    assert row["source_url"].startswith("https://www.cabodaroca.pt/")
    assert fact["sourceText"] == row["evidence_text"]
    candidates = conn.execute("""SELECT entity_type::text,display_name,raw_payload,
        normalized_payload,source_citations FROM candidate_entities
        WHERE ingestion_run_id=%s AND source_page_id=%s""",
        (RUN_ID, row["source_page_id"])).fetchall()

    if row["finding_type"] == "wrong_candidate":
        assert page == 54 and row["entity_type"] == "sector"
        assert fact["displayName"].startswith("es: A / LOBO MAU")
        assert any(c["entity_type"] == "sector" and c["display_name"] == fact["displayName"]
                   and any(cite.get("sourceText") == fact["sourceText"]
                           for cite in c["source_citations"] or []) for c in candidates)
        return

    if row["entity_type"] in ("area", "sector"):
        assert row["finding_type"] == "missing_candidate"
        assert fact["displayName"] in PLACE_NAMES[page]
        assert norm(fact["displayName"]) in norm(fact["sourceText"])
        assert any(fact["sourceText"] in block.get("text", "")
                   for block in row["artifact"].get("textBlocks", []))
        if fact["entityType"] == "area":
            assert page == 43 and source["headings"][0] == fact["displayName"]
        else:
            assert fact["entityType"] == "sector"
        assert not any(c["entity_type"] == fact["entityType"]
                       and norm(c["display_name"]) == norm(fact["displayName"])
                       for c in candidates)
        return

    assert row["entity_type"] in ROUTE_TYPES
    assert page in (10, 54)
    table, fields = source_row(row, fact)
    inventory_table = source["tables"][table["tableIndex"]]
    inventory_row = inventory_table["rows"][fact["renderedTableRowIndex"] - 1]
    assert inventory_row["fields"] == fields
    assert fact["entityType"] == kind_from_fields(fields, row["source_url"])
    assert fact["displayName"] == fields["Route Name"]
    if fact.get("firstAscent") is not None:
        assert fact["firstAscent"] == fields["Opened by"]
        assert fact["firstAscent"] not in ("?", "-")
    if fact.get("sectorName") is not None:
        assert fact["sectorName"] == fields["Sub Sector"]
    located = [c for c in candidates if c["entity_type"] in ROUTE_TYPES
               and c["normalized_payload"].get("tableKey") == fact["tableKey"]
               and c["normalized_payload"].get("renderedTableRowIndex") == fact["renderedTableRowIndex"]]
    if row["finding_type"] == "missing_candidate":
        assert page == 54 and fact["renderedTableRowIndex"] == 6 and not located
        assert fact["sourceLabel"] == "2"
    else:
        assert row["finding_type"] == "normalization_error" and len(located) == 1
        for key in ("firstAscent", "sectorName"):
            if fact.get(key) is not None:
                assert (located[0]["raw_payload"].get(key) or {}).get("value") != fact[key]


def selected(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute("""SELECT f.id::text finding_id,r.id::text review_id,
        p.id::text source_page_id,p.source_document_id::text source_document_id,
        p.page_number,p.artifact,w.source_url,r.deterministic_parser_version,
        f.finding_type,f.entity_type,f.evidence_text,f.reason,
        f.current_value_json,f.suggested_value_json
        FROM llm_runtime_review_findings f JOIN llm_runtime_reviews r ON r.id=f.review_id
        JOIN source_pages p ON p.id=r.source_page_id
        JOIN web_snapshot_pages w ON w.id=p.web_snapshot_page_id
        WHERE r.ingestion_run_id=%s AND p.page_number=ANY(%s)
        AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest
                  WHERE latest.source_page_id=p.id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
        ORDER BY p.page_number,f.id""", (RUN_ID, list(SELECTED_PAGES))).fetchall()
    chosen = []
    for row in rows:
        fact = ((row["current_value_json"] if row["finding_type"] == "wrong_candidate"
                 else row["suggested_value_json"]) or {}).get("expectedFact") or {}
        page = row["page_number"]
        if page == 10 and row["finding_type"] == "normalization_error" and fact.get("firstAscent"):
            chosen.append(row)
        elif page == 43 and row["finding_type"] == "missing_candidate" \
                and fact.get("displayName") in PLACE_NAMES[43]:
            chosen.append(row)
        elif page == 54 and ((row["entity_type"] in ROUTE_TYPES
                              and row["finding_type"] in ("normalization_error", "missing_candidate"))
                             or (row["entity_type"] == "sector"
                                 and (row["finding_type"] == "wrong_candidate"
                                      or fact.get("displayName") in PLACE_NAMES[54]))):
            chosen.append(row)
    assert len(chosen) == 25, [(r["page_number"], r["finding_type"], r["entity_type"])
                               for r in chosen]
    return chosen


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-inventory", required=True, type=Path)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    inventory = json.loads(args.site_inventory.read_text())
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        prior = conn.execute("SELECT id::text,status FROM parser_gap_clusters WHERE gap_key=%s",
                             (GAP_KEY,)).fetchone()
        if prior:
            print(json.dumps({"existingCluster": prior}))
            return
        findings = selected(conn)
        for row in findings:
            verify(conn, row, inventory)
        print(json.dumps({"sourceVerifiedAgentFindings": len(findings), "wouldCommit": args.commit}))
        if not args.commit:
            return
        with conn.transaction():
            cluster_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO parser_gap_clusters
                (id,status,component,gap_key,summary,parser_version,severity,accepted_count,
                 source_document_count,finding_count,eligibility_json,first_seen_at,last_seen_at)
                VALUES (%s,'collecting','route_parser',%s,%s,%s,'high',%s,1,%s,%s,now(),now())""",
                (cluster_id,GAP_KEY,"Preserve named places, route rows, typed fields, and reject prose sectors",
                 VERSION,len(findings),len(findings),
                 Jsonb({"eligible": True,"basis": "isolated_qa_verified_against_site_inventory_and_captured_dom",
                        "sourceCount": len(findings)})))
            for row in findings:
                conn.execute("""INSERT INTO parser_gap_evidence
                    (cluster_id,source_kind,source_id,source_document_id,source_page_id,review_id,
                     parser_version,component,gap_key,human_status,severity,finding_type,entity_type,
                     evidence_text,problem,current_value_json,suggested_value_json)
                    VALUES (%s,'runtime_review_finding',%s,%s,%s,%s,%s,'route_parser',%s,
                            'accepted','high',%s,%s,%s,%s,%s,%s)""",
                    (cluster_id,row["finding_id"],row["source_document_id"],row["source_page_id"],
                     row["review_id"],VERSION,GAP_KEY,row["finding_type"],row["entity_type"],
                     row["evidence_text"],row["reason"],
                     Jsonb(row["current_value_json"]) if row["current_value_json"] is not None else None,
                     Jsonb(row["suggested_value_json"]) if row["suggested_value_json"] is not None else None))
            conn.execute("UPDATE parser_gap_clusters SET status='eligible',updated_at=now() WHERE id=%s",
                         (cluster_id,))
        print(json.dumps({"clusterId": cluster_id,"status": "eligible","acceptedCount": len(findings)}))


if __name__ == "__main__":
    main()
