from __future__ import annotations

import logging
import time
from pathlib import Path

from .candidates import extract_candidates
from .config import get_config
from .db import Database, IngestionJob
from .llm import (
    StructuredExtractionClient,
    build_structured_extraction_request,
    llm_candidate_to_row,
    triage_page_for_llm,
    with_deterministic_provenance,
)
from .parsers import parse_document

logger = logging.getLogger("climbing_ingest_worker")


def process_job(db: Database, job: IngestionJob) -> None:
    source_path = Path(job.storage_path)
    if not source_path.exists():
        raise FileNotFoundError(f"Source file does not exist: {source_path}")

    config = get_config()
    runtime_settings = db.read_worker_runtime_settings()
    page_artifacts = parse_document(job.media_type, source_path, config.storage_dir, job.source_document_id)
    llm_client = (
        StructuredExtractionClient(config.api_base_url, runtime_settings.llm_request_timeout_seconds)
        if runtime_settings.llm_assist_mode != "disabled"
        else None
    )
    llm_pages_used = 0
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

        deterministic_candidates = extract_candidates(job, artifact)
        candidate_fingerprints: set[str] = set()
        for candidate in deterministic_candidates:
            enriched_candidate = with_deterministic_provenance(candidate, artifact)
            fingerprint = enriched_candidate["normalized_payload"].get("candidateFingerprint")
            if isinstance(fingerprint, str):
                candidate_fingerprints.add(fingerprint)
            db.write_candidate(
                job=job,
                source_page_id=page_id,
                entity_type=enriched_candidate["entity_type"],
                display_name=enriched_candidate["display_name"],
                raw_payload=enriched_candidate["raw_payload"],
                normalized_payload=enriched_candidate["normalized_payload"],
                source_citations=enriched_candidate["source_citations"],
                confidence=enriched_candidate["confidence"],
            )

        triage_decisions = triage_page_for_llm(
            artifact,
            deterministic_candidates,
            mode=runtime_settings.llm_assist_mode,
            min_deterministic_confidence=runtime_settings.llm_min_deterministic_confidence,
            include_images=runtime_settings.llm_include_images,
        )
        if runtime_settings.llm_assist_mode != "disabled":
            db.write_extraction_artifact(
                job=job,
                source_page_id=page_id,
                artifact_type="llm_triage",
                extractor_name="worker-llm-triage",
                extractor_version="0.1.0",
                payload={
                    "mode": runtime_settings.llm_assist_mode,
                    "selected": [
                        {
                            "task": decision.task,
                            "reasons": list(decision.reasons),
                            "includeImage": decision.include_image,
                        }
                        for decision in triage_decisions
                    ],
                    "deterministicCandidateCount": len(deterministic_candidates),
                    "pageConfidence": artifact.artifact.get("confidence") if isinstance(artifact.artifact, dict) else None,
                    "skipped": bool(triage_decisions) and llm_pages_used >= runtime_settings.llm_max_pages_per_run,
                    "skipReason": "LLM_MAX_PAGES_PER_RUN reached"
                    if triage_decisions and llm_pages_used >= runtime_settings.llm_max_pages_per_run
                    else None,
                },
            )

        if not triage_decisions or llm_client is None:
            continue

        if llm_pages_used >= runtime_settings.llm_max_pages_per_run:
            continue

        llm_pages_used += 1
        for decision in triage_decisions:
            request = build_structured_extraction_request(
                job=job,
                page_id=page_id,
                page=artifact,
                task=decision.task,
                deterministic_candidates=deterministic_candidates,
                reasons=decision.reasons,
                include_image=decision.include_image,
            )
            try:
                result = llm_client.extract(request)
            except Exception as error:
                logger.warning("LLM extraction failed for page %s task %s: %s", artifact.page_number, decision.task, error)
                db.write_extraction_artifact(
                    job=job,
                    source_page_id=page_id,
                    artifact_type="llm_page_extraction_error",
                    extractor_name="llm:unavailable",
                    extractor_version="0.1.0",
                    payload={
                        "task": decision.task,
                        "reasons": list(decision.reasons),
                        "error": str(error),
                    },
                )
                continue

            inserted_candidate_ids: list[str] = []
            skipped_candidates: list[dict[str, str | None]] = []
            for candidate_payload in result.get("candidates", []):
                if not isinstance(candidate_payload, dict):
                    skipped_candidates.append({"reason": "candidate payload was not an object", "fingerprint": None})
                    continue
                try:
                    candidate = llm_candidate_to_row(
                        job=job,
                        page_id=page_id,
                        page=artifact,
                        result=result,
                        candidate_payload=candidate_payload,
                        task=decision.task,
                        reasons=decision.reasons,
                    )
                except ValueError as error:
                    skipped_candidates.append({"reason": str(error), "fingerprint": None})
                    continue

                fingerprint = candidate["candidate_fingerprint"]
                if fingerprint in candidate_fingerprints:
                    skipped_candidates.append({"reason": "duplicate candidate fingerprint", "fingerprint": fingerprint})
                    continue

                inserted_candidate_ids.append(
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
                )
                candidate_fingerprints.add(fingerprint)

            db.write_extraction_artifact(
                job=job,
                source_page_id=page_id,
                artifact_type="llm_page_extraction",
                extractor_name=f"llm:{result.get('provider', 'unknown')}",
                extractor_version=str(result.get("promptVersion", "unknown")),
                payload={
                    "task": decision.task,
                    "reasons": list(decision.reasons),
                    "result": result,
                    "insertedCandidateIds": inserted_candidate_ids,
                    "skippedCandidates": skipped_candidates,
                },
                confidence=result.get("confidence")
                if isinstance(result.get("confidence"), int | float) and not isinstance(result.get("confidence"), bool)
                else None,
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
