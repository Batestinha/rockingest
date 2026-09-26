"""Read-only comparison of a parser worktree against the archived full site."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

import psycopg


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--parser-source", type=Path, required=True)
    parser.add_argument("--site-inventory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ingestion-run-id", default="4666e80e-a622-4bfc-88e9-091f1d0ee561")
    args = parser.parse_args()
    sys.path.insert(0, str(args.parser_source.resolve()))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from climbing_ingest_worker.candidates import extract_candidates
    from climbing_ingest_worker.db import IngestionJob
    from climbing_ingest_worker.parsers import PageArtifact
    from compare_sources import compare_site

    run_id = args.ingestion_run_id
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("SET default_transaction_read_only=on")
        document = conn.execute(
            """SELECT d.id::text,d.storage_path,d.media_type,d.original_filename
               FROM ingestion_runs r JOIN source_documents d ON d.id=r.source_document_id
               WHERE r.id=%s""",
            (run_id,),
        ).fetchone()
        assert document
        rows = conn.execute(
            """SELECT p.page_number,p.width,p.height,p.image_storage_path,p.text_content,
                      p.artifact,w.source_url
               FROM source_pages p JOIN web_snapshot_pages w ON w.id=p.web_snapshot_page_id
               WHERE p.ingestion_run_id=%s ORDER BY p.page_number""",
            (run_id,),
        ).fetchall()
    job = IngestionJob(run_id, document[0], document[1], document[2], document[3])
    pages = []
    route_types = Counter()
    for number, width, height, image, text, artifact, source_url in rows:
        page = PageArtifact(number, width, height, image, text or "", artifact)
        candidates = extract_candidates(job, page)
        route_types.update(candidate["entity_type"] for candidate in candidates
                           if candidate["entity_type"] in {"sport_route", "boulder_problem", "multipitch_route"})
        pages.append({"pageNumber": number, "sourceUrl": source_url, "artifact": artifact,
                      "candidates": [{"id": str(index), "entityType": candidate["entity_type"],
                                      "displayName": candidate["display_name"],
                                      "rawPayload": candidate.get("raw_payload") or {},
                                      "normalizedPayload": candidate.get("normalized_payload") or {},
                                      "sourceCitations": candidate.get("source_citations") or []}
                                     for index, candidate in enumerate(candidates)]})
    issues: list[dict] = []
    inventory = json.loads(args.site_inventory.read_text())
    summary = compare_site(inventory,
                           {"site": {"snapshotStatus": "completed", "pages": pages}}, issues)
    report = {"summary": summary, "routeTypes": dict(route_types),
              "issueCounts": dict(Counter(issue["code"] for issue in issues)),
              "issues": issues}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"summary": summary, "routeTypes": dict(route_types),
                      "issueCounts": report["issueCounts"],
                      "firstIssues": issues[:8]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
