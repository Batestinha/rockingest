"""Admit only source-verified built-in PDF review findings to the isolated QA patcher.

This script does not create review findings or edit parser candidates. The
comparison is independent of Rockingest's model output and uses the inspected
PDF route inventory and the immutable PDF layout/image review receipts.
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

from compare_sources import norm

RUN_ID = "d1a991dc-6abd-4e67-a35b-f746fc1dfbdf"
PARSER_VERSION = "worker-heuristic-v32"
GAP_KEY = "qa:pdf-v32:verified-routes-and-sectors"
SECTORS = {2: "Bikini", 4: "Porco Voador", 5: "Preto e Branco"}
ROUTE_FIELDS = {2: {"Salto Olímpico", "Quebra Coco"},
                3: {"Portuguesóide"}}


def selected(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute("""SELECT f.id::text AS finding_id,r.id::text AS review_id,
           p.id::text AS source_page_id,p.source_document_id::text AS source_document_id,
           p.page_number,p.artifact,r.summary_json,r.deterministic_parser_version,
           f.finding_type,f.entity_type,f.evidence_text,f.reason,
           f.current_value_json,f.suggested_value_json
           FROM llm_runtime_review_findings f JOIN llm_runtime_reviews r ON r.id=f.review_id
           JOIN source_pages p ON p.id=r.source_page_id
           WHERE r.ingestion_run_id=%s AND p.page_number BETWEEN 2 AND 5
             AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest
                       WHERE latest.source_page_id=p.id
                       ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
           ORDER BY p.page_number,f.id""", (RUN_ID,)).fetchall()
    chosen = []
    for row in rows:
        fact = (row["suggested_value_json"] or {}).get("expectedFact") or {}
        page = row["page_number"]
        if (row["finding_type"] == "missing_candidate" and row["entity_type"] == "sector"
                and norm(fact.get("displayName")) == norm(SECTORS.get(page))):
            chosen.append(row)
        elif (row["finding_type"] == "normalization_error"
              and row["entity_type"] == "boulder_problem"
              and fact.get("displayName") in ROUTE_FIELDS.get(page, set())):
            chosen.append(row)
        elif (page == 3 and row["finding_type"] == "missing_candidate"
              and row["entity_type"] == "boulder_problem"
              and fact.get("displayName") == "?" and fact.get("sourceLabel") in {"8", "10"}):
            chosen.append(row)
    # The current Americanóide finding prepends a visually inferred shared 7
    # to sourceText, so it is not an exact native source line and is excluded.
    assert len(chosen) == 8, [(r["page_number"], r["finding_type"],
                              (r["suggested_value_json"] or {}).get("expectedFact", {}).get("displayName"))
                             for r in chosen]
    return chosen


def verify(conn: psycopg.Connection, row: dict, inventory: dict) -> None:
    fact = row["suggested_value_json"]["expectedFact"]
    page = row["page_number"]
    assert row["deterministic_parser_version"] == PARSER_VERSION
    assert fact["extractionVersion"] == PARSER_VERSION
    assert fact["sourcePageId"] == row["source_page_id"]
    assert row["summary_json"]["checklist"].get("checkedPageImage") is True
    assert fact["sourceText"] in row["artifact"].get("nativeLayoutText", ""), (page, fact["displayName"])
    assert norm(fact["displayName"]) in norm(fact["sourceText"]) or (
        fact["displayName"] == "?" and fact.get("sourceBlankNameVerified") is True)
    if fact["entityType"] == "sector":
        assert row["finding_type"] == "missing_candidate"
        assert fact["sourceText"] == f"SECTOR {page - 1}: {SECTORS[page].upper()}"
        assert norm(fact["displayName"]) == norm(SECTORS[page])
        assert not conn.execute("""SELECT 1 FROM candidate_entities WHERE ingestion_run_id=%s
             AND source_page_id=%s AND entity_type='sector' AND lower(display_name)=lower(%s)""",
             (RUN_ID, row["source_page_id"], fact["displayName"])).fetchone()
        return

    assert fact["entityType"] == "boulder_problem"
    routes = [route for route in inventory["routes"] if route["pageNumber"] == page
              and (norm(route["name"]) == norm(fact["displayName"]))]
    if fact["displayName"] == "?":
        routes = [route for route in routes if route["label"] == fact.get("sourceLabel")]
    assert len(routes) == 1, (page, fact["displayName"], len(routes))
    route = routes[0]
    assert norm(route["sourceLine"]) in norm(fact["sourceText"])
    if fact.get("grade") is not None:
        assert fact["grade"] == route["grade"], (page, fact["displayName"],
                                                 fact["grade"], route["grade"])
    if fact.get("sourceLabel") is not None:
        assert fact["sourceLabel"] == route["label"]
    if fact.get("firstAscent") is not None:
        assert fact["firstAscent"] == route["firstAscent"]
    if fact.get("description") is not None:
        assert fact["description"] == route["description"]
    if fact.get("sitStart") is not None:
        assert fact["sitStart"] is True and route["sitStart"] is True
    if fact.get("safetyWarnings") is not None:
        assert fact["safetyWarnings"] == ["EXPO"] and route["expo"] is True
    if fact["displayName"] == "?":
        assert row["finding_type"] == "missing_candidate"
        assert fact["sourceBlankNameVerified"] is True
        assert fact["sourceNameState"] == "source_placeholder"
    elif page == 2:
        assert fact["firstAscent"] == route["firstAscent"]
    else:
        assert fact["sourceLabel"] == "7" and fact["sourceSharedLabelVerified"] is True
    candidates = conn.execute("""SELECT display_name,raw_payload FROM candidate_entities
        WHERE ingestion_run_id=%s AND source_page_id=%s AND entity_type='boulder_problem'
        AND display_name=%s""", (RUN_ID, row["source_page_id"], fact["displayName"])).fetchall()
    if fact["displayName"] == "?":
        assert not candidates
    else:
        assert len(candidates) == 1
        field = "firstAscent" if page == 2 else "sourceLabel"
        assert (candidates[0]["raw_payload"].get(field) or {}).get("value") != fact[field]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf-inventory", required=True, type=Path)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    inventory = json.loads(args.pdf_inventory.read_text())
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        sha = conn.execute("""SELECT d.sha256 FROM ingestion_runs r JOIN source_documents d
            ON d.id=r.source_document_id WHERE r.id=%s""", (RUN_ID,)).fetchone()
        assert sha and sha["sha256"] == inventory["pdfSha256"]
        prior = conn.execute("SELECT id::text,status FROM parser_gap_clusters WHERE gap_key=%s",
                             (GAP_KEY,)).fetchone()
        if prior:
            print(json.dumps({"existingCluster": prior}))
            return
        chosen = selected(conn)
        for row in chosen:
            verify(conn, row, inventory)
        print(json.dumps({"sourceVerifiedAgentFindings": len(chosen), "wouldCommit": args.commit}))
        if not args.commit:
            return
        with conn.transaction():
            cluster_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO parser_gap_clusters
                (id,status,component,gap_key,summary,parser_version,severity,accepted_count,
                 source_document_count,finding_count,eligibility_json,first_seen_at,last_seen_at)
                VALUES (%s,'collecting','route_parser',%s,%s,%s,'high',%s,1,%s,%s,now(),now())""",
                (cluster_id, GAP_KEY,
                 "Preserve PDF route facts and printed sector headings",
                 PARSER_VERSION, len(chosen), len(chosen),
                 Jsonb({"eligible": True,
                        "basis": "isolated_qa_verified_against_inspected_pdf_image_and_inventory",
                        "sourceCount": len(chosen)})))
            for row in chosen:
                conn.execute("""INSERT INTO parser_gap_evidence
                    (cluster_id,source_kind,source_id,source_document_id,source_page_id,review_id,
                     parser_version,component,gap_key,human_status,severity,finding_type,entity_type,
                     evidence_text,problem,current_value_json,suggested_value_json)
                    VALUES (%s,'runtime_review_finding',%s,%s,%s,%s,%s,'route_parser',%s,
                            'accepted','high',%s,%s,%s,%s,%s,%s)""",
                    (cluster_id,row["finding_id"],row["source_document_id"],row["source_page_id"],
                     row["review_id"],PARSER_VERSION,GAP_KEY,row["finding_type"],row["entity_type"],
                     row["evidence_text"],row["reason"],
                     Jsonb(row["current_value_json"]) if row["current_value_json"] is not None else None,
                     Jsonb(row["suggested_value_json"]) if row["suggested_value_json"] is not None else None))
            conn.execute("UPDATE parser_gap_clusters SET status='eligible',updated_at=now() WHERE id=%s",
                         (cluster_id,))
        print(json.dumps({"clusterId": cluster_id, "status": "eligible", "acceptedCount": len(chosen)}))


if __name__ == "__main__":
    main()
