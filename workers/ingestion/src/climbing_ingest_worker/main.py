from __future__ import annotations

import logging
import time
from pathlib import Path

from .candidates import extract_candidates
from .config import get_config
from .db import Database, IngestionJob
from .parsers import parse_document

logger = logging.getLogger("climbing_ingest_worker")


def process_job(db: Database, job: IngestionJob) -> None:
    source_path = Path(job.storage_path)
    if not source_path.exists():
        raise FileNotFoundError(f"Source file does not exist: {source_path}")

    config = get_config()
    page_artifacts = parse_document(job.media_type, source_path, config.storage_dir, job.source_document_id)
    db.clear_pending_candidates(job)
    for artifact in page_artifacts:
        page_id = db.write_page_artifact(
            job=job,
            page_number=artifact.page_number,
            width=artifact.width,
            height=artifact.height,
            image_storage_path=artifact.image_storage_path,
            text_content=artifact.text_content,
            artifact=artifact.artifact,
        )
        for candidate in extract_candidates(job, artifact):
            db.write_candidate(
                job=job,
                source_page_id=page_id,
                entity_type=candidate["entity_type"],
                display_name=candidate["display_name"],
                raw_payload=candidate["raw_payload"],
                normalized_payload=candidate["normalized_payload"],
                source_citations=candidate["source_citations"],
                confidence=candidate["confidence"],
            )

    db.complete_job(job)
    logger.info("Completed ingestion run %s for %s", job.run_id, job.original_filename)


def wait_for_schema(db: Database, poll_interval_seconds: float, run_once: bool) -> None:
    while True:
        try:
            with db.connect() as conn:
                row = conn.execute("SELECT to_regclass('public.ingestion_runs') AS table_name").fetchone()
                if row and row["table_name"]:
                    return
        except Exception as error:
            logger.info("Database is not ready yet: %s", error)

        if run_once:
            raise RuntimeError("Database schema is not ready")

        logger.info("Waiting for database schema")
        time.sleep(poll_interval_seconds)


def run_loop() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = get_config()
    db = Database(config.database_url)
    wait_for_schema(db, config.poll_interval_seconds, config.run_once)

    while True:
        try:
            job = db.claim_next_job()
        except Exception:
            logger.exception("Database is not ready; retrying")
            if config.run_once:
                raise
            time.sleep(config.poll_interval_seconds)
            continue

        if job is None:
            if config.run_once:
                logger.info("No queued ingestion jobs.")
                return
            time.sleep(config.poll_interval_seconds)
            continue

        try:
            logger.info("Claimed ingestion run %s for %s", job.run_id, job.original_filename)
            process_job(db, job)
        except Exception as error:
            logger.exception("Failed ingestion run %s", job.run_id)
            db.fail_job(job, str(error))

        if config.run_once:
            return


def main() -> None:
    run_loop()


if __name__ == "__main__":
    main()
