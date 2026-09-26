"""Read-only full-PDF check of a candidate parser against archived page artifacts."""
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
    parser.add_argument("--pdf-inventory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ingestion-run-id", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.parser_source.resolve()))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from climbing_ingest_worker.candidates import extract_candidates
    from climbing_ingest_worker.db import IngestionJob
    from climbing_ingest_worker.parsers import PageArtifact
    from compare_sources import compare_pdf

    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("SET default_transaction_read_only=on")
        document = conn.execute("""SELECT d.id::text,d.storage_path,d.media_type,
            d.original_filename,d.sha256 FROM ingestion_runs r
            JOIN source_documents d ON d.id=r.source_document_id WHERE r.id=%s""",
            (args.ingestion_run_id,)).fetchone()
        assert document
        rows = conn.execute("""SELECT page_number,width,height,image_storage_path,
            text_content,artifact FROM source_pages WHERE ingestion_run_id=%s
            ORDER BY page_number""", (args.ingestion_run_id,)).fetchall()
    job = IngestionJob(args.ingestion_run_id, *document[:4])
    pages = []
    kinds = Counter()
    for number, width, height, image, text, artifact in rows:
        page = PageArtifact(number, width, height, image, text or "", artifact)
        extracted = extract_candidates(job, page)
        kinds.update(candidate["entity_type"] for candidate in extracted)
        pages.append({"pageNumber": number, "artifact": artifact,
                      "candidates": [{"id": str(index), "entityType": candidate["entity_type"],
                                      "displayName": candidate["display_name"],
                                      "rawPayload": candidate.get("raw_payload") or {},
                                      "normalizedPayload": candidate.get("normalized_payload") or {},
                                      "sourceCitations": candidate.get("source_citations") or []}
                                     for index, candidate in enumerate(extracted)]})
    inventory = json.loads(args.pdf_inventory.read_text())
    assert inventory["pdfSha256"] == document[4]
    issues = []
    summary = compare_pdf(inventory, {"pdf": {"sourceSha256": document[4], "pages": pages}}, issues)
    report = {"summary": summary, "candidateKinds": dict(kinds),
              "issueCounts": dict(Counter(issue["code"] for issue in issues)), "issues": issues}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"summary": summary, "candidateKinds": dict(kinds),
                      "issueCounts": report["issueCounts"], "firstIssues": issues[:10]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
