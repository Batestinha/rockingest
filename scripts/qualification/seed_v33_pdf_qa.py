"""Source-check the built-in agent's final v33 PDF findings before QA patching.

The script only admits existing reviewer findings. It never authors findings or
changes parser output. Every admitted fact is checked against the PDF inventory,
native text, a source candidate when applicable, and an image-review receipt.
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from collections import Counter
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from compare_sources import norm

RUN_ID = "5c237b75-4698-43a1-9633-aeb0f2a0c64a"
VERSION = "worker-heuristic-v33"
GAP_KEY = "qa:pdf-v33:verified-map-rejection-and-place-ancestry"
SECTORS = {2: "Bikini", 3: "Endomorfismo", 4: "Porco Voador", 5: "Preto e Branco"}
EXPECTED_MAP_REJECTIONS = {1: 1, 2: 3, 3: 1, 4: 0, 5: 2}


def fact_for(row: dict) -> dict:
    key = "current_value_json" if row["finding_type"] in {"wrong_candidate", "duplicate_candidate"} else "suggested_value_json"
    return (row[key] or {}).get("expectedFact") or {}


def source_candidate(conn: psycopg.Connection, row: dict, fact: dict) -> dict:
    candidates = conn.execute("""SELECT entity_type::text,display_name,raw_payload,
        normalized_payload,source_citations FROM candidate_entities
        WHERE ingestion_run_id=%s AND source_page_id=%s""",
        (RUN_ID, row["source_page_id"])).fetchall()
    matching = [candidate for candidate in candidates
                if candidate["entity_type"] == fact["entityType"]
                and norm(candidate["display_name"]) == norm(fact["displayName"])
                and any(cite.get("sourceText") == fact["sourceText"]
                        for cite in candidate["source_citations"] or [])]
    assert len(matching) == 1, (row["page_number"], fact["displayName"], len(matching))
    return matching[0]


def route_for(fact: dict, page: int, inventory: dict) -> dict:
    matches = [route for route in inventory["routes"]
               if route["pageNumber"] == page
               and norm(route["name"]) == norm(fact["displayName"])
               and norm(route["sourceLine"]) in norm(fact["sourceText"])]
    assert len(matches) == 1, (page, fact["displayName"], len(matches))
    return matches[0]


def verify(conn: psycopg.Connection, row: dict, inventory: dict) -> str:
    fact = fact_for(row)
    page = row["page_number"]
    assert row["deterministic_parser_version"] == VERSION
    assert fact["extractionVersion"] == VERSION
    assert fact["sourcePageId"] == row["source_page_id"]
    assert row["summary_json"]["checklist"].get("checkedPageImage") is True
    assert fact["sourceText"] in row["artifact"].get("nativeLayoutText", ""), (page, fact["sourceText"][:100])
    if not (row["finding_type"] == "wrong_candidate"
            and fact.get("sourceNonRouteAnnotationVerified") is True):
        assert norm(row["evidence_text"]) in {
            norm(fact["sourceText"]), norm(fact.get("sourceContextText"))
        }
    else:
        assert str(row["evidence_text"] or "").strip()

    if page == 1 and row["finding_type"] == "missing_candidate" and fact["entityType"] == "area":
        assert fact["displayName"] == "Baía do Mexilhoeiro"
        assert fact["sourceText"] == "BLOCOS DA BAÍA DO MEXILHOEIRO"
        assert not conn.execute("""SELECT 1 FROM candidate_entities WHERE ingestion_run_id=%s
            AND source_page_id=%s AND entity_type='area'""", (RUN_ID, row["source_page_id"])).fetchone()
        return "cover_area"

    if row["finding_type"] == "wrong_candidate" and fact["entityType"] == "boulder_problem":
        assert fact["displayName"] == "?"
        assert fact.get("sourceNonRouteAnnotationVerified") is True
        assert "?" not in fact["sourceText"]
        assert not any(norm(route["sourceLine"]) == norm(fact["sourceText"])
                       for route in inventory["routes"] if route["pageNumber"] == page)
        candidate = source_candidate(conn, row, fact)
        if fact.get("grade") is not None:
            assert fact["grade"] == (candidate["raw_payload"].get("grade") or {}).get("value")
        return "map_rejection"

    if (page == 3 and row["finding_type"] == "normalization_error"
            and fact["entityType"] == "boulder_problem"
            and fact["displayName"] == "Americanóide" and fact.get("sourceLabel") == "7"):
        route = route_for(fact, page, inventory)
        assert route["label"] == "7" and fact.get("sourceSharedLabelVerified") is True
        candidate = source_candidate(conn, row, fact)
        assert (candidate["raw_payload"].get("sourceLabel") or {}).get("value") != "7"
        return "shared_label"

    if (row["finding_type"] == "normalization_error"
            and fact["entityType"] == "boulder_problem" and fact.get("sectorName")):
        route = route_for(fact, page, inventory)
        if fact["displayName"] == "?" and "?" not in fact["sourceText"]:
            assert fact.get("sourceBlankNameVerified") is True
            assert fact.get("sourceNameState") == "source_placeholder"
            assert fact.get("sourceLabel") == route["label"]
        assert norm(fact["sectorName"]) == norm(route["sector"])
        assert fact.get("sourceContextText") == f"SECTOR {page - 1}: {route['sector'].upper()}"
        assert fact["sourceContextText"] in row["artifact"].get("nativeLayoutText", "")
        candidate = source_candidate(conn, row, fact)
        assert norm((candidate["raw_payload"].get("sectorName") or {}).get("value")) != norm(route["sector"])
        return "route_sector"

    raise AssertionError((page, row["finding_type"], fact.get("displayName")))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf-inventory", required=True, type=Path)
    parser.add_argument("--defer-shared-label", action="store_true",
                        help="Admit the other verified PDF defects in a focused first repair cycle")
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    gap_key = GAP_KEY + (":without-shared-label" if args.defer_shared_label else "")
    inventory = json.loads(args.pdf_inventory.read_text())
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        sha = conn.execute("""SELECT d.sha256 FROM ingestion_runs r JOIN source_documents d
            ON d.id=r.source_document_id WHERE r.id=%s""", (RUN_ID,)).fetchone()
        assert sha and sha["sha256"] == inventory["pdfSha256"]
        prior = conn.execute("SELECT id::text,status FROM parser_gap_clusters WHERE gap_key=%s",
                             (gap_key,)).fetchone()
        if prior:
            print(json.dumps({"existingCluster": prior}))
            return
        post_jobs = conn.execute("""SELECT p.page_number,j.state,j.started_at FROM codex_jobs j
            JOIN source_pages p ON p.id=j.resource_id WHERE p.ingestion_run_id=%s
            AND j.workload='runtime_review' AND j.input_json->>'postAdjudicationReview'='true'
            AND j.id=(SELECT latest.id FROM codex_jobs latest
                      WHERE latest.resource_id=p.id AND latest.workload='runtime_review'
                      AND latest.input_json->>'postAdjudicationReview'='true'
                      ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)""",
            (RUN_ID,)).fetchall()
        assert {row["page_number"] for row in post_jobs if row["state"] == "succeeded"} == set(SECTORS) | {1}, post_jobs
        latest_job_started = {row["page_number"]: row["started_at"] for row in post_jobs}
        rows = conn.execute("""SELECT f.id::text finding_id,r.id::text review_id,
            p.id::text source_page_id,p.source_document_id::text source_document_id,
            p.page_number,p.artifact,r.summary_json,r.created_at review_created_at,
            r.deterministic_parser_version,
            f.finding_type,f.entity_type,f.evidence_text,f.reason,
            f.current_value_json,f.suggested_value_json
            FROM llm_runtime_review_findings f JOIN llm_runtime_reviews r ON r.id=f.review_id
            JOIN source_pages p ON p.id=r.source_page_id
            WHERE r.ingestion_run_id=%s
            AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest
                      WHERE latest.source_page_id=p.id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
            ORDER BY p.page_number,f.id""", (RUN_ID,)).fetchall()
        chosen = []
        counts: Counter[str] = Counter()
        map_counts: Counter[int] = Counter()
        sector_pages = set()
        for row in rows:
            assert row["review_created_at"] >= latest_job_started[row["page_number"]], row["page_number"]
            fact = fact_for(row)
            category = None
            if row["page_number"] == 1 and row["finding_type"] == "missing_candidate" \
                    and fact.get("entityType") == "area" and fact.get("displayName") == "Baía do Mexilhoeiro":
                category = "cover_area"
            elif row["finding_type"] == "wrong_candidate" and fact.get("sourceNonRouteAnnotationVerified") is True:
                category = "map_rejection"
            elif row["page_number"] == 3 and row["finding_type"] == "normalization_error" \
                    and fact.get("displayName") == "Americanóide" and fact.get("sourceLabel") == "7":
                category = "shared_label"
            elif row["finding_type"] == "normalization_error" and fact.get("sectorName"):
                category = "route_sector"
            if category:
                assert verify(conn, row, inventory) == category
                if category == "shared_label" and args.defer_shared_label:
                    continue
                chosen.append(row)
                counts[category] += 1
                if category == "map_rejection":
                    map_counts[row["page_number"]] += 1
                if category == "route_sector":
                    sector_pages.add(row["page_number"])
        assert counts["cover_area"] == 1, counts
        assert dict(map_counts) == {page: count for page, count in EXPECTED_MAP_REJECTIONS.items() if count}, map_counts
        assert sector_pages == set(SECTORS), sector_pages
        assert counts["shared_label"] == (0 if args.defer_shared_label else 1), counts
        duplicates = conn.execute("""SELECT source_id::text FROM parser_gap_evidence
            WHERE source_kind='runtime_review_finding' AND parser_version=%s
            AND source_id=ANY(%s::uuid[])""",
            (VERSION, [row["finding_id"] for row in chosen])).fetchall()
        assert not duplicates, f"Reviewer findings already admitted to an earlier repair cluster: {len(duplicates)}"
        print(json.dumps({"sourceVerifiedAgentFindings": len(chosen), "categories": counts,
                          "mapRejectionsByPage": map_counts, "gapKey": gap_key,
                          "wouldCommit": args.commit}))
        if not args.commit:
            return
        with conn.transaction():
            cluster_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO parser_gap_clusters
                (id,status,component,gap_key,summary,parser_version,severity,accepted_count,
                 source_document_count,finding_count,eligibility_json,first_seen_at,last_seen_at)
                VALUES (%s,'collecting','route_parser',%s,%s,%s,'high',%s,1,%s,%s,now(),now())""",
                (cluster_id,gap_key,
                 "Reject false routes from diagram labels and preserve PDF area and sectors"
                 if args.defer_shared_label else
                 "Reject false routes from diagram labels and preserve PDF area, sector, and shared route number",
                 VERSION,len(chosen),len(chosen),
                 Jsonb({"eligible": True,"basis": "isolated_qa_verified_against_inspected_pdf_images_and_inventory",
                        "sourceCount": len(chosen)})))
            for row in chosen:
                conn.execute("""INSERT INTO parser_gap_evidence
                    (cluster_id,source_kind,source_id,source_document_id,source_page_id,review_id,
                     parser_version,component,gap_key,human_status,severity,finding_type,entity_type,
                     evidence_text,problem,current_value_json,suggested_value_json)
                    VALUES (%s,'runtime_review_finding',%s,%s,%s,%s,%s,'route_parser',%s,
                            'accepted','high',%s,%s,%s,%s,%s,%s)""",
                    (cluster_id,row["finding_id"],row["source_document_id"],row["source_page_id"],
                     row["review_id"],VERSION,gap_key,row["finding_type"],row["entity_type"],
                     row["evidence_text"],row["reason"],
                     Jsonb(row["current_value_json"]) if row["current_value_json"] is not None else None,
                     Jsonb(row["suggested_value_json"]) if row["suggested_value_json"] is not None else None))
            conn.execute("UPDATE parser_gap_clusters SET status='eligible',updated_at=now() WHERE id=%s",
                         (cluster_id,))
        print(json.dumps({"clusterId": cluster_id,"status": "eligible","acceptedCount": len(chosen)}))


if __name__ == "__main__":
    main()
