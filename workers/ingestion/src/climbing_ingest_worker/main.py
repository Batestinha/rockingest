from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import replace
from pathlib import Path

from .candidates import extract_candidates
from .config import get_config
from .db import Database, IngestionJob
from .host_pressure import automation_pause_reason
from .heavy_job import heavy_job_lease
from .llm import (
    RuntimeReviewClient,
    StructuredExtractionClient,
    build_runtime_review_request,
    build_structured_extraction_request,
    filter_runtime_review_result,
    llm_provider_circuit_reason,
    llm_candidate_to_row,
    triage_page_for_runtime_review,
    triage_page_for_llm,
    with_deterministic_provenance,
)
from .llm_budget import LlmBudgetDecision, LlmBudgetTracker
from .parsers import parse_document
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .rendered_tables import extract_rendered_tables, should_extract_rendered_tables, with_rendered_tables

logger = logging.getLogger("climbing_ingest_worker")
RENDERED_TABLE_PRESSURE_WAIT_SECONDS = 90.0


def source_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def budget_artifact_payload(decision: LlmBudgetDecision, *, reasons: tuple[str, ...]) -> dict[str, object]:
    return {
        "task": decision.task,
        "reasons": list(reasons),
        "skipReason": decision.reason,
        "estimatedCostEur": decision.estimated_cost_eur,
        "pageBudgetEur": decision.page_budget_eur,
        "projectedRunEur": decision.projected_run_eur,
        "projectedDocumentEur": decision.projected_document_eur,
        "projectedDayEur": decision.projected_day_eur,
        "projectedMonthEur": decision.projected_month_eur,
    }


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


