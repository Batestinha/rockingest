"""Read-only Rockingest evidence export for an isolated qualification stack.

Use a database read-only connection. Do not expose DATABASE_URL in logs.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


def candidates(conn: psycopg.Connection, run_id: str | None) -> dict[str, list[dict]]:
    by_page: dict[str, list[dict]] = defaultdict(list)
    if not run_id:
        return by_page
    rows = conn.execute("""SELECT c.id::text AS id,c.source_page_id::text AS page_id,c.entity_type AS entity_type,
        c.display_name AS display_name,c.raw_payload AS raw_payload,c.normalized_payload AS normalized_payload,
        c.source_citations AS source_citations,p.id::text AS proposal_id,p.status AS proposal_status,
        p.requested_decision,p.applied_decision,p.proposed_decision_json,p.edited_payload,p.rationale,
        p.checked_citations,p.risk_class,p.requires_human,p.confidence,p.safety_report_json
        FROM candidate_entities c LEFT JOIN LATERAL (
          SELECT * FROM codex_candidate_decision_proposals p
          WHERE p.candidate_entity_id=c.id ORDER BY p.created_at DESC,p.id DESC LIMIT 1
        ) p ON true WHERE c.ingestion_run_id=%s""", (run_id,))
    for row in rows:
        by_page[row["page_id"]].append({"id": row["id"], "entityType": row["entity_type"],
            "displayName": row["display_name"], "rawPayload": row["raw_payload"],
            "normalizedPayload": row["normalized_payload"], "sourceCitations": row["source_citations"],
            "proposal": {"id": row["proposal_id"], "status": row["proposal_status"],
                "requestedDecision": row["requested_decision"], "appliedDecision": row["applied_decision"],
                "decision": row["proposed_decision_json"], "editedPayload": row["edited_payload"],
                "rationale": row["rationale"], "checkedCitations": row["checked_citations"],
                "riskClass": row["risk_class"], "requiresHuman": row["requires_human"],
                "confidence": row["confidence"], "safetyReport": row["safety_report_json"]}
                if row["proposal_id"] else None})
    return by_page


def latest_run(conn: psycopg.Connection, document_id: str | None) -> dict | None:
    if not document_id:
        return None
    return conn.execute("""SELECT id::text AS id,status,created_at,completed_at FROM ingestion_runs
        WHERE source_document_id=%s ORDER BY created_at DESC,id DESC LIMIT 1""", (document_id,)).fetchone()


def agent_receipts(conn: psycopg.Connection, run_id: str | None) -> dict:
    if not run_id:
        return {}
    reviews = conn.execute("""SELECT provider,status,count(*)::int AS count FROM llm_runtime_reviews
        WHERE ingestion_run_id=%s GROUP BY provider,status ORDER BY provider,status""", (run_id,)).fetchall()
    proposals = conn.execute("""SELECT status,applied_decision,count(*)::int AS count FROM codex_candidate_decision_proposals
        WHERE candidate_entity_id IN(SELECT id FROM candidate_entities WHERE ingestion_run_id=%s)
        GROUP BY status,applied_decision ORDER BY status,applied_decision""", (run_id,)).fetchall()
    findings = conn.execute("""SELECT finding_type,status,count(*)::int AS count FROM llm_runtime_review_findings
        WHERE review_id IN(SELECT id FROM llm_runtime_reviews WHERE ingestion_run_id=%s)
        GROUP BY finding_type,status ORDER BY finding_type,status""", (run_id,)).fetchall()
    return {"runtimeReviews": reviews, "candidateDecisions": proposals, "runtimeFindings": findings}


def export_site(conn: psycopg.Connection, source_id: str | None) -> dict:
    if source_id:
        web = conn.execute("SELECT id::text AS id,start_url FROM web_sources WHERE id=%s", (source_id,)).fetchone()
    else:
        matches = conn.execute("""SELECT id::text AS id,start_url FROM web_sources
            WHERE normalized_url IN('https://www.cabodaroca.pt/','https://www.cabodaroca.pt')
            ORDER BY created_at DESC""").fetchall()
        if len(matches) != 1:
            raise ValueError(f"expected exactly one Cabo da Roca source, found {len(matches)}; supply --web-source-id")
        web = matches[0]
    if not web:
        raise ValueError("web source does not exist")
    snapshot = conn.execute("""SELECT id::text AS id,source_document_id::text AS document_id,status,page_count,
        manifest_sha256,captured_at FROM web_snapshots WHERE web_source_id=%s AND source_document_id IS NOT NULL
        ORDER BY captured_at DESC,id DESC LIMIT 1""", (web["id"],)).fetchone()
    run = latest_run(conn, snapshot["document_id"] if snapshot else None)
    by_page = candidates(conn, run["id"] if run else None)
    pages = []
    if run:
        for row in conn.execute("""SELECT p.id::text AS id,p.page_number AS page_number,w.source_url AS source_url,
            p.artifact AS artifact,p.text_content AS text_content FROM source_pages p
            JOIN web_snapshot_pages w ON w.id=p.web_snapshot_page_id
            WHERE p.ingestion_run_id=%s ORDER BY p.page_number,p.id""", (run["id"],)):
            pages.append({"id": row["id"], "pageNumber": row["page_number"], "sourceUrl": row["source_url"],
                          "artifact": row["artifact"], "text": row["text_content"],
                          "candidates": by_page.get(row["id"], [])})
    return {"webSourceId": web["id"], "startUrl": web["start_url"],
            "snapshotStatus": snapshot["status"] if snapshot else None, "snapshot": snapshot,
            "run": run, "pages": pages, "agent": agent_receipts(conn, run["id"] if run else None)}


def export_pdf(conn: psycopg.Connection, pdf_sha256: str) -> dict:
    document = conn.execute("""SELECT id::text AS id,sha256,original_filename FROM source_documents
        WHERE sha256=%s ORDER BY created_at DESC LIMIT 1""", (pdf_sha256,)).fetchone()
    if not document:
        return {"sourceSha256": None, "pages": []}
    run = latest_run(conn, document["id"])
    by_page = candidates(conn, run["id"] if run else None)
    pages = []
    if run:
        for row in conn.execute("""SELECT id::text AS id,page_number AS page_number,artifact,text_content
            FROM source_pages WHERE ingestion_run_id=%s ORDER BY page_number,id""", (run["id"],)):
            pages.append({"id": row["id"], "pageNumber": row["page_number"], "artifact": row["artifact"],
                          "text": row["text_content"], "candidates": by_page.get(row["id"], [])})
    return {"documentId": document["id"], "sourceSha256": document["sha256"],
            "filename": document["original_filename"], "run": run, "pages": pages,
            "agent": agent_receipts(conn, run["id"] if run else None)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf-inventory", required=True)
    parser.add_argument("--web-source-id")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise ValueError("DATABASE_URL is required")
    pdf_sha256 = json.loads(Path(args.pdf_inventory).read_text(encoding="utf-8"))["pdfSha256"]
    with psycopg.connect(database_url, row_factory=dict_row, options="-c default_transaction_read_only=on") as conn:
        output = {"schemaVersion": 1, "site": export_site(conn, args.web_source_id),
                  "pdf": export_pdf(conn, pdf_sha256)}
    Path(args.output).write_text(json.dumps(output, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"sitePages": len(output["site"]["pages"]), "siteSnapshotStatus": output["site"]["snapshotStatus"],
                      "pdfPages": len(output["pdf"]["pages"]), "siteAgent": output["site"]["agent"],
                      "pdfAgent": output["pdf"]["agent"]}))


if __name__ == "__main__":
    main()
