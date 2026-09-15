"""One-page maintenance operation for exact retained OCR evidence.

Run only inside the installed ingestion image through the bounded controller.
Inputs select immutable database identities; paths and pixels come from storage.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from uuid import UUID

from .evidence import canonical_json, validate_artifact_size
from .source_asset_storage import promote_page_assets


def promote_retained_page(db: Any, *, ingestion_run_id: str, source_page_id: str,
                          storage_dir: Path) -> dict[str, Any]:
    from psycopg.types.json import Jsonb
    from .db import IngestionJob
    from .parsers import PageArtifact

    run_id, page_id = str(UUID(ingestion_run_id)), str(UUID(source_page_id))
    with db.connect() as conn:
        row = conn.execute("""SELECT p.*,d.storage_path AS document_storage_path,d.media_type,
            d.original_filename,d.sha256 AS document_sha256 FROM source_pages p
            JOIN ingestion_runs r ON r.id=p.ingestion_run_id AND r.source_document_id=p.source_document_id
            JOIN source_documents d ON d.id=p.source_document_id
            WHERE p.id=%s AND p.ingestion_run_id=%s""", [page_id, run_id]).fetchone()
        artifacts = conn.execute("""SELECT id,payload FROM extraction_artifacts
            WHERE ingestion_run_id=%s AND source_page_id=%s AND artifact_type='ocr_region_set_v2'
            ORDER BY created_at,id LIMIT 2""", [run_id, page_id]).fetchall()
    if row is None or not artifacts:
        raise ValueError("Retained promotion requires the exact original run, page and OCR artifact")
    region_set = row["artifact"].get("ocrRegionSet")
    if not isinstance(region_set, dict) or not isinstance(region_set.get("regions"), list) or not region_set["regions"]:
        raise ValueError("Retained page has no immutable OCR region evidence")
    if any(canonical_json(artifact["payload"].get("regions")) != canonical_json(region_set["regions"]) for artifact in artifacts):
        raise ValueError("Retained page and OCR artifact region bindings disagree")
    job = IngestionJob(run_id, str(row["source_document_id"]), row["document_storage_path"],
                       row["media_type"], row["original_filename"], row["document_sha256"])
    page = PageArtifact(row["page_number"], row["width"], row["height"], row["image_storage_path"],
                        row["text_content"], row["artifact"], page_id)
    assets = promote_page_assets(db, job=job, page=page, storage_dir=storage_dir)
    payload = {"schemaVersion": "source_asset_set_v1", "sourceDocumentId": job.source_document_id,
               "sourcePageId": page_id, "ocrRegionSetArtifactId": str(artifacts[0]["id"]),
               "promotionMode": "retained_exact_page", "assets": assets}
    validate_artifact_size(payload)
    with db.connect() as conn:
        with conn.transaction():
            # The runtime heavy-work lease serializes this entrypoint. Also
            # protect exact receipt retries by page when used by a DB test or
            # another trusted ingestion controller.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ["retained-ocr-assets:" + page_id])
            result = conn.execute("""SELECT id FROM extraction_artifacts WHERE ingestion_run_id=%s
                AND source_page_id=%s AND artifact_type='source_asset_set_v1' AND payload=%s
                ORDER BY created_at,id LIMIT 1""", [run_id, page_id, Jsonb(payload)]).fetchone()
            if result is None:
                result = conn.execute("""INSERT INTO extraction_artifacts
                    (ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
                    VALUES (%s,%s,'source_asset_set_v1','retained-exact-source-crop','1',%s) RETURNING id""",
                    [run_id, page_id, Jsonb(payload)]).fetchone()
    return {"artifactId": str(result["id"]), "sourceDocumentId": job.source_document_id,
            "ingestionRunId": run_id, "sourcePageId": page_id,
            "assetIds": [asset["assetId"] for asset in assets], "humanStampCreated": False}


def main(argv: list[str] | None = None) -> int:
    from .config import get_config
    from .db import Database
    from .heavy_job import heavy_job_lease
    from .host_pressure import automation_pause_reason

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ingestion-run-id", required=True, type=UUID)
    parser.add_argument("--source-page-id", required=True, type=UUID)
    args = parser.parse_args(argv)
    config = get_config()
    db = Database(config.database_url)
    settings = db.read_worker_runtime_settings()
    reason = automation_pause_reason(safe_mode_enabled=settings.automation_safe_mode_enabled,
        safe_mode_reason=settings.automation_safe_mode_reason,
        max_host_load_1m=settings.automation_max_host_load_1m,
        min_available_memory_mb=settings.automation_min_available_memory_mb)
    if reason:
        print(json.dumps({"state": "paused", "reason": reason}))
        return 75
    with heavy_job_lease(config.database_url, workload="ingestion", run_id=str(args.ingestion_run_id)) as acquired:
        if not acquired:
            print(json.dumps({"state": "paused", "reason": "heavy_job_admission"}))
            return 75
        result = promote_retained_page(db, ingestion_run_id=str(args.ingestion_run_id),
            source_page_id=str(args.source_page_id), storage_dir=config.storage_dir)
    print(json.dumps({"state": "completed", **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
