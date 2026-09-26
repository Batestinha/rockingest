"""Verify PDF reviewer facts against the inspected guide before QA auto-patching.

The guide page image was independently inspected. This script copies only
existing Rockingest agent findings whose facts match that source inventory.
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


RUN_ID = "d4ca2a09-72c7-4de4-95d6-7c8c182c703f"
PARSER_VERSION = "worker-heuristic-v30"
GAP_KEY = "qa:pdf-v30:source-verified-ascents-and-blank-rows"
ACCEPT = {2: {"Salto Olímpico", "Quebra Coco"},
          3: {"?", "Portuguesóide"}}


def selected_review_findings(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT f.id::text finding_id,r.id::text review_id,p.id::text source_page_id,
                  p.source_document_id::text source_document_id,p.page_number,p.artifact,
                  p.text_content,r.summary_json,r.deterministic_parser_version,
                  f.finding_type,f.entity_type,f.evidence_text,f.reason,
                  f.current_value_json,f.suggested_value_json
           FROM llm_runtime_review_findings f
           JOIN llm_runtime_reviews r ON r.id=f.review_id
           JOIN source_pages p ON p.id=r.source_page_id
           WHERE r.ingestion_run_id=%s AND p.page_number IN (2,3)
             AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest
                       WHERE latest.source_page_id=p.id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
           ORDER BY p.page_number,f.id""",
        (RUN_ID,),
    ).fetchall()
    selected = [row for row in rows if
                (row["page_number"] == 2 and row["finding_type"] == "normalization_error"
                 and row["suggested_value_json"]["expectedFact"]["displayName"] in ACCEPT[2]) or
                (row["page_number"] == 3 and row["finding_type"] == "missing_candidate"
                 and row["suggested_value_json"]["expectedFact"]["sourceLabel"] in {"8", "10"}) or
                (row["page_number"] == 3 and row["finding_type"] == "normalization_error"
                 and row["suggested_value_json"]["expectedFact"]["displayName"] == "Portuguesóide")]
    assert len(selected) == 5, [(r["page_number"], r["finding_type"]) for r in selected]
    return selected


def check_finding(conn: psycopg.Connection, finding: dict, inventory: dict) -> None:
    page = finding["page_number"]
    fact = finding["suggested_value_json"]["expectedFact"]
    assert finding["deterministic_parser_version"] == PARSER_VERSION
    assert fact["extractionVersion"] == PARSER_VERSION
    assert fact["sourcePageId"] == finding["source_page_id"]
    assert fact["entityType"] == "boulder_problem"
    assert fact["sourceText"] in finding["artifact"].get("nativeLayoutText", "")
    assert finding["summary_json"]["checklist"].get("checkedPageImage") is True or (
        page == 2 and finding["summary_json"]["checklist"].get("pageImageInspected") is True)
    if page == 2:
        assert fact["sourceText"] == finding["evidence_text"]
    routes = [route for route in inventory["routes"] if route["pageNumber"] == page
              and route["name"] == fact["displayName"]]
    if fact["displayName"] == "?":
        routes = [route for route in routes if route["label"] == fact["sourceLabel"]]
    assert len(routes) == 1, (page, fact["displayName"], len(routes))
    route = routes[0]
    assert fact.get("grade") == route["grade"]
    assert norm(route["sourceLine"]) in norm(fact["sourceText"])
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
        assert fact["sourceBlankNameVerified"] is True
        assert fact["sourceNameState"] == "source_placeholder"
    if fact["displayName"] == "Portuguesóide":
        assert fact["sourceLabel"] == "7"

    candidates = conn.execute(
        """SELECT display_name,raw_payload FROM candidate_entities
           WHERE ingestion_run_id=%s AND source_page_id=%s AND entity_type='boulder_problem'""",
        (RUN_ID, finding["source_page_id"]),
    ).fetchall()
    matching = [candidate for candidate in candidates if candidate["display_name"] == fact["displayName"]]
    if fact["displayName"] == "?":
        assert not matching
    elif page == 2:
        assert len(matching) == 1
        actual = matching[0]["raw_payload"].get("firstAscent") or {}
        assert actual.get("value") != fact["firstAscent"]
    else:
        assert len(matching) == 1
        actual = matching[0]["raw_payload"].get("sourceLabel") or {}
        assert actual.get("value") != fact["sourceLabel"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf-inventory", required=True, type=Path)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    inventory = json.loads(args.pdf_inventory.read_text())
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        document = conn.execute(
            "SELECT d.sha256 FROM ingestion_runs r JOIN source_documents d ON d.id=r.source_document_id WHERE r.id=%s",
            (RUN_ID,),
        ).fetchone()
        assert document and document["sha256"] == inventory["pdfSha256"]
        existing = conn.execute(
            "SELECT id::text,status FROM parser_gap_clusters WHERE parser_version=%s AND gap_key=%s",
            (PARSER_VERSION, GAP_KEY),
        ).fetchone()
        if existing:
            print(json.dumps({"existingCluster": existing}))
            return
        selected = selected_review_findings(conn)
        for finding in selected:
            check_finding(conn, finding, inventory)
        print(json.dumps({"sourceVerifiedAgentFindings": len(selected),
                          "byPage": {2: 2, 3: 3},
                          "rejectedReviewerClaim": "Americanóide was labeled 6 by the agent; the inspected image prints a shared 7",
                          "wouldCommit": args.commit}))
        if not args.commit:
            return
        with conn.transaction():
            cluster_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO parser_gap_clusters
                   (id,status,component,gap_key,summary,parser_version,severity,accepted_count,
                    source_document_count,finding_count,eligibility_json,first_seen_at,last_seen_at)
                   VALUES (%s,'collecting','route_parser',%s,%s,%s,'high',%s,1,%s,%s,now(),now())""",
                (cluster_id, GAP_KEY,
                 "Preserve PDF first ascents, visually blank route rows, and shared route number",
                 PARSER_VERSION, len(selected), len(selected),
                 Jsonb({"eligible": True,
                        "basis": "isolated_qa_verified_against_inspected_pdf_image_and_inventory",
                        "sourceCount": len(selected)})),
            )
            for row in selected:
                conn.execute(
                    """INSERT INTO parser_gap_evidence
                       (cluster_id,source_kind,source_id,source_document_id,source_page_id,review_id,
                        parser_version,component,gap_key,human_status,severity,finding_type,entity_type,
                        evidence_text,problem,current_value_json,suggested_value_json)
                       VALUES (%s,'runtime_review_finding',%s,%s,%s,%s,%s,'route_parser',%s,
                         'accepted','high',%s,%s,%s,%s,%s,%s)""",
                    (cluster_id, row["finding_id"], row["source_document_id"], row["source_page_id"],
                     row["review_id"], PARSER_VERSION, GAP_KEY, row["finding_type"],
                     row["entity_type"], row["evidence_text"], row["reason"],
                     Jsonb(row["current_value_json"]) if row["current_value_json"] is not None else None,
                     Jsonb(row["suggested_value_json"]) if row["suggested_value_json"] is not None else None),
                )
            conn.execute("UPDATE parser_gap_clusters SET status='eligible',updated_at=now() WHERE id=%s",
                         (cluster_id,))
        print(json.dumps({"clusterId": cluster_id, "status": "eligible", "acceptedCount": len(selected)}))


if __name__ == "__main__":
    main()
