from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import replace
from pathlib import Path

from .candidates import extract_candidates
from .config import get_config
from .db import Database, IngestionJob
from .heavy_job import heavy_job_lease
from .host_pressure import automation_pause_reason
from .llm import triage_page_for_runtime_review, with_deterministic_provenance
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .parsers import WEB_SNAPSHOT_MEDIA_TYPE, iter_document_pages, native_pdf_page_count, web_snapshot_page_count
from .io_budget import EvidenceIoBudget
from .source_verification import assert_source_file_identity, verify_ingestion_source
from .source_asset_storage import AssetPromotionYield, promote_page_assets
from .work_receipts import WorkReceipts, WorkQuantumYield
from .evidence_computation import next_computation, process_computation, requeue_interrupted_computations
from .rendered_tables import extract_rendered_tables, should_extract_rendered_tables, with_rendered_tables
from .worker_result import emit_result

logger = logging.getLogger("climbing_ingest_worker")
RENDERED_TABLE_PRESSURE_WAIT_SECONDS = 90.0


def source_file_sha256(path: Path, io_budget: EvidenceIoBudget | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            if io_budget:
                io_budget.account(len(chunk))
    return digest.hexdigest()


def wait_for_rendered_table_capacity(runtime_settings: object, poll_interval_seconds: float) -> str | None:
    if getattr(runtime_settings, "automation_safe_mode_enabled"):
        return automation_pause_reason(
            safe_mode_enabled=runtime_settings.automation_safe_mode_enabled,
            safe_mode_reason=runtime_settings.automation_safe_mode_reason,
            max_host_load_1m=runtime_settings.automation_max_host_load_1m,
            min_available_memory_mb=runtime_settings.automation_min_available_memory_mb,
        )

    deadline = time.monotonic() + RENDERED_TABLE_PRESSURE_WAIT_SECONDS
    reason = automation_pause_reason(
        safe_mode_enabled=runtime_settings.automation_safe_mode_enabled,
        safe_mode_reason=runtime_settings.automation_safe_mode_reason,
        max_host_load_1m=runtime_settings.automation_max_host_load_1m,
        min_available_memory_mb=runtime_settings.automation_min_available_memory_mb,
    )
    logged = False
    while reason and time.monotonic() < deadline:
        if not logged:
            logger.info("Rendered table extraction waiting for host capacity: %s", reason)
            logged = True
        time.sleep(max(1.0, min(poll_interval_seconds, deadline - time.monotonic())))
        reason = automation_pause_reason(
            safe_mode_enabled=runtime_settings.automation_safe_mode_enabled,
            safe_mode_reason=runtime_settings.automation_safe_mode_reason,
            max_host_load_1m=runtime_settings.automation_max_host_load_1m,
            min_available_memory_mb=runtime_settings.automation_min_available_memory_mb,
        )
    return reason


def extraction_deadlines(started_at: float, quantum_seconds: int) -> tuple[float, float]:
    execution_timeout = int(os.environ.get('TOPOMARE_WORK_TIMEOUT_SECONDS', str(quantum_seconds)))
    if not quantum_seconds <= execution_timeout <= 3600:
        raise ValueError('Invalid native ingestion execution timeout')
    hard_deadline = started_at + execution_timeout - 30
    # Shutdown belongs to the native execution limit. A shorter scheduling
    # quantum already leaves that reserve; subtracting it again loses useful
    # processing time and forces more cold model starts.
    return min(started_at + quantum_seconds, hard_deadline), hard_deadline


def process_job(db: Database, job: IngestionJob, *, quantum_started_at: float | None = None,
                rotate_sources: bool = False) -> bool:
    try:
        return _process_job(db, job, quantum_started_at=quantum_started_at, rotate_sources=rotate_sources)
    except WorkQuantumYield as progress:
        db.yield_job(job)
        db.write_campaign_event(job=job, event_type='ingestion_checkpoint', phase=progress.stage,
            status='queued', message='Saved processing progress; the next allocation resumes unfinished work.',
            payload={'reason': 'work_quantum_complete', 'stage': progress.stage})
        return False


def _process_job(db: Database, job: IngestionJob, *, quantum_started_at: float | None = None,
                 rotate_sources: bool = False) -> bool:
    started_at = time.monotonic() if quantum_started_at is None else quantum_started_at
    source_path = Path(job.storage_path)
    if not source_path.exists():
        raise FileNotFoundError(f"Source file does not exist: {source_path}")
    config = get_config()
    quantum_deadline, hard_deadline = extraction_deadlines(started_at, config.work_quantum_seconds)
    receipts = WorkReceipts(db, job, deadline=quantum_deadline, hard_deadline=hard_deadline)
    io_budget = EvidenceIoBudget.for_source(source_path)
    source_identity = verify_ingestion_source(db, job, source_path, source_file_sha256, io_budget, receipts=receipts)
    runtime_settings = db.read_worker_runtime_settings()
    db.write_campaign_event(
        job=job,
        event_type="ingestion_run_started",
        phase="parser",
        status="processing",
        message=f"Started parsing {job.original_filename}.",
        payload={"parserVersion": DETERMINISTIC_PARSER_VERSION, "mediaType": job.media_type},
    )
    db.write_campaign_event(
        job=job,
        event_type="document_parse_started",
        phase="parser",
        status="processing",
        message="Document parsing started.",
        payload={"storagePath": job.storage_path},
    )
    rendered_table_pages = 0
    queued_runtime_reviews = 0
    candidate_count = 0
    if job.next_page_number == 1:
        db.clear_pending_candidates(job)
    page_count = job.next_page_number - 1
    is_pdf = job.media_type == "application/pdf" or source_path.suffix.casefold() == ".pdf"
    is_web = job.media_type == WEB_SNAPSHOT_MEDIA_TYPE or source_path.name.casefold().endswith(".web-snapshot.zip")
    if is_pdf:
        total_page_count = native_pdf_page_count(source_path)
        if job.next_page_number > total_page_count + 1:
            raise ValueError("Ingestion checkpoint exceeds immutable PDF page count")

        def remaining_pdf_pages():
            # Docling accepts bounded ranges. Resume at the first unwritten
            # page and keep only one page artifact live at a time.
            for first in range(job.next_page_number, total_page_count + 1, 256):
                last = min(first + 255, total_page_count)
                yield from iter_document_pages(
                    job.media_type, source_path, config.storage_dir,
                    job.source_document_id, job.run_id, page_range=(first, last),
                    receipts=receipts,
                )

        remaining_artifacts = remaining_pdf_pages()
    elif is_web:
        total_page_count = web_snapshot_page_count(source_path)
        if job.next_page_number > total_page_count + 1:
            raise ValueError("Ingestion checkpoint exceeds immutable web snapshot page count")
        remaining_artifacts = iter_document_pages(
            job.media_type, source_path, config.storage_dir, job.source_document_id, job.run_id,
            page_range=(job.next_page_number, total_page_count), io_budget=io_budget,
            receipts=receipts,
        )
    else:
        remaining_artifacts = [
            artifact for artifact in iter_document_pages(
                job.media_type, source_path, config.storage_dir,
                job.source_document_id, job.run_id,
            ) if artifact.page_number >= job.next_page_number
        ]
        total_page_count = page_count + len(remaining_artifacts)
    for artifact_index, artifact in enumerate(remaining_artifacts):
        if not db.cycle_allowed(job.run_id):
            db.yield_job(job)
            return False
        if (is_pdf or is_web) and artifact.page_number != page_count + 1:
            raise RuntimeError("Bounded source parser returned an unexpected page identity")
        page_count += 1
        db.write_campaign_event(
            job=job,
            event_type="page_parse_started",
            phase="parser",
            status="processing",
            message=f"Parsing page {artifact.page_number}.",
            payload={"pageNumber": artifact.page_number},
        )
        preliminary_candidates = extract_candidates(job, artifact)
        rendered_status = "not_selected"
        rendered_payload: dict[str, object] = {
            "pageNumber": artifact.page_number,
            "preliminaryCandidateCount": len(preliminary_candidates),
        }
        if artifact.artifact.get("mode") != "region_grounded_v2" and runtime_settings.rendered_table_extraction_enabled and should_extract_rendered_tables(
            artifact,
            preliminary_candidates,
            sparse_text_line_threshold=runtime_settings.rendered_table_sparse_text_line_threshold,
        ):
            rendered_status = "selected"
            pause_reason = wait_for_rendered_table_capacity(runtime_settings, config.poll_interval_seconds)
            if pause_reason:
                rendered_status = "pressure_paused"
                rendered_payload["reasonCode"] = "host_pressure"
                artifact = with_rendered_tables(
                    artifact,
                    {"attempted": False, "tables": [], "warnings": ["Rendered table extraction paused by host pressure."]},
                )
            else:
                artifact = with_rendered_tables(
                    artifact,
                    extract_rendered_tables(
                        artifact,
                        max_rotations_per_page=runtime_settings.rendered_table_max_rotations_per_page,
                    ),
                )
                rendered_status = "completed"
                rendered_payload["tableCount"] = len(artifact.artifact.get("tables", [])) if isinstance(artifact.artifact, dict) and isinstance(artifact.artifact.get("tables"), list) else 0
                rendered_table_pages += 1

        assert_source_file_identity(source_path, source_identity)
        page_id = db.write_page_artifact(
            job=job,
            page_number=artifact.page_number,
            width=artifact.width,
            height=artifact.height,
            image_storage_path=artifact.image_storage_path,
            text_content=artifact.text_content,
            artifact=artifact.artifact,
        )
        artifact = replace(artifact, source_page_id=page_id)
        if artifact.artifact.get("ocrRegionSet"):
            db.write_extraction_artifact(job=job, source_page_id=page_id,
                artifact_type="ocr_region_set_v2", extractor_name="region-grounded-ocr",
                extractor_version=DETERMINISTIC_PARSER_VERSION,
                payload={**artifact.artifact["ocrRegionSet"], "sourcePageId": page_id})
        try:
            assets = promote_page_assets(db, job=job, page=artifact, storage_dir=config.storage_dir,
                                         io_budget=io_budget, deadline=quantum_deadline, receipts=receipts)
        except AssetPromotionYield as progress:
            assert_source_file_identity(source_path, source_identity)
            # The page is not complete until every source image, candidate and
            # review job is retained. Resume this same immutable page.
            db.checkpoint_job(job, next_page_number=artifact.page_number, page_count=total_page_count)
            db.yield_job(job)
            db.write_campaign_event(job=job, source_page_id=page_id,
                event_type="ingestion_run_checkpointed", phase="parser", status="queued",
                message=f"Retained source images while processing page {artifact.page_number}.",
                payload={"nextPageNumber": artifact.page_number, "pageCount": total_page_count,
                         "retainedAssetCount": progress.completed_assets,
                         "reason": "source_asset_quantum_complete"})
            logger.info("Checkpointed ingestion run %s within page %s after %s source images",
                        job.run_id, artifact.page_number, progress.completed_assets)
            return False
        if assets:
            db.write_extraction_artifact(job=job, source_page_id=page_id,
                artifact_type="source_asset_set_v1", extractor_name="lossless-source-crop",
                extractor_version=DETERMINISTIC_PARSER_VERSION,
                payload={"schemaVersion": "source_asset_set_v1", "sourceDocumentId": job.source_document_id,
                         "sourcePageId": page_id, "assets": assets})
        db.write_campaign_event(
            job=job,
            source_page_id=page_id,
            event_type="page_artifact_written",
            phase="parser",
            status="completed",
            message=f"Page {artifact.page_number} source artifact stored.",
            payload={
                "pageNumber": artifact.page_number,
                "parser": artifact.artifact.get("parser") if isinstance(artifact.artifact, dict) else None,
                "mode": artifact.artifact.get("mode") if isinstance(artifact.artifact, dict) else None,
                "confidence": artifact.artifact.get("confidence") if isinstance(artifact.artifact, dict) else None,
                "warnings": artifact.artifact.get("warnings") if isinstance(artifact.artifact, dict) else [],
            },
        )
        if rendered_status != "not_selected":
            db.write_campaign_event(
                job=job,
                source_page_id=page_id,
                event_type="rendered_table_extraction",
                phase="parser",
                status=rendered_status,
                message=f"Rendered table extraction {rendered_status} for page {artifact.page_number}.",
                payload=rendered_payload,
            )

        # Region-grounded pages produce candidates only after the final OCR
        # actions. The runtime review sees original hypotheses first.
        deterministic_candidates = [] if artifact.artifact.get("ocrRegionSet") else extract_candidates(job, artifact)
        stored_candidates: list[dict[str, object]] = []
        for candidate in deterministic_candidates:
            enriched = with_deterministic_provenance(candidate, artifact)
            candidate_id = db.write_candidate(
                job=job,
                source_page_id=page_id,
                entity_type=enriched["entity_type"],
                display_name=enriched["display_name"],
                raw_payload=enriched["raw_payload"],
                normalized_payload=enriched["normalized_payload"],
                source_citations=enriched["source_citations"],
                confidence=enriched["confidence"],
            )
            stored_candidates.append({"id": candidate_id, **enriched})
        candidate_count += len(stored_candidates)
        db.write_campaign_event(
            job=job,
            source_page_id=page_id,
            event_type="deterministic_candidates_written",
            phase="parser",
            status="completed",
            message=f"Parser emitted {len(stored_candidates)} candidate(s) for page {artifact.page_number}.",
            payload={
                "pageNumber": artifact.page_number,
                "candidateCount": len(stored_candidates),
                "entityTypes": sorted({str(item["entity_type"]) for item in stored_candidates}),
            },
        )

        review = triage_page_for_runtime_review(
            artifact,
            stored_candidates,
            mode="all_pages",
            min_candidate_confidence=runtime_settings.codex_review_min_candidate_confidence,
            include_images=runtime_settings.codex_review_include_images,
        )
        review_input = {
            'ingestionRunId':job.run_id,'sourceDocumentId':job.source_document_id,
            'reasons':list(review.reasons) if review else [],'includeImage':review.include_image if review else True,
        }
        queued_runtime_reviews += 1

        assert_source_file_identity(source_path, source_identity)
        db.checkpoint_job(
            job,
            next_page_number=artifact.page_number + 1,
            page_count=total_page_count,
            review_input=review_input,
        )
        has_more_pages = (artifact.page_number < total_page_count if is_pdf or is_web
                          else artifact_index + 1 < len(remaining_artifacts))
        peer_waiting = (has_more_pages and is_pdf and rotate_sources and
                        db.next_queued_job_id(job.service_class, 'file') is not None)
        if has_more_pages and (time.monotonic() >= quantum_deadline or peer_waiting):
            db.yield_job(job)
            db.write_campaign_event(
                job=job,
                event_type="ingestion_run_checkpointed",
                phase="parser",
                status="queued",
                message=f"Checkpointed ingestion after page {artifact.page_number}.",
                payload={
                    "nextPageNumber": artifact.page_number + 1,
                    "pageCount": total_page_count,
                    "reason": "another_source_waiting" if peer_waiting else "work_quantum_complete",
                },
            )
            logger.info("Checkpointed ingestion run %s after page %s", job.run_id, artifact.page_number)
            return False

    if (is_pdf or is_web) and page_count != total_page_count:
        raise RuntimeError("Bounded source parser did not return every expected page")
    assert_source_file_identity(source_path, source_identity)
    if not db.cycle_allowed(job.run_id):
        db.yield_job(job)
        return False
    db.complete_job(job)
    db.write_campaign_event(
        job=job,
        event_type="ingestion_run_completed",
        phase="parser",
        status="completed",
        message=f"Completed deterministic ingestion run for {job.original_filename}.",
        payload={
            "pageCount": page_count,
            "candidateCount": candidate_count,
            "queuedRuntimeReviewCount": queued_runtime_reviews,
            "candidateReviewQueued": True,
            "renderedTablePages": rendered_table_pages,
        },
    )
    logger.info("Completed deterministic ingestion run %s for %s", job.run_id, job.original_filename)
    return True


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
    requeue_interrupted_computations(db)
    for job in db.requeue_interrupted_jobs():
        logger.warning("Requeued interrupted ingestion run %s for %s", job.run_id, job.original_filename)
        db.write_campaign_event(
            job=job,
            event_type="ingestion_run_requeued_after_worker_restart",
            phase="parser",
            status="queued",
            message="Requeued interrupted ingestion run after worker startup.",
            payload={"reason": "worker started while ingestion run was still processing"},
        )
    last_pause_reason: str | None = None
    quantum_started = time.monotonic()
    presented_pages = 0
    prepared_items = 0
    extracted_items = 0
    def report_result(outcome: str, reason: str) -> None:
        # A later pause must not erase committed work from this allocation.
        # Keep its reason visible while crediting actual service to the native
        # scheduler; failed work is still reported by the exception path.
        if outcome in {'idle', 'deferred'} and (presented_pages or prepared_items or extracted_items):
            outcome = 'progressed'
        emit_result(outcome, reason)

    batch_pdf = config.run_once and config.work_job == 'rockingest-ingestion'
    pdf_claim_deadline = None
    if batch_pdf:
        soft_deadline, hard_deadline = extraction_deadlines(quantum_started, config.work_quantum_seconds)
        pdf_claim_deadline = min(soft_deadline, hard_deadline - 20)

    while True:
        job: IngestionJob | None = None
        # Start checkpointable phases until the soft quantum ends. The minimum
        # atomic start window belongs to the separate hard deadline; reserving
        # it at both limits discards useful time on every source rotation.
        if batch_pdf and extracted_items and (extracted_items >= 32 or
                time.monotonic() >= pdf_claim_deadline):
            report_result('progressed', 'extraction_checkpoint')
            return
        try:
            runtime_settings = db.read_worker_runtime_settings()
            pause_reason = automation_pause_reason(
                safe_mode_enabled=runtime_settings.automation_safe_mode_enabled,
                safe_mode_reason=runtime_settings.automation_safe_mode_reason,
                max_host_load_1m=runtime_settings.automation_max_host_load_1m,
                min_available_memory_mb=runtime_settings.automation_min_available_memory_mb,
            )
            if not pause_reason and not db.automation_allowed():
                pause_reason = "source_queue_suspended"
            if pause_reason:
                if pause_reason != last_pause_reason:
                    logger.info("Worker automation paused: %s", pause_reason)
                    last_pause_reason = pause_reason
                if config.run_once:
                    report_result('deferred','automation_paused' if runtime_settings.automation_safe_mode_enabled
                                or pause_reason=='source_queue_suspended' else 'host_pressure')
                    return
                time.sleep(config.poll_interval_seconds)
                continue
            last_pause_reason = None
            from .capture_preparation import next_preparation, process_preparation, delete_replaced_inputs, next_input_deletion
            deletion_id = next_input_deletion(db) if config.work_job in {"all", "rockingest-evidence"} else None
            if deletion_id:
                with heavy_job_lease(config.database_url, workload="ingestion", run_id=deletion_id) as acquired:
                    if acquired:
                        delete_replaced_inputs(db, config.storage_dir)
                if config.run_once:
                    report_result('progressed' if acquired else 'deferred',
                                'received_input_cleanup' if acquired else 'lease_busy')
                    return
                if not acquired:
                    time.sleep(config.poll_interval_seconds)
                continue
            preparation_id = next_preparation(db) if config.work_job in {"all", "rockingest-preparation"} else None
            if preparation_id is not None:
                with heavy_job_lease(config.database_url, workload="ingestion", run_id=preparation_id) as acquired:
                    if acquired:
                        preparation_seconds = config.work_quantum_seconds
                        preparation_deadline = None
                        if config.run_once and config.work_job == 'rockingest-preparation':
                            elapsed = time.monotonic() - quantum_started
                            timeout = int(os.environ.get('TOPOMARE_WORK_TIMEOUT_SECONDS', str(config.work_quantum_seconds)))
                            if not config.work_quantum_seconds <= timeout <= 3600:
                                raise ValueError('Invalid native preparation execution timeout')
                            claim_window = config.work_quantum_seconds - 30
                            if prepared_items and elapsed >= claim_window:
                                report_result('progressed', 'preparation_quantum')
                                return
                            preparation_seconds = max(1, int(config.work_quantum_seconds - elapsed))
                            preparation_deadline = quantum_started + timeout - 30
                        result = process_preparation(db, preparation_id, config.storage_dir,
                                                     quantum_seconds=preparation_seconds,
                                                     hard_deadline=preparation_deadline)
                        logger.info('Prepared capture job %s: %s', preparation_id, result or 'idle')
                if config.run_once:
                    if acquired and result in {'completed', 'progressed'} and config.work_job == 'rockingest-preparation':
                        prepared_items += 1
                        # OCR children release their models at each checkpoint.
                        # Share the remaining quantum across sources; every
                        # child also inherits the original hard deadline, so a
                        # slow atomic assembly cannot renew the host timeout.
                        claim_window = config.work_quantum_seconds - 30
                        if prepared_items < 32 and time.monotonic() - quantum_started < claim_window:
                            continue
                    report_result(result or 'idle' if acquired else 'deferred',
                                'preparation_quantum' if acquired else 'lease_busy')
                    return
                if not acquired:
                    time.sleep(config.poll_interval_seconds)
                continue
            if config.work_job in {"all", "rockingest-evidence"}:
                computation = next_computation(db, ocr_only=config.work_class == "foreground")
                if computation is not None:
                    kind, computation_id = computation
                    with heavy_job_lease(config.database_url, workload="ingestion", run_id=computation_id) as acquired:
                        if acquired:
                            result = process_computation(db, kind, computation_id, storage_dir=config.storage_dir)
                    if config.run_once:
                        report_result('completed' if acquired and result.get('state')=='succeeded' else 'deferred',
                                    'evidence_computation' if acquired else 'lease_busy')
                        return
                    if not acquired:
                        time.sleep(config.poll_interval_seconds)
                    continue
            source_kind = "web" if config.work_job == "rockingest-web-extraction" else (
                "file" if config.work_job == "rockingest-ingestion" else "all")
            extraction_allowed = config.work_job in {"all", "rockingest-ingestion", "rockingest-web-extraction"}
            next_run_id = db.next_queued_job_id(config.work_class, source_kind) if extraction_allowed else None
            if next_run_id is None:
                if config.work_job in {"all", "rockingest-evidence"} and config.work_class != "foreground":
                    from .page_presentation import next_presentation, process_presentation
                    presentation_id = next_presentation(db)
                    if presentation_id:
                        with heavy_job_lease(config.database_url, workload="ingestion", run_id=presentation_id) as acquired:
                            if acquired:
                                result = process_presentation(db, presentation_id, storage_dir=config.storage_dir)
                        if config.run_once:
                            if acquired and result == 'completed' and config.work_job == 'rockingest-evidence':
                                presented_pages += 1
                                # A native worker invocation owns a bounded work
                                # quantum. Recheck automation and host pressure
                                # between pages without discarding the rest of it.
                                if time.monotonic() - quantum_started < config.work_quantum_seconds:
                                    continue
                                report_result('progressed', 'evidence_presentation_checkpoint')
                                return
                            report_result(result or 'idle' if acquired else 'deferred',
                                        'evidence_presentation' if acquired else 'lease_busy')
                            return
                        if not acquired:
                            time.sleep(config.poll_interval_seconds)
                        continue
                if config.run_once:
                    logger.info("No queued ingestion jobs.")
                    report_result('completed' if presented_pages or prepared_items or extracted_items else 'idle',
                                'preparation_queue_drained' if prepared_items else
                                'extraction_complete' if extracted_items else
                                'evidence_presentation' if presented_pages else 'no_runnable_stage_work')
                    return
                time.sleep(config.poll_interval_seconds)
                continue
            acquired = False
            with heavy_job_lease(config.database_url, workload="ingestion", run_id=next_run_id) as acquired:
                if acquired:
                    job = db.claim_next_job(config.work_class, config.work_quantum_seconds + 180, source_kind)
                    if job is not None:
                        logger.info("Claimed ingestion run %s for %s", job.run_id, job.original_filename)
                        owned = db._workflow_claim
                        completed = (process_job(db, job, quantum_started_at=quantum_started, rotate_sources=True)
                                     if batch_pdf else process_job(db, job))
                        progressed = completed or bool(owned and owned.progressed)
                        if batch_pdf:
                            if progressed:
                                extracted_items += 1
                            else:
                                report_result('deferred', 'extraction_yielded')
                                return
                        elif config.run_once:
                            report_result('completed' if completed else 'progressed' if progressed else 'deferred',
                                        'extraction_complete' if completed else 'extraction_checkpoint')
            if not acquired or job is None:
                if config.run_once:
                    report_result('deferred' if not acquired else 'idle','lease_busy' if not acquired else 'claim_lost')
                    return
                time.sleep(config.poll_interval_seconds)
                continue
            if batch_pdf:
                continue
        except KeyboardInterrupt:
            if job is not None:
                db.yield_job(job)
            logger.info("Worker interrupted; durable work remains queued")
            if config.run_once:
                report_result('deferred','worker_interrupted')
            return
        except Exception as error:
            if job is None:
                logger.exception("Database or heavy-job gate is not ready; retrying")
                if config.run_once:
                    raise
                time.sleep(config.poll_interval_seconds)
                continue
            logger.exception("Failed ingestion run %s", job.run_id)
            try:
                db.write_campaign_event(
                    job=job,
                    event_type="ingestion_run_failed",
                    phase="parser",
                    status="failed",
                    message="Ingestion run failed.",
                    payload={"errorCode": "deterministic_ingestion_failed"},
                )
                db.fail_job(job, str(error))
            except Exception:
                logger.exception("Could not record failed ingestion run %s", job.run_id)
            if config.run_once:
                # The host scheduler must observe the failure recorded above.
                raise
        if config.run_once:
            return


def main() -> None:
    import signal
    from .resource_receipt import resource_receipt
    def interrupted(_signal, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        run_loop()
    finally:
        resource_receipt()


if __name__ == "__main__":
    main()
