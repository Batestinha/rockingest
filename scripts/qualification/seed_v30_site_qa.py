"""Source-check selected built-in reviewer findings before QA auto-patching.

This operates only on the isolated qualification database. It copies existing
agent findings into an eligible parser-gap cluster; it never creates findings
or changes the parser.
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


RUN_ID = "4666e80e-a622-4bfc-88e9-091f1d0ee561"
PARSER_VERSION = "worker-heuristic-v30"
GAP_KEY = "qa:site-v30:verified-kind-missing-and-narrative-claims"
SOURCE_URLS = {
    71: "https://www.cabodaroca.pt/sport",
    76: "https://www.cabodaroca.pt/boulder",
    78: "https://www.cabodaroca.pt/history",
}
EXPECTED_COUNTS = {71: 41, 76: 3, 78: 6}
EXPECTED_VERIFIED_COUNTS = {71: 31, 76: 3, 78: 5}
ROUTE_TYPES = {"sport_route", "boulder_problem", "multipitch_route"}


def source_table_row(page: dict, text: str) -> tuple[dict, dict, dict]:
    matches = []
    for table in page["artifact"].get("tables", []):
        headers = [str(h.get("text") or "") if isinstance(h, dict) else str(h)
                   for h in table.get("headers", [])]
        for row in table.get("rows", []):
            if row.get("text") == text:
                cells = {cell.get("columnIndex"): str(cell.get("text") or "")
                         for cell in row.get("cells", []) if isinstance(cell, dict)}
                matches.append((table, row, {header: cells.get(i, "") for i, header in enumerate(headers)}))
    assert len(matches) == 1, (page["page_number"], text[:100], len(matches))
    return matches[0]


def check_site_finding(conn: psycopg.Connection, row: dict, inventory: dict) -> None:
    page_number = row["page_number"]
    assert row["source_url"] == SOURCE_URLS[page_number], row["source_url"]
    assert row["deterministic_parser_version"] == PARSER_VERSION
    expected_source_page = next(page for page in inventory["pages"] if page["url"] == row["source_url"])
    fact_payload = row["current_value_json"] if row["finding_type"] == "wrong_candidate" else row["suggested_value_json"]
    fact = fact_payload["expectedFact"]
    assert fact["sourcePageId"] == row["source_page_id"]
    assert fact["extractionVersion"] == PARSER_VERSION
    assert fact["sourceText"] == row["evidence_text"]

    if page_number == 78:
        assert row["finding_type"] == "wrong_candidate"
        assert fact["entityType"] == "boulder_problem"
        assert not expected_source_page["tables"]
        candidates = conn.execute(
            """SELECT display_name,entity_type::text,source_citations FROM candidate_entities
               WHERE ingestion_run_id=%s AND source_page_id=%s AND display_name=%s""",
            (RUN_ID, row["source_page_id"], fact["displayName"]),
        ).fetchall()
        assert any(candidate["entity_type"] == fact["entityType"]
                   and any(citation.get("sourceText") == fact["sourceText"]
                           for citation in candidate["source_citations"] or [])
                   for candidate in candidates), fact["displayName"]
        # These are prose fragments parsed as route names, not the named
        # historical routes mentioned elsewhere in the same source page.
        assert len(fact["displayName"].split()) >= 2
        return

    table, source_row, fields = source_table_row(row, fact["sourceText"])
    inventory_rows = [item for section in expected_source_page["tables"] for item in section["rows"]
                      if list(item["fields"].values()) == list(fields.values())]
    assert len(inventory_rows) == 1, (page_number, fact["sourceText"][:90])
    source_name = next(value for key, value in fields.items()
                       if norm(key) in {"name", "route name", "nome", "nome da via"})
    source_grade = next(value for key, value in fields.items()
                        if norm(key) in {"grade", "grau", "difficulty", "dificuldade"})
    assert fact["displayName"] == source_name
    assert fact.get("grade") == source_grade
    assert fact["entityType"] == kind_from_fields(fields, row["source_url"])
    if fact.get("sourceLabel") is not None:
        assert fact["sourceLabel"] == fields.get("#")

    matching = conn.execute(
        """SELECT entity_type::text FROM candidate_entities
           WHERE ingestion_run_id=%s AND source_page_id=%s
             AND entity_type::text=ANY(%s)
             AND normalized_payload->>'tableKey'=%s
             AND normalized_payload->>'renderedTableRowIndex'=%s""",
        (RUN_ID, row["source_page_id"], list(ROUTE_TYPES),
         table.get("tableKey") or table.get("renderedTableKey"), str(source_row["rowIndex"])),
    ).fetchall()
    if page_number == 71:
        assert row["finding_type"] == "normalization_error"
        assert [candidate["entity_type"] for candidate in matching] == ["boulder_problem"]
    else:
        assert row["finding_type"] == "missing_candidate"
        assert not matching


def selected_reviews(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT f.id::text finding_id,r.id::text review_id,p.id::text source_page_id,
                  p.source_document_id::text source_document_id,p.page_number,p.artifact,
                  w.source_url,r.deterministic_parser_version,f.finding_type,f.entity_type,
                  f.evidence_text,f.reason,f.current_value_json,f.suggested_value_json
           FROM llm_runtime_review_findings f
           JOIN llm_runtime_reviews r ON r.id=f.review_id
           JOIN source_pages p ON p.id=r.source_page_id
           JOIN web_snapshot_pages w ON w.id=p.web_snapshot_page_id
           WHERE r.ingestion_run_id=%s AND p.page_number=ANY(%s)
             AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest
                       WHERE latest.source_page_id=p.id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
           ORDER BY p.page_number,f.id""",
        (RUN_ID, list(SOURCE_URLS)),
    ).fetchall()
    selected = [row for row in rows if
                (row["page_number"] == 71 and row["finding_type"] == "normalization_error") or
                (row["page_number"] == 76 and row["finding_type"] == "missing_candidate") or
                (row["page_number"] == 78 and row["finding_type"] == "wrong_candidate")]
    counts = {page: sum(row["page_number"] == page for row in selected) for page in SOURCE_URLS}
    assert counts == EXPECTED_COUNTS, counts
    return selected


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-inventory", required=True, type=Path)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    inventory = json.loads(args.site_inventory.read_text())
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        existing = conn.execute(
            "SELECT id::text,status FROM parser_gap_clusters WHERE parser_version=%s AND gap_key=%s",
            (PARSER_VERSION, GAP_KEY),
        ).fetchone()
        if existing:
            print(json.dumps({"existingCluster": existing}))
            return
        proposed = selected_reviews(conn)
        selected = []
        rejected = []
        for row in proposed:
            try:
                check_site_finding(conn, row, inventory)
            except AssertionError as error:
                rejected.append({"findingId": row["finding_id"], "page": row["page_number"],
                                 "reason": str(error)[:200]})
            else:
                selected.append(row)
        verified_counts = {page: sum(row["page_number"] == page for row in selected)
                           for page in SOURCE_URLS}
        print(json.dumps({"sourceVerifiedAgentFindings": len(selected),
                          "verifiedByPage": verified_counts,
                          "rejectedForSourceMismatch": rejected,
                          "deferredFinding": "Baía das Quatro Pedras repeats an identical source row; its review finding lacks row identity",
                          "rejectedReviewFindings": "Muay Thai 5 and history missing-route claims",
                          "wouldCommit": args.commit}))
        if not args.commit:
            return
        assert verified_counts == EXPECTED_VERIFIED_COUNTS, verified_counts
        assert len(rejected) == sum(EXPECTED_COUNTS.values()) - sum(EXPECTED_VERIFIED_COUNTS.values())
        with conn.transaction():
            cluster_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO parser_gap_clusters
                   (id,status,component,gap_key,summary,parser_version,severity,accepted_count,
                    source_document_count,finding_count,eligibility_json,first_seen_at,last_seen_at)
                   VALUES (%s,'collecting','route_parser',%s,%s,%s,'high',%s,1,%s,%s,now(),now())""",
                (cluster_id, GAP_KEY,
                 "Repair source-verified sport kinds, blank route rows, and prose false positives",
                 PARSER_VERSION, len(selected), len(selected),
                 Jsonb({"eligible": True, "basis": "isolated_qa_verified_against_site_inventory_and_captured_dom",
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