def process_job(db: Database, job: IngestionJob) -> None:
    source_path = Path(job.storage_path)
    if not source_path.exists():
        raise FileNotFoundError(f"Source file does not exist: {source_path}")
    if job.source_sha256 and source_file_sha256(source_path) != job.source_sha256.casefold():
        raise ValueError(
            f"Immutable source evidence hash mismatch for source document {job.source_document_id}."
        )

    config = get_config()
    runtime_settings = db.read_worker_runtime_settings()
    budget_tracker = LlmBudgetTracker(runtime_settings, db.read_llm_spend_snapshot_eur(job))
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
    page_artifacts = parse_document(
        job.media_type,
        source_path,
        config.storage_dir,
        job.source_document_id,
        job.run_id,
    )
    db.write_campaign_event(
        job=job,
        event_type="document_parse_completed",
        phase="parser",
        status="completed",
        message=f"Document parsing produced {len(page_artifacts)} page artifact(s).",
        payload={"pageCount": len(page_artifacts), "parserVersion": DETERMINISTIC_PARSER_VERSION},
    )
    llm_client = (
        StructuredExtractionClient(config.api_base_url, runtime_settings.llm_request_timeout_seconds)
        if runtime_settings.llm_assist_mode != "disabled"
        else None
    )
    # Codex-local runtime reviews are produced by the codex_runtime_review service.
    runtime_review_client = None
    llm_pages_used = 0
    llm_tasks_used = 0
    llm_review_pages_used = 0
    rendered_table_pages_used = 0
    llm_provider_failure_count = 0
    llm_provider_blocked_reason: str | None = None

    def record_llm_success() -> None:
        nonlocal llm_provider_failure_count
        llm_provider_failure_count = 0

    def record_llm_failure(error: Exception) -> None:
        nonlocal llm_provider_failure_count, llm_provider_blocked_reason
        llm_provider_failure_count += 1
        reason = llm_provider_circuit_reason(str(error), consecutive_failures=llm_provider_failure_count)
        if reason:
            llm_provider_blocked_reason = reason

    db.clear_pending_candidates(job)
    for artifact in page_artifacts:
        db.write_campaign_event(
            job=job,
            event_type="page_parse_started",
            phase="parser",
            status="processing",
            message=f"Parsing page {artifact.page_number}.",
            payload={"pageNumber": artifact.page_number},
        )
        preliminary_candidates = extract_candidates(job, artifact)
        rendered_table_status = "not_selected"
        rendered_table_payload: dict[str, object] = {
            "pageNumber": artifact.page_number,
            "preliminaryCandidateCount": len(preliminary_candidates),
        }
        if (
            runtime_settings.rendered_table_extraction_enabled
            and should_extract_rendered_tables(
                artifact,
                preliminary_candidates,
                sparse_text_line_threshold=runtime_settings.rendered_table_sparse_text_line_threshold,
            )
        ):
            rendered_table_status = "selected"
            if rendered_table_pages_used >= runtime_settings.rendered_table_max_pages_per_run:
                rendered_table_status = "skipped"
                rendered_table_payload["skipReason"] = "worker.renderedTableMaxPagesPerRun reached"
                artifact = with_rendered_tables(
                    artifact,
                    {
                        "attempted": False,
                        "tables": [],
                        "warnings": ["worker.renderedTableMaxPagesPerRun reached; rendered table extraction skipped."],
                    },
                )
            else:
                rendered_table_pause_reason = wait_for_rendered_table_capacity(runtime_settings, config.poll_interval_seconds)
                if rendered_table_pause_reason:
                    rendered_table_status = "skipped"
                    rendered_table_payload["skipReason"] = rendered_table_pause_reason
                    artifact = with_rendered_tables(
                        artifact,
                        {
                            "attempted": False,
                            "tables": [],
                            "warnings": [f"Rendered table extraction skipped: {rendered_table_pause_reason}"],
                        },
                    )
                else:
                    artifact = with_rendered_tables(
                        artifact,
                        extract_rendered_tables(
                            artifact,
                            max_rotations_per_page=runtime_settings.rendered_table_max_rotations_per_page,
                        ),
                    )
                    rendered_table_status = "completed"
                    rendered_table_payload["tableCount"] = len(artifact.artifact.get("tables", [])) if isinstance(artifact.artifact, dict) and isinstance(artifact.artifact.get("tables"), list) else 0
                    rendered_table_pages_used += 1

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
        if rendered_table_status != "not_selected":
            db.write_campaign_event(
                job=job,
                source_page_id=page_id,
                event_type="rendered_table_extraction",
                phase="parser",
                status=rendered_table_status,
                message=f"Rendered table extraction {rendered_table_status} for page {artifact.page_number}.",
                payload=rendered_table_payload,
            )
        budget_tracker.set_page_spend(page_id, db.read_llm_page_spend_eur(page_id))

        deterministic_candidates = extract_candidates(job, artifact)
        candidate_fingerprints: set[str] = set()
        stored_deterministic_candidates: list[dict[str, object]] = []
        for candidate in deterministic_candidates:
            enriched_candidate = with_deterministic_provenance(candidate, artifact)
            fingerprint = enriched_candidate["normalized_payload"].get("candidateFingerprint")
            if isinstance(fingerprint, str):
                candidate_fingerprints.add(fingerprint)
            candidate_id = db.write_candidate(
                job=job,
                source_page_id=page_id,
                entity_type=enriched_candidate["entity_type"],
                display_name=enriched_candidate["display_name"],
                raw_payload=enriched_candidate["raw_payload"],
                normalized_payload=enriched_candidate["normalized_payload"],
                source_citations=enriched_candidate["source_citations"],
                confidence=enriched_candidate["confidence"],
            )
            stored_deterministic_candidates.append(
                {
                    "id": candidate_id,
                    "entity_type": enriched_candidate["entity_type"],
                    "display_name": enriched_candidate["display_name"],
                    "raw_payload": enriched_candidate["raw_payload"],
                    "normalized_payload": enriched_candidate["normalized_payload"],
                    "source_citations": enriched_candidate["source_citations"],
                    "confidence": enriched_candidate["confidence"],
                }
            )

        db.write_campaign_event(
            job=job,
            source_page_id=page_id,
            event_type="deterministic_candidates_written",
            phase="parser",
            status="completed",
            message=f"Parser emitted {len(stored_deterministic_candidates)} candidate(s) for page {artifact.page_number}.",
            payload={
                "pageNumber": artifact.page_number,
                "candidateCount": len(stored_deterministic_candidates),
                "entityTypes": sorted({str(item["entity_type"]) for item in stored_deterministic_candidates}),
            },
        )

        runtime_review_decision = triage_page_for_runtime_review(
            artifact,
            stored_deterministic_candidates,
            mode=runtime_settings.llm_review_mode,
            min_candidate_confidence=runtime_settings.llm_review_min_candidate_confidence,
            include_images=runtime_settings.llm_review_include_images,
        )
        if runtime_settings.llm_review_mode != "disabled":
            runtime_review_budget_reached = runtime_review_decision is not None and llm_review_pages_used >= runtime_settings.llm_review_max_pages_per_run
            runtime_review_provider_blocked = runtime_review_decision is not None and llm_provider_blocked_reason is not None
            db.write_extraction_artifact(
                job=job,
                source_page_id=page_id,
                artifact_type="llm_runtime_review_triage",
                extractor_name="worker-llm-runtime-review-triage",
                extractor_version="0.1.0",
                payload={
                    "mode": runtime_settings.llm_review_mode,
                    "selected": runtime_review_decision is not None,
                    "reasons": list(runtime_review_decision.reasons) if runtime_review_decision else [],
                    "includeImage": runtime_review_decision.include_image if runtime_review_decision else False,
                    "deterministicParserVersion": DETERMINISTIC_PARSER_VERSION,
                    "deterministicCandidateCount": len(stored_deterministic_candidates),
                    "skipped": runtime_review_budget_reached or runtime_review_provider_blocked,
                    "skipReason": "worker.llmReviewMaxPagesPerRun reached"
                    if runtime_review_budget_reached
                    else llm_provider_blocked_reason
                    if runtime_review_provider_blocked
                    else None,
                },
            )

        if runtime_review_decision is not None and runtime_review_client is not None:
            if llm_provider_blocked_reason is not None:
                pass
            elif llm_review_pages_used < runtime_settings.llm_review_max_pages_per_run:
                budget_decision = budget_tracker.check(
                    source_page_id=page_id,
                    task="runtime_review",
                    include_image=runtime_review_decision.include_image,
                )
                if not budget_decision.allowed:
                    db.write_extraction_artifact(
                        job=job,
                        source_page_id=page_id,
                        artifact_type="llm_runtime_review_skipped",
                        extractor_name="worker-llm-spend-budget",
                        extractor_version="0.1.0",
                        payload=budget_artifact_payload(budget_decision, reasons=runtime_review_decision.reasons),
                    )
                    logger.info("LLM runtime review skipped for page %s: %s", artifact.page_number, budget_decision.reason)
                else:
                    budget_tracker.reserve(source_page_id=page_id, decision=budget_decision)
                    llm_review_pages_used += 1
                    db.write_campaign_event(
                        job=job,
                        source_page_id=page_id,
                        event_type="runtime_review_started",
                        phase="runtime_review",
                        status="processing",
                        message=f"Runtime review started for page {artifact.page_number}.",
                        payload={
                            "pageNumber": artifact.page_number,
                            "reasons": list(runtime_review_decision.reasons),
                            "includeImage": runtime_review_decision.include_image,
                        },
                    )
                    review_request = build_runtime_review_request(
                        job=job,
                        page_id=page_id,
                        page=artifact,
                        deterministic_candidates=stored_deterministic_candidates,
                        reasons=runtime_review_decision.reasons,
                        include_image=runtime_review_decision.include_image,
                    )
                    try:
                        review_result = runtime_review_client.review(review_request)
                        record_llm_success()
                        review_result = filter_runtime_review_result(
                            review_result,
                            min_severity=runtime_settings.llm_review_min_finding_severity,
                        )
                        review_id = db.write_runtime_review(
                            job=job,
                            source_page_id=page_id,
                            result=review_result,
                            deterministic_candidate_count=len(stored_deterministic_candidates),
                            deterministic_parser_version=DETERMINISTIC_PARSER_VERSION,
                        )
                        review_artifact_id = db.write_extraction_artifact(
                            job=job,
                            source_page_id=page_id,
                            artifact_type="llm_runtime_review",
                            extractor_name=f"llm:{review_result.get('provider', 'unknown')}",
                            extractor_version=str(review_result.get("promptVersion", "unknown")),
                            payload={
                                "reviewId": review_id,
                                "reasons": list(runtime_review_decision.reasons),
                                "result": review_result,
                                "budget": budget_artifact_payload(budget_decision, reasons=runtime_review_decision.reasons),
                            },
                            confidence=review_result.get("confidence")
                            if isinstance(review_result.get("confidence"), int | float)
                            and not isinstance(review_result.get("confidence"), bool)
                            else None,
                        )
                        db.write_llm_usage_event(
                            job=job,
                            source_page_id=page_id,
                            task="runtime_review",
                            usage=review_result.get("usage") if isinstance(review_result.get("usage"), dict) else None,
                            prompt_version=str(review_result.get("promptVersion", "unknown")),
                            extraction_artifact_id=review_artifact_id,
                            runtime_review_id=review_id,
                        )
                        db.write_campaign_event(
                            job=job,
                            source_page_id=page_id,
                            event_type="runtime_review_completed",
                            phase="runtime_review",
                            status=str(review_result.get("passRecommendation", "completed")),
                            message=f"Runtime review completed for page {artifact.page_number}.",
                            payload={
                                "pageNumber": artifact.page_number,
                                "reviewId": review_id,
                                "findingCount": len(review_result.get("findings", [])) if isinstance(review_result.get("findings"), list) else 0,
                                "feedbackCount": len(review_result.get("deterministicFeedback", [])) if isinstance(review_result.get("deterministicFeedback"), list) else 0,
                                "confidence": review_result.get("confidence"),
                                "provider": review_result.get("provider"),
                                "model": review_result.get("model"),
                            },
                        )
                    except Exception as error:
                        record_llm_failure(error)
                        logger.warning("LLM runtime review failed for page %s: %s", artifact.page_number, error)
                        review_id = db.write_runtime_review_error(
                            job=job,
                            source_page_id=page_id,
                            provider="llm:unavailable",
                            message=str(error),
                            deterministic_candidate_count=len(stored_deterministic_candidates),
                            deterministic_parser_version=DETERMINISTIC_PARSER_VERSION,
                        )
                        db.write_extraction_artifact(
                            job=job,
                            source_page_id=page_id,
                            artifact_type="llm_runtime_review_error",
                            extractor_name="llm:unavailable",
                            extractor_version="runtime-review-error-v1",
                            payload={
                                "reviewId": review_id,
                                "reasons": list(runtime_review_decision.reasons),
                                "error": str(error),
                                "budget": budget_artifact_payload(budget_decision, reasons=runtime_review_decision.reasons),
                            },
                        )
                        db.write_campaign_event(
                            job=job,
                            source_page_id=page_id,
                            event_type="runtime_review_failed",
                            phase="runtime_review",
                            status="failed",
                            message=f"Runtime review failed for page {artifact.page_number}: {error}",
                            payload={"pageNumber": artifact.page_number, "reviewId": review_id, "error": str(error)},
                        )

        triage_decisions = triage_page_for_llm(
            artifact,
            deterministic_candidates,
            mode=runtime_settings.llm_assist_mode,
            min_deterministic_confidence=runtime_settings.llm_min_deterministic_confidence,
            include_images=runtime_settings.llm_include_images,
        )
        if runtime_settings.llm_assist_mode != "disabled":
            llm_page_budget_reached = bool(triage_decisions) and llm_pages_used >= runtime_settings.llm_max_pages_per_run
            llm_task_budget_reached = bool(triage_decisions) and llm_tasks_used >= runtime_settings.llm_max_tasks_per_run
            llm_provider_blocked = bool(triage_decisions) and llm_provider_blocked_reason is not None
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
                    "deterministicParserVersion": DETERMINISTIC_PARSER_VERSION,
                    "pageConfidence": artifact.artifact.get("confidence") if isinstance(artifact.artifact, dict) else None,
                    "taskBudgetRemaining": max(0, runtime_settings.llm_max_tasks_per_run - llm_tasks_used),
                    "skipped": llm_page_budget_reached or llm_task_budget_reached or llm_provider_blocked,
                    "skipReason": "LLM_MAX_PAGES_PER_RUN reached"
                    if llm_page_budget_reached
                    else "worker.llmMaxTasksPerRun reached"
                    if llm_task_budget_reached
                    else llm_provider_blocked_reason
                    if llm_provider_blocked
                    else None,
                },
            )

        if not triage_decisions or llm_client is None:
            continue

        if llm_provider_blocked_reason is not None:
            for decision in triage_decisions:
                db.write_extraction_artifact(
                    job=job,
                    source_page_id=page_id,
                    artifact_type="llm_page_extraction_skipped",
                    extractor_name="worker-llm-provider-circuit-breaker",
                    extractor_version="0.1.0",
                    payload={
                        "task": decision.task,
                        "reasons": list(decision.reasons),
                        "skipReason": llm_provider_blocked_reason,
                    },
                )
            continue

        if llm_pages_used >= runtime_settings.llm_max_pages_per_run:
            continue

        if llm_tasks_used >= runtime_settings.llm_max_tasks_per_run:
            continue

        llm_page_counted = False
        for decision in triage_decisions:
            if llm_tasks_used >= runtime_settings.llm_max_tasks_per_run:
                db.write_extraction_artifact(
                    job=job,
                    source_page_id=page_id,
                    artifact_type="llm_page_extraction_skipped",
                    extractor_name="worker-llm-task-budget",
                    extractor_version="0.1.0",
                    payload={
                        "task": decision.task,
                        "reasons": list(decision.reasons),
                        "skipReason": "worker.llmMaxTasksPerRun reached",
                        "llmMaxTasksPerRun": runtime_settings.llm_max_tasks_per_run,
                    },
                )
                continue

            budget_decision = budget_tracker.check(
                source_page_id=page_id,
                task=decision.task,
                include_image=decision.include_image,
            )
            if not budget_decision.allowed:
                db.write_extraction_artifact(
                    job=job,
                    source_page_id=page_id,
                    artifact_type="llm_page_extraction_skipped",
                    extractor_name="worker-llm-spend-budget",
                    extractor_version="0.1.0",
                    payload=budget_artifact_payload(budget_decision, reasons=decision.reasons),
                )
                logger.info("LLM extraction skipped for page %s task %s: %s", artifact.page_number, decision.task, budget_decision.reason)
                continue

            request = build_structured_extraction_request(
                job=job,
                page_id=page_id,
                page=artifact,
                task=decision.task,
                deterministic_candidates=deterministic_candidates,
                reasons=decision.reasons,
                include_image=decision.include_image,
            )
            budget_tracker.reserve(source_page_id=page_id, decision=budget_decision)
            if not llm_page_counted:
                llm_pages_used += 1
                llm_page_counted = True
            llm_tasks_used += 1
            db.write_campaign_event(
                job=job,
                source_page_id=page_id,
                event_type="llm_extraction_started",
                phase="llm_extraction",
                status="processing",
                message=f"LLM extraction task {decision.task} started for page {artifact.page_number}.",
                payload={
                    "pageNumber": artifact.page_number,
                    "task": decision.task,
                    "reasons": list(decision.reasons),
                    "includeImage": decision.include_image,
                },
            )
            try:
                result = llm_client.extract(request)
                record_llm_success()
            except Exception as error:
                record_llm_failure(error)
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
                        "budget": budget_artifact_payload(budget_decision, reasons=decision.reasons),
                    },
                )
                db.write_campaign_event(
                    job=job,
                    source_page_id=page_id,
                    event_type="llm_extraction_failed",
                    phase="llm_extraction",
                    status="failed",
                    message=f"LLM extraction task {decision.task} failed for page {artifact.page_number}: {error}",
                    payload={"pageNumber": artifact.page_number, "task": decision.task, "error": str(error)},
                )
                if llm_provider_blocked_reason is not None:
                    break
                continue

            inserted_candidate_ids: list[str] = []
            skipped_candidates: list[dict[str, str | None]] = []
            for skipped in result.get("skippedCandidates", []):
                if not isinstance(skipped, dict):
                    continue
                reason = skipped.get("reason")
                index = skipped.get("index")
                skipped_candidates.append(
                    {
                        "reason": f"api skipped invalid candidate {index}: {reason}"
                        if isinstance(reason, str)
                        else "api skipped invalid candidate",
                        "fingerprint": None,
                    }
                )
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

            extraction_artifact_id = db.write_extraction_artifact(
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
                    "budget": budget_artifact_payload(budget_decision, reasons=decision.reasons),
                },
                confidence=result.get("confidence")
                if isinstance(result.get("confidence"), int | float) and not isinstance(result.get("confidence"), bool)
                else None,
            )
            db.write_llm_usage_event(
                job=job,
                source_page_id=page_id,
                task=decision.task,
                usage=result.get("usage") if isinstance(result.get("usage"), dict) else None,
                prompt_version=str(result.get("promptVersion", "unknown")),
                extraction_artifact_id=extraction_artifact_id,
            )
            db.write_campaign_event(
                job=job,
                source_page_id=page_id,
                event_type="llm_extraction_completed",
                phase="llm_extraction",
                status="completed",
                message=f"LLM extraction task {decision.task} inserted {len(inserted_candidate_ids)} candidate(s) for page {artifact.page_number}.",
                payload={
                    "pageNumber": artifact.page_number,
                    "task": decision.task,
                    "insertedCandidateIds": inserted_candidate_ids,
                    "skippedCandidateCount": len(skipped_candidates),
                    "provider": result.get("provider"),
                    "model": result.get("model"),
                    "confidence": result.get("confidence"),
                },
            )

    db.complete_job(job)
    db.write_campaign_event(
        job=job,
        event_type="ingestion_run_completed",
        phase="parser",
        status="completed",
        message=f"Completed ingestion run for {job.original_filename}.",
        payload={
            "pageCount": len(page_artifacts),
            "llmPagesUsed": llm_pages_used,
            "llmTasksUsed": llm_tasks_used,
            "llmReviewPagesUsed": llm_review_pages_used,
            "renderedTablePagesUsed": rendered_table_pages_used,
        },
    )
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
    requeued_jobs = db.requeue_interrupted_jobs()
    for job in requeued_jobs:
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

    while True:
        job: IngestionJob | None = None
        try:
            runtime_settings = db.read_worker_runtime_settings()
            pause_reason = automation_pause_reason(
                safe_mode_enabled=runtime_settings.automation_safe_mode_enabled,
                safe_mode_reason=runtime_settings.automation_safe_mode_reason,
                max_host_load_1m=runtime_settings.automation_max_host_load_1m,
                min_available_memory_mb=runtime_settings.automation_min_available_memory_mb,
            )
            if pause_reason:
                if pause_reason != last_pause_reason:
                    logger.info("Worker automation paused: %s", pause_reason)
                    last_pause_reason = pause_reason
                if config.run_once:
                    return
                time.sleep(config.poll_interval_seconds)
                continue
            last_pause_reason = None
            next_run_id = db.next_queued_job_id()
            if next_run_id is None:
                if config.run_once:
                    logger.info("No queued ingestion jobs.")
                    return
                time.sleep(config.poll_interval_seconds)
                continue
            with heavy_job_lease(
                config.database_url,
                workload="ingestion",
                run_id=next_run_id,
            ) as acquired:
                if acquired:
                    job = db.claim_next_job()
                    if job is not None:
                        logger.info("Claimed ingestion run %s for %s", job.run_id, job.original_filename)
                        process_job(db, job)
            if not acquired:
                if config.run_once:
                    return
                # The lease context has already closed its database session.
                time.sleep(config.poll_interval_seconds)
                continue
            if job is None:
                if config.run_once:
                    return
                time.sleep(config.poll_interval_seconds)
                continue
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
                    message=f"Ingestion run failed: {error}",
                    payload={"error": str(error)},
                )
                db.fail_job(job, str(error))
            except Exception:
                logger.exception("Could not record failed ingestion run %s", job.run_id)

        if config.run_once:
            return


def main() -> None:
    run_loop()


if __name__ == "__main__":
    main()
