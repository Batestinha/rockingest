from __future__ import annotations

from . import workflow

import argparse
import hashlib
import shutil
import json
import os
import re
import signal
import shlex
import subprocess
import sys
import time
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID
from uuid import uuid4

from .codex_environment import (
    CANONICAL_CODEX_AUTH_FILE,
    codex_review_exec_args,
    codex_child_process_config,
    codex_popen_kwargs,
    copy_storage_file_into_workspace,
    create_child_handoff_file,
    disposable_codex_directory,
    prepare_codex_workspace,
    read_child_handoff_file,
    require_child_uid_reaped,
    stage_codex_home,
    synchronize_refreshed_codex_auth,
    validate_codex_auth_file,
)
from .codex_jobs import (
    CodexJob,
    claim_job,
    defer_job_for_auth,
    fail_job,
    next_job_id,
    rate_limit_job,
    record_host_pressure_pause,
    record_readiness,
    requeue_interrupted_jobs,
    sanitized_error_code,
    succeed_job,
    review_input_sha256,
    start_review_model_call,
    finish_review_model_call,
    defer_job_for_runtime,
)
from .review_response import ReviewResponseError, response_schema, validate_response
from .review_recovery import recovery_prompt
from .codex_auth import run_pending_auth_session
from .db import Database, IngestionJob
from .llm import build_runtime_review_request, triage_page_for_runtime_review, validate_runtime_review_result
from .heavy_job import heavy_job_lease
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .parsers import PageArtifact
from .agent_runtime import AgentError, AgentRequest, execute_agent, last_attempt_metadata, is_waiting_error

CODEX_REVIEW_PROVIDER = "codex-local"
CODEX_REVIEW_PROMPT_VERSION = "source-runtime-review-v4"


def _review_origin() -> tuple[str, str]:
    origin = last_attempt_metadata()
    return (f"{origin['provider']}:{origin['accessType']}" if origin else "manual-source-review",
            str(origin.get("model", "unassigned")))


def automatic_review_timeout_seconds(base_seconds: int, retry: Any) -> int:
    count = retry if type(retry) is int and 0 <= retry <= 3 else 0
    return min(base_seconds + count * min(300, max(30, base_seconds // 2)),
               max(base_seconds, 1800))


def _native_review_deadline() -> float | None:
    """Share one host quantum across staging, the review and its correction."""
    value = os.environ.get("TOPOMARE_WORK_QUANTUM_SECONDS")
    if value is None:
        return None
    try:
        quantum = int(value)
    except ValueError as error:
        raise ValueError("Invalid review work quantum") from error
    if not 120 <= quantum <= 3600:
        raise ValueError("Review work quantum is outside the supported host range")
    # Preserve time to import a complete response or record the failure and
    # reap the provider process before the host executor's outer deadline.
    return time.monotonic() + quantum - 90


def _remaining_review_timeout(requested: int, deadline: float | None) -> int:
    remaining = requested if deadline is None else min(requested, int(deadline - time.monotonic()))
    if remaining < 1:
        raise AgentError("agent_timeout", retryable=True)
    return remaining


def _codex_exec_failure_flags(error: Exception) -> dict[str, bool]:
    """Classify startup failures without recording CLI output or credentials."""
    text = str(error).casefold()
    permission = any(value in text for value in ("permission denied", "operation not permitted"))
    # Only classify the sandbox's own failure lines. Paths elsewhere in CLI
    # diagnostics (including the configured deny profile) are not failures.
    sandbox_lines = [line for line in text.splitlines() if "bwrap:" in line and
                     any(value in line for value in ("permission denied", "operation not permitted"))]
    return {
        "permissionDenied": permission,
        "sandboxPermission": permission and any(value in text for value in ("bwrap", "sandbox", "landlock")),
        "namespaceDenied": permission and any(value in text for value in ("namespace", "unshare", "pivot_root")),
        "cliArgument": any(value in text for value in ("unexpected argument", "unrecognized option", "unknown argument")),
        "missingConfig": bool(re.search(r"(?:permission profile.{0,80}not found|configuration error|unknown config)", text)),
        "modelUnavailable": bool(re.search(r"model.{0,150}(?:not supported|unsupported|not available|not found|does not exist)", text)),
        "authentication": any(value in text for value in ("not logged in", "invalid_grant", "login required", "unauthorized")),
        "sandboxDirectory": any("mkdir" in line or "directory" in line for line in sandbox_lines),
        "sandboxMount": any("mount" in line for line in sandbox_lines),
        "sandboxProcFilesystem": any("/proc/" in line or "/proc " in line for line in sandbox_lines),
        "sandboxSystemFilesystem": any("/sys/" in line or "/sys " in line for line in sandbox_lines),
        "sandboxTemporaryFilesystem": any("/tmp/" in line or "/tmp " in line for line in sandbox_lines),
    }

ReviewMode = Literal["selective", "all_pages"]

ALLOWED_FINDING_TYPES = {
    "missing_candidate",
    "normalization_error",
    "wrong_candidate",
    "citation_error",
    "duplicate_candidate",
    "context_gap",
    "low_confidence",
    "other",
}
ALLOWED_ENTITY_TYPES = {
    "area",
    "crag",
    "sector",
    "wall",
    "sport_route",
    "boulder_problem",
    "multipitch_route",
    "pitch",
    "approach",
    "parking",
    "access_note",
    "hazard_note",
    "topo_image",
}
ALLOWED_SEVERITIES = {"low", "medium", "high"}
ALLOWED_PASS_RECOMMENDATIONS = {"pass", "pass_with_manual_review", "fail"}


class InvalidReviewFactError(ValueError):
    """An agent fact contradicts the selected immutable review context."""

    error_code = "codex_invalid_source_fact"


class UnboundReviewFactError(InvalidReviewFactError):
    """The agent used an ID or parser revision other than the selected source."""


def _bind_review_facts_with_exact_source_text(result: dict[str, Any],
                                               review_context: Mapping[str, Any],
                                               source_page_id: str) -> int:
    """Correct provenance metadata only when the selected source proves the text.

    The model cannot choose an ID or parser version. An unbound fact without
    an exact text match remains invalid, including claims about another page.
    """
    evidence = [review_context.get("text")]
    artifact = review_context.get("pageArtifact")
    if isinstance(artifact, Mapping):
        evidence.append(artifact.get("nativeLayoutText"))
        tables = artifact.get("tables")
        if isinstance(tables, list):
            for table in tables:
                if not isinstance(table, Mapping):
                    continue
                rows = table.get("rows")
                if isinstance(rows, list):
                    evidence.extend(row.get("text") for row in rows if isinstance(row, Mapping))
    source_texts = [value for value in evidence if isinstance(value, str)]
    rebound = 0
    for finding in result.get("findings", []):
        if not isinstance(finding, Mapping):
            continue
        for key in ("currentValue", "suggestedValue"):
            value = finding.get(key)
            fact = value.get("expectedFact") if isinstance(value, Mapping) else None
            if not isinstance(fact, dict):
                continue
            source_text = fact.get("sourceText")
            if (not isinstance(source_text, str) or not source_text.strip()
                    or not any(source_text in evidence_text for evidence_text in source_texts)):
                raise UnboundReviewFactError(
                    f"{key}.expectedFact is not bound to exact text on the selected source page."
                )
            context_text = fact.get("sourceContextText")
            if context_text is not None and (not context_text.strip() or not any(context_text in text for text in source_texts)):
                raise UnboundReviewFactError("expectedFact.sourceContextText is not on the selected page")
            source_rows = [row for table in (artifact or {}).get("tables", []) for row in table.get("rows", [])
                if row.get("text") == source_text]
            if len(source_rows) > 1 and (fact.get("tableKey") is None or fact.get("renderedTableRowIndex") is None):
                raise UnboundReviewFactError("Repeated source rows require exact tableKey and renderedTableRowIndex")
            if fact.get("tableKey") is not None or fact.get("renderedTableRowIndex") is not None:
                matching_rows = [row for table in (artifact or {}).get("tables", [])
                    if table.get("tableKey", table.get("renderedTableKey")) == fact.get("tableKey")
                    for row in table.get("rows", [])
                    if row.get("rowIndex") == fact.get("renderedTableRowIndex")
                    and row.get("text") == source_text]
                if len(matching_rows) != 1:
                    raise UnboundReviewFactError("expectedFact table row does not match the selected source")
            fact["sourcePageId"] = source_page_id
            fact["extractionVersion"] = DETERMINISTIC_PARSER_VERSION
            rebound += 1
    return rebound


def _assert_review_fact_bindings(result: Mapping[str, Any], source_page_id: str,
                                 parser_version: str) -> None:
    for finding in result.get("findings", []):
        if not isinstance(finding, Mapping):
            continue
        for key in ("currentValue", "suggestedValue"):
            value = finding.get(key)
            fact = value.get("expectedFact") if isinstance(value, Mapping) else None
            if fact is None:
                continue
            if (not isinstance(fact, Mapping) or fact.get("sourcePageId") != source_page_id
                    or fact.get("extractionVersion") != parser_version):
                raise UnboundReviewFactError(
                    f"{key}.expectedFact must use selected sourcePageId {source_page_id} "
                    f"and extractionVersion {parser_version}."
                )


def _assert_review_fact_consistency(result: Mapping[str, Any],
                                    review_context: Mapping[str, Any]) -> None:
    """Do not import missing rows that already exist or unverified diagram claims."""
    candidates = review_context.get("pageCandidates", review_context.get("deterministicCandidates"))
    if not isinstance(candidates, list):
        candidates = []
    normalize = lambda value: " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().split())
    for finding in result.get("findings", []):
        if not isinstance(finding, Mapping):
            continue
        kind = finding.get("findingType")
        if kind == "wrong_candidate":
            suggested = finding.get("suggestedValue")
            nested_current = suggested.get("currentValue") if isinstance(suggested, Mapping) else None
            if isinstance(nested_current, Mapping) and nested_current.get("expectedFact") is not None:
                raise InvalidReviewFactError(
                    "wrong_candidate expectedFact belongs directly in finding.currentValue, "
                    "not inside finding.suggestedValue.currentValue."
                )
        value = finding.get("suggestedValue") if kind == "missing_candidate" else finding.get("currentValue")
        fact = value.get("expectedFact") if isinstance(value, Mapping) else None
        if kind == "normalization_error":
            suggested = finding.get("suggestedValue")
            fact = suggested.get("expectedFact") if isinstance(suggested, Mapping) else None
        if not isinstance(fact, Mapping):
            continue
        if (kind in {"missing_candidate", "normalization_error"}
                and fact.get("entityType") in {"boulder_problem", "sport_route", "multipitch_route"}
                and fact.get("displayName") == "?" and "?" not in str(fact.get("sourceText") or "")):
            match = re.match(r"^\s*(\d{1,3})\s{2,}", str(fact.get("sourceText") or ""))
            if match and (fact.get("sourceBlankNameVerified") is not True
                          or fact.get("sourceNameState") != "source_placeholder"
                          or fact.get("sourceLabel") != match.group(1)):
                raise InvalidReviewFactError(
                    "A blank-name route row needs an image-verified sourceBlankNameVerified true, "
                    "sourceNameState source_placeholder, and its printed sourceLabel in expectedFact."
                )
        if kind == "missing_candidate" and all(fact.get(key) for key in ("entityType", "displayName", "sourceText")):
            for candidate in candidates:
                if not isinstance(candidate, Mapping):
                    continue
                if candidate.get("entityType") != fact["entityType"] or normalize(candidate.get("displayName")) != normalize(fact["displayName"]):
                    continue
                citations = candidate.get("sourceCitations")
                if isinstance(citations, list) and any(
                    isinstance(citation, Mapping)
                    and normalize(citation.get("sourceText")) == normalize(fact["sourceText"])
                    for citation in citations
                ):
                    raise InvalidReviewFactError(
                        f"missing_candidate {fact['displayName']} already exists with the same cited source row."
                    )
        if (kind == "wrong_candidate" and fact.get("entityType") in {"boulder_problem", "sport_route", "multipitch_route"}
                and fact.get("displayName") == "?" and "?" not in str(fact.get("sourceText") or "")
                and fact.get("sourceNonRouteAnnotationVerified") is not True):
            raise InvalidReviewFactError(
                "A '?' route claimed to come from a non-route diagram label needs image verification "
                "and expectedFact.sourceNonRouteAnnotationVerified true, or the claim must be withdrawn."
            )


def _default_candidate_audit(record: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    deterministic_count = record.get("deterministicCandidateCount")
    if not isinstance(deterministic_count, int) or deterministic_count < 0:
        deterministic_count = 0
    finding_count = len(result.get("findings", [])) if isinstance(result.get("findings"), list) else 0
    return {
        "deterministicCandidateCount": deterministic_count,
        "reviewedCandidateCount": deterministic_count,
        "acceptedCandidateCount": max(0, deterministic_count - finding_count),
        "suspectCandidateCount": finding_count,
        "rejectedCandidateCount": 0,
        "notes": [],
    }


def _default_review_checklist(result: Mapping[str, Any]) -> dict[str, Any]:
    pass_recommendation = result.get("passRecommendation")
    checked = pass_recommendation == "pass"
    return {
        "checkedEveryCandidate": checked,
        "checkedPageImage": checked,
        "checkedFalsePositiveRoutes": checked,
        "checkedWrongGrades": checked,
        "checkedMalformedOcr": checked,
        "checkedMissingRows": checked,
        "checkedPlaceholderRows": checked,
        "notes": ["Legacy Codex import did not include the expanded review checklist."],
    }


def export_review_contexts(
    database_url: str,
    *,
    campaign_id: str | None = None,
    ingestion_run_id: str | None = None,
    source_document_id: str | None = None,
    source_page_id: str | None = None,
    limit: int = 20,
    mode: ReviewMode = "selective",
    include_reviewed: bool = False,
) -> dict[str, Any]:
    import psycopg
    from psycopg.rows import dict_row

    selectors = [campaign_id, ingestion_run_id, source_document_id]
    if sum(1 for selector in selectors if selector) != 1:
        raise ValueError("Provide exactly one of campaign_id, ingestion_run_id, or source_document_id.")

    contexts: list[dict[str, Any]] = []
    with workflow.connection(database_url, row_factory=dict_row) as conn:
        page_rows = _load_page_rows(
            conn,
            campaign_id=campaign_id,
            ingestion_run_id=ingestion_run_id,
            source_document_id=source_document_id,
            include_reviewed=include_reviewed,
            limit=max(limit * 4, limit),
            source_page_id=source_page_id,
        )
        for row in page_rows:
            if len(contexts) >= limit:
                break
            candidates = _load_candidates(conn, str(row["ingestion_run_id"]), str(row["source_page_id"]))
            artifact = row["artifact"] if isinstance(row["artifact"], dict) else {}
            ocr_retry_available = False
            if artifact.get("ocrRegionSet"):
                generation = conn.execute(
                    """SELECT EXISTS (
                         SELECT 1 FROM processing_generations g
                         JOIN source_versions v ON v.workspace_document_id=g.workspace_document_id
                         WHERE v.source_document_id=%s
                           AND g.state IN ('final','needs_review','provisional','testing_improvement')
                       ) AS available""",
                    [row["source_document_id"]],
                ).fetchone()
                ocr_retry_available = bool(generation and generation["available"])
                from .ocr_adjudication import load_region_set
                artifact = {**artifact, "ocrRegionSet": load_region_set(conn,
                    ingestion_run_id=str(row["ingestion_run_id"]), source_page_id=str(row["source_page_id"]), artifact=artifact)}
            page = PageArtifact(
                page_number=int(row["page_number"]),
                width=row.get("width"),
                height=row.get("height"),
                image_storage_path=row.get("image_storage_path"),
                text_content=row.get("text_content"),
                artifact=artifact,
                source_page_id=str(row["source_page_id"]),
            )
            decision = triage_page_for_runtime_review(
                page,
                candidates,
                mode=mode,
                min_candidate_confidence=0.82,
                include_images=True,
            )
            if decision is None:
                continue
            job = IngestionJob(
                run_id=str(row["ingestion_run_id"]),
                source_document_id=str(row["source_document_id"]),
                storage_path=str(row["storage_path"]),
                media_type=str(row["media_type"]),
                original_filename=str(row["original_filename"]),
            )
            request = build_runtime_review_request(
                job=job,
                page_id=str(row["source_page_id"]),
                page=page,
                deterministic_candidates=candidates,
                reasons=decision.reasons,
                include_image=decision.include_image,
                full_coverage=True,
            )
            contexts.append(
                {
                    "ingestionRunId": str(row["ingestion_run_id"]),
                    "sourceDocumentId": str(row["source_document_id"]),
                    "sourcePageId": str(row["source_page_id"]),
                    "documentName": str(row["original_filename"]),
                    "pageNumber": int(row["page_number"]),
                    "existingReviewCount": int(row["existing_review_count"] or 0),
                    "deterministicCandidateCount": len(candidates),
                    "ocrRetryAvailable": ocr_retry_available,
                    **request,
                }
            )

    return {
        "schemaVersion": "codex-runtime-review-contexts-v1",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "provider": _review_origin()[0],
        "model": _review_origin()[1],
        "promptVersion": CODEX_REVIEW_PROMPT_VERSION,
        "instructions": (
            "Create an import file with schemaVersion codex-runtime-review-import-v1 and a reviews array. "
            "Each review must include ingestionRunId, sourceDocumentId, sourcePageId, and either result or "
            "summary/findings/deterministicFeedback/warnings fields."
        ),
        "contexts": _jsonable(contexts),
    }


def import_reviews(database_url: str, payload: Any, *, review_only: bool = False) -> list[str]:
    import psycopg
    from psycopg.rows import dict_row

    records = normalize_review_records(payload)
    db = Database(database_url)
    review_ids: list[str] = []

    with workflow.connection(database_url, row_factory=dict_row) as conn:
        for record in records:
            job = _load_job_for_review(conn, record)
            source_page_id = str(record["sourcePageId"])
            deterministic_candidate_count = record.get("deterministicCandidateCount")
            if not isinstance(deterministic_candidate_count, int):
                deterministic_candidate_count = _count_candidates(conn, job.run_id, source_page_id)

            result = normalize_review_result(record)
            review_id = db.write_runtime_review(
                job=job,
                source_page_id=source_page_id,
                result=result,
                deterministic_candidate_count=deterministic_candidate_count,
                deterministic_parser_version=str(record.get("deterministicParserVersion") or DETERMINISTIC_PARSER_VERSION),
                staged=True,
            )
            try:
                db.write_extraction_artifact(
                    job=job,
                    source_page_id=source_page_id,
                    artifact_type="llm_runtime_review",
                    extractor_name=f"manual:{CODEX_REVIEW_PROVIDER}",
                    extractor_version=str(result["promptVersion"]),
                    payload={
                        "reviewId": review_id,
                        "result": result,
                        "source": "codex-runtime-review-import",
                    },
                    confidence=result.get("confidence") if isinstance(result.get("confidence"), int | float) else None,
                )
                if not review_only:
                    from .ocr_adjudication import persist_page_adjudication
                    adjudication = persist_page_adjudication(db, job=job, source_page_id=source_page_id,
                        runtime_review_id=review_id, actions=result.get("ocrActions", []), visual_readings=result.get("visualReadings", []))
                db.finalize_runtime_review(review_id, result)
            except Exception:
                db.fail_runtime_review(review_id)
                raise
            if not review_only and "ocrActions" in result and not adjudication["retryCount"]:
                from .visual_pipeline import extract_visual_artifacts
                extract_visual_artifacts(db, job=job, source_page_id=source_page_id,
                    storage_dir=Path(os.environ['STORAGE_DIR']))
            review_ids.append(review_id)

    return review_ids


def normalize_review_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict) and isinstance(payload.get("reviews"), list):
        records = payload["reviews"]
    elif isinstance(payload, dict):
        records = [payload]
    else:
        raise ValueError("Review import payload must be a JSON object or array.")

    normalized: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"Review record {index + 1} must be a JSON object.")
        for key in ("ingestionRunId", "sourceDocumentId", "sourcePageId"):
            if not isinstance(record.get(key), str) or not record[key].strip():
                raise ValueError(f"Review record {index + 1} is missing {key}.")
        normalize_review_result(record)
        normalized.append(record)
    return normalized


def normalize_review_result(record: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(record.get("result"), dict):
        result = dict(record["result"])
    else:
        result = {
            "summary": record.get("summary", {}),
            "findings": record.get("findings", []),
            "deterministicFeedback": record.get("deterministicFeedback", []),
            "warnings": record.get("warnings", []),
        }
        if "confidence" in record:
            result["confidence"] = record["confidence"]
        if "ocrActions" in record:
            result["ocrActions"] = record["ocrActions"]
        if "visualReadings" in record:
            result["visualReadings"] = record["visualReadings"]

    # Model output is candidate evidence, never trusted runtime provenance.
    # Fix these fields at the controller boundary and return a closed payload
    # so unsolicited usage/token/cost or identity fields cannot be persisted.
    result["provider"], result["model"] = _review_origin()
    result["promptVersion"] = CODEX_REVIEW_PROMPT_VERSION
    result.setdefault("summary", {})
    result.setdefault("findings", [])
    result.setdefault("deterministicFeedback", [])
    result.setdefault("warnings", [])
    if not isinstance(result.get("summary"), dict):
        summary_text = str(result.get("summary") or "").strip()
        result["summary"] = {"overallAssessment": summary_text} if summary_text else {}
    if not isinstance(result.get("findings"), list):
        result["findings"] = []
    if not isinstance(result.get("deterministicFeedback"), list):
        result["deterministicFeedback"] = []
    if not isinstance(result.get("warnings"), list):
        warning_text = str(result.get("warnings") or "").strip()
        result["warnings"] = [warning_text] if warning_text else []
    if isinstance(result.get("ocrActions"), list):
        from .ocr_regions import validate_action
        accepted_actions: list[dict[str, Any]] = []
        rejected_actions = 0
        for action in result["ocrActions"][:256]:
            try:
                accepted_actions.append(validate_action(action))
            except (TypeError, ValueError):
                rejected_actions += 1
        rejected_actions += max(0, len(result["ocrActions"]) - 256)
        result["ocrActions"] = accepted_actions
        if rejected_actions:
            result["warnings"].append(
                f"Discarded {rejected_actions} unsafe or unsupported OCR action(s); manual review remains required."
            )
            result["passRecommendation"] = "pass_with_manual_review"
    if "visualReadings" in result:
        from .visual_observations import validate_visual_reading
        readings = result["visualReadings"] if isinstance(result["visualReadings"], list) else []
        accepted_readings: list[dict[str, Any]] = []
        rejected_readings = 0 if isinstance(result["visualReadings"], list) else 1
        for reading in readings[:250]:
            try:
                accepted_readings.append(validate_visual_reading(reading))
            except (TypeError, ValueError):
                rejected_readings += 1
        rejected_readings += max(0, len(readings) - 250)
        result["visualReadings"] = accepted_readings
        if rejected_readings:
            result["warnings"].append(
                f"Discarded {rejected_readings} unsafe or unsupported visual reading(s); manual review remains required."
            )
            result["passRecommendation"] = "pass_with_manual_review"
    result["findings"] = _normalize_findings(result["findings"])
    _downgrade_incidental_visual_caption_findings(result)
    result["deterministicFeedback"] = _normalize_feedback_items(result["deterministicFeedback"])
    if result.get("passRecommendation") not in ALLOWED_PASS_RECOMMENDATIONS:
        result["passRecommendation"] = "fail" if result["findings"] else "pass_with_manual_review"
    if not isinstance(result.get("candidateAudit"), dict):
        result["candidateAudit"] = _default_candidate_audit(record, result)
    if not isinstance(result.get("mustReviewCandidateIds"), list):
        result["mustReviewCandidateIds"] = []
    if not isinstance(result.get("checklist"), dict):
        result["checklist"] = _default_review_checklist(result)
    allowed_result_keys = {
        "provider",
        "model",
        "promptVersion",
        "summary",
        "findings",
        "deterministicFeedback",
        "passRecommendation",
        "candidateAudit",
        "mustReviewCandidateIds",
        "checklist",
        "confidence",
        "warnings",
        "ocrActions",
        "visualReadings",
    }
    result = {key: value for key, value in result.items() if key in allowed_result_keys}
    validated = validate_runtime_review_result(result)
    _validate_findings(validated.get("findings", []))
    _validate_feedback(validated.get("deterministicFeedback", []))
    return validated


def _first_text(*values: Any, fallback: str) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _normalize_findings(findings: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not isinstance(findings, list):
        return normalized
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        item = dict(finding)
        if item.get("severity") not in ALLOWED_SEVERITIES:
            item["severity"] = "medium"
        finding_type = item.get("findingType") or item.get("type")
        item["findingType"] = finding_type if finding_type in ALLOWED_FINDING_TYPES else "context_gap"
        if item.get("entityType") is not None and item.get("entityType") not in ALLOWED_ENTITY_TYPES:
            item.pop("entityType", None)
        item["evidenceText"] = _first_text(
            item.get("evidenceText"),
            item.get("evidence"),
            item.get("sourceText"),
            item.get("description"),
            item.get("summary"),
            fallback="Codex reported a parser issue without source evidence text.",
        )
        normalized.append(item)
    return normalized


def _is_incidental_visual_caption_finding(finding: Mapping[str, Any]) -> bool:
    if finding.get("findingType") != "context_gap" or finding.get("entityType"):
        return False
    evidence = str(finding.get("evidenceText") or "").lower()
    if not re.search(r"\b(caption|cover|photo|credit|vertical)\b", evidence):
        return False
    return not re.search(r"\b(route table|rendered table|route list|sector list|candidate|row)\b", evidence)


def _is_ambiguous_map_annotation_finding(finding: Mapping[str, Any], warning_text: str) -> bool:
    if finding.get("findingType") != "context_gap":
        return False
    if finding.get("entityType") not in {None, "sector", "approach"}:
        return False
    evidence = str(finding.get("evidenceText") or "").lower()
    combined = f"{evidence} {warning_text.lower()}"
    if not re.search(r"\b(map labels?|map annotations?|image annotations?|arrows?)\b", combined):
        return False
    if re.search(r"\b(route table|rendered table|route list|sector list|candidate row)\b", evidence):
        return False
    return bool(re.search(r"\b(ambiguous|annotation|access/sector map|not route|not a route|not part of)\b", combined))


def _downgrade_incidental_visual_caption_findings(result: dict[str, Any]) -> None:
    findings = result.get("findings")
    if not isinstance(findings, list):
        return
    kept: list[dict[str, Any]] = []
    warnings = result.get("warnings")
    if not isinstance(warnings, list):
        warnings = []
        result["warnings"] = warnings
    warning_text = " ".join(str(warning) for warning in warnings)
    for finding in findings:
        if isinstance(finding, Mapping) and _is_incidental_visual_caption_finding(finding):
            warnings.append(f"Incidental visual caption noted outside parser targets: {finding.get('evidenceText')}")
        elif isinstance(finding, Mapping) and _is_ambiguous_map_annotation_finding(finding, warning_text):
            warnings.append(f"Ambiguous rendered-map annotation noted outside parser targets: {finding.get('evidenceText')}")
        else:
            kept.append(finding)
    result["findings"] = kept
    if not kept and findings and result.get("passRecommendation") == "fail":
        result["passRecommendation"] = "pass_with_manual_review"


def _normalize_feedback_items(items: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return normalized
    for item in items:
        if not isinstance(item, dict):
            continue
        feedback = dict(item)
        if feedback.get("severity") not in ALLOWED_SEVERITIES:
            feedback["severity"] = "medium"
        feedback["component"] = _first_text(
            feedback.get("component"),
            feedback.get("parserComponent"),
            feedback.get("area"),
            fallback="runtime_review",
        )
        feedback["problem"] = _first_text(
            feedback.get("problem"),
            feedback.get("issue"),
            feedback.get("reason"),
            feedback.get("evidenceText"),
            feedback.get("summary"),
            fallback="Codex flagged parser output as untrustworthy.",
        )
        feedback["suggestedRule"] = _first_text(
            feedback.get("suggestedRule"),
            feedback.get("suggestion"),
            feedback.get("recommendation"),
            feedback.get("fix"),
            fallback="Review the source evidence and add or adjust a parser rule before retrying this document.",
        )
        normalized.append(feedback)
    return normalized


def _validate_findings(findings: Any) -> None:
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            raise ValueError(f"Finding {index + 1} must be a JSON object.")
        if finding.get("severity") not in ALLOWED_SEVERITIES:
            raise ValueError(f"Finding {index + 1} has invalid severity.")
        if finding.get("findingType") not in ALLOWED_FINDING_TYPES:
            raise ValueError(f"Finding {index + 1} has invalid findingType.")
        entity_type = finding.get("entityType")
        if entity_type is not None and entity_type not in ALLOWED_ENTITY_TYPES:
            raise ValueError(f"Finding {index + 1} has invalid entityType.")
        if not isinstance(finding.get("evidenceText"), str) or not finding["evidenceText"].strip():
            raise ValueError(f"Finding {index + 1} is missing evidenceText.")


def _validate_feedback(items: Any) -> None:
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Feedback item {index + 1} must be a JSON object.")
        if item.get("severity", "medium") not in ALLOWED_SEVERITIES:
            raise ValueError(f"Feedback item {index + 1} has invalid severity.")
        for key in ("component", "problem", "suggestedRule"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"Feedback item {index + 1} is missing {key}.")


def _load_page_rows(
    conn: Any,
    *,
    campaign_id: str | None,
    ingestion_run_id: str | None,
    source_document_id: str | None,
    include_reviewed: bool,
    limit: int,
    source_page_id: str | None = None,
) -> Sequence[Mapping[str, Any]]:
    reviewed_filter = "" if include_reviewed else """AND (existing_review_count = 0 OR (
      artifact ? 'ocrRegionSet' AND NOT EXISTS (
        SELECT 1 FROM extraction_artifacts done WHERE done.source_page_id=pages.source_page_id::uuid
        AND done.ingestion_run_id=pages.ingestion_run_id::uuid AND done.artifact_type='source_visual_workflow_v1'
      )))"""
    page_filter = "AND source_page_id = %s" if source_page_id else ""
    params: list[Any]
    if campaign_id:
        params = [DETERMINISTIC_PARSER_VERSION, campaign_id]
        if source_page_id:
            params.append(source_page_id)
        params.append(limit)
        query = f"""
            WITH pages AS (
              SELECT
                r.id::text AS ingestion_run_id,
                d.id::text AS source_document_id,
                p.id::text AS source_page_id,
                d.original_filename,
                d.media_type,
                d.storage_path,
                p.page_number,
                p.width,
                p.height,
                p.image_storage_path,
                p.text_content,
                p.artifact,
                COUNT(rr.id)::int AS existing_review_count
              FROM training_campaign_documents cd
              JOIN source_documents d ON d.id = cd.source_document_id
              JOIN ingestion_runs r ON r.id = cd.latest_ingestion_run_id
              JOIN source_pages p ON p.ingestion_run_id = r.id
              LEFT JOIN llm_runtime_reviews rr
                ON rr.ingestion_run_id = r.id
               AND rr.source_page_id = p.id
               AND rr.deterministic_parser_version = %s
               AND rr.status <> 'failed'
              WHERE cd.campaign_id = %s
              GROUP BY r.id, d.id, p.id
            )
            SELECT *
            FROM pages
            WHERE true {reviewed_filter} {page_filter}
            ORDER BY original_filename ASC, page_number ASC
            LIMIT %s
        """
    elif ingestion_run_id:
        params = [DETERMINISTIC_PARSER_VERSION, ingestion_run_id]
        if source_page_id:
            params.append(source_page_id)
        params.append(limit)
        query = f"""
            WITH pages AS (
              SELECT
                r.id::text AS ingestion_run_id,
                d.id::text AS source_document_id,
                p.id::text AS source_page_id,
                d.original_filename,
                d.media_type,
                d.storage_path,
                p.page_number,
                p.width,
                p.height,
                p.image_storage_path,
                p.text_content,
                p.artifact,
                COUNT(rr.id)::int AS existing_review_count
              FROM ingestion_runs r
              JOIN source_documents d ON d.id = r.source_document_id
              JOIN source_pages p ON p.ingestion_run_id = r.id
              LEFT JOIN llm_runtime_reviews rr
                ON rr.ingestion_run_id = r.id
               AND rr.source_page_id = p.id
               AND rr.deterministic_parser_version = %s
               AND rr.status <> 'failed'
              WHERE r.id = %s
              GROUP BY r.id, d.id, p.id
            )
            SELECT *
            FROM pages
            WHERE true {reviewed_filter} {page_filter}
            ORDER BY original_filename ASC, page_number ASC
            LIMIT %s
        """
    else:
        params = [source_document_id, DETERMINISTIC_PARSER_VERSION]
        if source_page_id:
            params.append(source_page_id)
        params.append(limit)
        query = f"""
            WITH latest_run AS (
              SELECT *
              FROM ingestion_runs
              WHERE source_document_id = %s
              ORDER BY created_at DESC
              LIMIT 1
            ),
            pages AS (
              SELECT
                r.id::text AS ingestion_run_id,
                d.id::text AS source_document_id,
                p.id::text AS source_page_id,
                d.original_filename,
                d.media_type,
                d.storage_path,
                p.page_number,
                p.width,
                p.height,
                p.image_storage_path,
                p.text_content,
                p.artifact,
                COUNT(rr.id)::int AS existing_review_count
              FROM latest_run r
              JOIN source_documents d ON d.id = r.source_document_id
              JOIN source_pages p ON p.ingestion_run_id = r.id
              LEFT JOIN llm_runtime_reviews rr
                ON rr.ingestion_run_id = r.id
               AND rr.source_page_id = p.id
               AND rr.deterministic_parser_version = %s
               AND rr.status <> 'failed'
              GROUP BY r.id, d.id, p.id
            )
            SELECT *
            FROM pages
            WHERE true {reviewed_filter} {page_filter}
            ORDER BY original_filename ASC, page_number ASC
            LIMIT %s
        """

    return conn.execute(query, params).fetchall()


def _load_candidates(conn: Any, ingestion_run_id: str, source_page_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
          id::text,
          entity_type::text,
          display_name,
          raw_payload,
          normalized_payload,
          source_citations,
          confidence::float
        FROM candidate_entities
        WHERE ingestion_run_id = %s
          AND source_page_id = %s
        ORDER BY created_at ASC, id ASC
        """,
        [ingestion_run_id, source_page_id],
    ).fetchall()
    return [dict(row) for row in rows]


def _load_job_for_review(conn: Any, record: Mapping[str, Any]) -> IngestionJob:
    row = conn.execute(
        """
        SELECT
          r.id::text AS run_id,
          d.id::text AS source_document_id,
          d.storage_path,
          d.media_type,
          d.original_filename
        FROM ingestion_runs r
        JOIN source_documents d ON d.id = r.source_document_id
        JOIN source_pages p ON p.ingestion_run_id = r.id
        WHERE r.id = %s
          AND d.id = %s
          AND p.id = %s
        """,
        [record["ingestionRunId"], record["sourceDocumentId"], record["sourcePageId"]],
    ).fetchone()
    if row is None:
        raise ValueError(
            "No ingestion run/page found for "
            f"{record['ingestionRunId']} / {record['sourceDocumentId']} / {record['sourcePageId']}."
        )
    return IngestionJob(
        run_id=str(row["run_id"]),
        source_document_id=str(row["source_document_id"]),
        storage_path=str(row["storage_path"]),
        media_type=str(row["media_type"]),
        original_filename=str(row["original_filename"]),
    )


def _count_candidates(conn: Any, ingestion_run_id: str, source_page_id: str) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*)::int AS count
        FROM candidate_entities
        WHERE ingestion_run_id = %s
          AND source_page_id = %s
        """,
        [ingestion_run_id, source_page_id],
    ).fetchone()
    return int(row["count"] if row else 0)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _load_json(path: str) -> Any:
    if path == "-":
        return json.load(sys.stdin)
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: str | None, payload: Any) -> None:
    encoded = json.dumps(_jsonable(payload), indent=2, sort_keys=True)
    if path:
        Path(path).write_text(encoded + "\n", encoding="utf-8")
    else:
        print(encoded)


def _database_url(value: str | None) -> str:
    database_url = value or os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required; fixed local database credentials are forbidden.")
    return database_url


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= minimum else default


def _codex_command() -> list[str]:
    raw = os.environ.get("CODEX_REVIEW_COMMAND") or os.environ.get("AUTO_PATCH_CODEX_COMMAND") or "codex"
    return shlex.split(raw) or ["codex"]


def _codex_model() -> str:
    origin = last_attempt_metadata()
    if not origin.get("model"):
        raise RuntimeError("Agent model must come from a pinned assignment")
    return str(origin["model"])


def _runtime_review_document_for_job(database_url: str, job: CodexJob) -> dict[str, str] | None:
    import psycopg
    from psycopg.rows import dict_row

    with workflow.connection(database_url, row_factory=dict_row) as conn:
        row = conn.execute(
            """
            SELECT
              r.id::text AS ingestion_run_id,
              d.id::text AS source_document_id,
              d.original_filename,
              d.storage_path,
              d.media_type
            FROM source_pages p
            JOIN ingestion_runs r ON r.id = p.ingestion_run_id
            JOIN source_documents d ON d.id = r.source_document_id
            WHERE p.id = %s
            LIMIT 1
            """,
            [job.resource_id],
        ).fetchone()
    return {str(key): str(value) for key, value in dict(row).items()} if row else None


def enqueue_post_adjudication_review(database_url: str, job: CodexJob, document: Mapping[str, str]) -> str | None:
    """Review final OCR candidates once; the second review cannot alter OCR evidence."""
    import psycopg
    from psycopg.types.json import Jsonb

    with workflow.connection(database_url) as conn:
        with conn.transaction():
            inserted = conn.execute(
                """INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json,available_at)
                   SELECT 'runtime_review','source_page',%s,%s,
                     (SELECT available_at-interval '1 second' FROM codex_jobs WHERE id=%s)
                   WHERE EXISTS (SELECT 1 FROM extraction_artifacts
                     WHERE ingestion_run_id=%s AND source_page_id=%s
                       AND artifact_type='ocr_adjudicated_page_v1')
                     AND NOT EXISTS (SELECT 1 FROM codex_jobs
                       WHERE workload='runtime_review' AND resource_type='source_page'
                         AND resource_id=%s AND input_json->>'postAdjudicationReview'='true')
                   ON CONFLICT DO NOTHING RETURNING id::text""",
                (job.resource_id, Jsonb({"ingestionRunId": document["ingestion_run_id"],
                   "sourceDocumentId": document["source_document_id"], "includeImage": True,
                   "postAdjudicationReview": True}), job.id, document["ingestion_run_id"],
                 job.resource_id, job.resource_id),
            ).fetchone()
    return str(inserted[0]) if inserted else None


def _extract_json_object_text(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("Codex runtime review response did not contain a JSON object.")
    return stripped[start : end + 1]


def _runtime_review_prompt(context: Mapping[str, Any]) -> str:
    return "\n".join(
        [
            "You are the source reviewer for a climbing guide ingestion campaign.",
            "The deterministic parser is untrusted. Parser confidence values are non-authoritative and must not be used as truth.",
            "Review every context against the source page text, page artifact, rendered table evidence, staged image path when present, and deterministic candidates.",
            "When reviewUnit is present, inspect exactly its selected source evidence and deterministicCandidates. The full page image, headings, pageCandidates and pageOverview hints supply shared context. Do not report another unit's existing candidate as missing. candidateAudit and mustReviewCandidateIds cover only this unit's deterministicCandidates; OCR actions cover only its selected ocrRegionSet regions. The controller requires every unit before this page can complete.",
            "When postAdjudicationReview is true, this is a read-only audit after OCR candidate extraction. Check every final candidate and every source route row. Return required ocrActions for schema coverage, but they will not be applied; report parser defects as source-grounded findings.",
            "When nativeLayoutText is present, compare every apparent route row, grade, description, first ascent and hazard wording with the staged page image. Native PDF text is evidence to verify visually, not an admitted transcript. Report omitted or altered source facts as findings and deterministicFeedback with exact source wording and page citation. Never recommend pass while a visible route row or safety warning is absent from candidates.",
            "For sourceRouteTableAudit, independently check each route row, grade, route kind, and complete columns against the candidates. Treat its issues as hints, not as agent findings. A source Type of Single with a roped Style is sport_route, not boulder_problem; Multipitch is multipitch_route. If a row, grade, kind, or source column is absent or altered, report a source-grounded finding and deterministicFeedback for the parser. Do not recommend pass while an issue remains. If issuesTruncated is true, use fail and state that this page needs a split review.",
            "For HTML route rows with a printed Opened by value other than '?' or '-', require that value in rawPayload.firstAscent. tableContext.sourceColumns alone does not supply a typed first ascent for the human proposal. Report each omission as normalization_error with expectedFact.firstAscent equal to the exact printed Opened by value and expectedFact.sourceText equal to that row's full text; also include its tableKey and renderedTableRowIndex.",
            "When a route page prints a clear sector heading or a PDF prints SECTOR n: NAME, require each route candidate from that page to preserve the sector as rawPayload.sectorName. For an omission, report normalization_error with a source-grounded expectedFact for the route row, expectedFact.sectorName set to the exact printed sector, and expectedFact.sourceContextText set to the exact heading line visible in page text or nativeLayoutText. Keep expectedFact.sourceText as the route's full source row. Use areaName or cragName only when the source explicitly establishes that parent; do not infer it from a URL slug.",
            "For a web sector page, sourceRouteTableAudit.pageSectorHeading is the captured h1, and routesMissingPageSectorName plus sectorNameSamples are hints to verify. The route's typed sectorName should preserve that h1. A table's Sub Sector cell is a distinct lower-level source fact retained in sourceColumns; do not substitute it for the page sector heading. For at least one verified missing sectorName, include expectedFact.sourceContextText equal to the exact h1 and expectedFact.sourceText equal to the exact route row, with tableKey and renderedTableRowIndex. Give a deterministicFeedback rule that applies to every route row on that sector page.",
            "Also check named climbing places, not only routes. A clearly printed area heading or sector heading/list entry should have an area or sector candidate with the exact source name and parent context when the source supplies it. For PDF pages, inspect SECTOR headings and the staged page image. For web pages, use the page text and artifact source title together; a URL slug alone is not proof of a place name or parent. Report each source-verified missing place as missing_candidate with entityType area or sector, deterministicFeedback component route_parser, and suggestedValue.expectedFact containing entityType, displayName and exact sourceText. The controller attaches provenance. Do not pass a page with a clearly named missing place. If the parent hierarchy is unclear, report that uncertainty and do not invent it.",
            "On a PDF cover, treat a visually verified climbing-area title as a place fact. If no area candidate preserves the complete printed place name, report missing_candidate with the exact nativeLayoutText title as expectedFact.sourceText and the exact printed area displayName. Check the staged image before asserting it. For each PDF SECTOR heading, also check whether the routes under that heading retain rawPayload.sectorName and report omissions with sourceContextText equal to the exact heading line.",
            "Check every area and sector candidate against a complete printed place name. A section label, truncated plural word, approach sentence, or descriptive paragraph is not a place name. Report unsupported place candidates as wrong_candidate with currentValue.expectedFact citing the exact parser sourceText; keep any distinct valid sector name in the same wording as a separate missing_candidate finding when source evidence supports it.",
            "Independently inspect every route candidate without a matching rendered source table row, including sourceRouteTableAudit.unmatchedRouteCandidates when provided. It may be a valid prose route, an altered duplicate of a table route, or a false route made from narrative text. Verify its complete printed name, grade, route type, and distinct source route context. A passing table-row audit does not justify extra parser claims. Report unsupported or duplicate claims as wrong_candidate or duplicate_candidate with a cited negative expectedFact. If unmatchedRouteCandidatesTruncated is true and you cannot inspect every remaining route candidate, fail and request a split review.",
            "Return the single review result object required by --output-schema, with no wrapper, prose or markdown.",
            "Rockingest supplies all page/document/run IDs, parser versions and provider provenance. Do not output them.",
            "Return every schema field explicitly. Use null for inapplicable optional facts. Supply your actual candidate audit and checklist; never claim checks you did not perform.",
            "Each finding must include severity, findingType, evidenceText, and entityType when the source identifies a route type. For a missing route, entityType is required and must be exactly boulder_problem, sport_route, or multipitch_route. Never use the generic value route. A boulder problem remains boulder_problem even when its grade resembles a roped-climbing grade.",
            "For each visually verified missing route, first search deterministicCandidates for the same entityType, displayName, and full cited source row. If one exists, the route is present: do not call it missing, and correct candidateAudit counts. Otherwise include findingType missing_candidate and suggestedValue.expectedFact with the exact route entityType, displayName, sourceText, and grade when printed. sourceText must be an exact full source row present in the page text, rendered table, or nativeLayoutText; never invent it. This typed fact lets the parser repair worker generate a regression fixture.",
            "For every candidate missing or altering a source-printed route description, first ascent, or EXPO warning, include a normalization_error finding with suggestedValue.expectedFact. Include exact entityType, displayName, sourceText and the exact printed description or firstAscent, or safetyWarnings ['EXPO']. Each asserted value must occur in the exact full sourceText row. Do the same for missing_candidate facts when these fields are printed. These field assertions are protected parser fixtures, not inferred summaries.",
            "For PDF route rows also preserve the printed route number as expectedFact.sourceLabel, CS as expectedFact.sitStart=true, and the exact printed star sequence as expectedFact.classification. Copy these only when verified against the source. A route number shared by merged image cells may use sourceSharedLabelVerified true when the staged page image proves it, even if the layout text omits it from one row. For a visually blank route-name cell, use displayName '?' and sourceNameState 'source_placeholder', sourceBlankNameVerified true only after checking the staged page image; keep its printed row number in sourceLabel. Never fill a blank source name from nearby text.",
            "Check every sourcePdfRouteLabelAudit.candidatesMissingSourceLabel against the staged PDF image. If a visible number belongs to that row, report normalization_error with expectedFact.sourceLabel, exact nativeLayoutText route-line sourceText, and sourceSharedLabelVerified true when the number cell spans multiple rows. If the image does not establish a label, report uncertainty and do not guess. Do not pass with a visually numbered route missing its typed sourceLabel.",
            "For each route candidate that the source does not support, report wrong_candidate and put currentValue.expectedFact with its exact entityType, displayName, sourceText, and grade when present. sourceText must be the exact cited source text of that current candidate. It normally contains the candidate name. If the parser invented a '?' route from a bare map or diagram label with no route row, keep the exact cited text without inserting '?', inspect the staged page image, and set sourceNonRouteAnnotationVerified true. This negative fixture makes false-positive parser claims repairable. Do not manufacture a source row to justify the claim.",
            "A wrong_candidate finding must put expectedFact directly under finding.currentValue: {\"findingType\":\"wrong_candidate\",\"currentValue\":{\"expectedFact\":{...}}}. Never nest currentValue inside suggestedValue; that loses the typed repair fact.",
            "For a route candidate that loses or alters any captured HTML table column, report normalization_error with suggestedValue.expectedFact.sourceColumns. Include the complete ordered array of {columnIndex, header, rawValue} copied from that exact immutable table row, plus entityType, displayName, exact full-row sourceText, and printed grade if any. Keep blank cell rawValue as an empty string. This is a parser regression fact; do not substitute narrative context_gap for a specific row or column mismatch.",
            "For each HTML route table finding, include expectedFact.tableKey and expectedFact.renderedTableRowIndex copied from the exact pageArtifact table and row. These two fields are mandatory when source rows have identical text, names or grades. Never infer a row identity from its route number alone.",
            "For a PDF route number spanning multiple rows, inspect its position in the staged image. Do not inherit the preceding row's number. If the shared number is unclear, omit sourceSharedLabelVerified and state the uncertainty.",
            "For a PDF row whose printed name cell is blank but whose candidate displayName is '?', inspect the staged image and preserve it as a real numbered route. In every finding about that row, including sectorName normalization errors, set expectedFact.sourceBlankNameVerified true, expectedFact.sourceNameState to source_placeholder, and expectedFact.sourceLabel to the exact printed row number. Keep expectedFact.sourceText as the unchanged nativeLayoutText row with its blank name cell. Do not confuse this with a diagram-only number.",
            "When an image shows a merged route-number cell but nativeLayoutText prints that number on a separate line, keep expectedFact.sourceText exactly as the nativeLayoutText route line without inserting the number. Put the visually verified number only in expectedFact.sourceLabel and set sourceSharedLabelVerified true. Never rewrite the source row to make a fixture pass.",
            "Each deterministicFeedback item must include severity, component, problem, and suggestedRule. When route rows are missing, include at least one item with component route_parser, an exact source row in evidenceText, and a rule to emit every source-grounded route row while retaining grades, descriptions, first ascents, and safety warnings.",
            "For every pageArtifact.ocrRegionSet region, return exactly one ocrActions item with action, regionId, cropSha256 and reason. Actions: retain, suppress, retry_with_recipe, select_hypothesis, ai_transcription, uncertain.",
            "retry_with_recipe requires exactly one of: deskew_gray_psm6, contrast_psm6, adaptive_psm6, sparse_psm11, label_psm7, rotate90_psm6, rotate270_psm6, table_rules_gray_psm6, table_rules_contrast_psm6, table_rules_adaptive_psm6. No region may be retried more than twice. select_hypothesis requires an existing hypothesisId.",
            "Use retry_with_recipe only when the selected context has ocrRetryAvailable true. Otherwise mark unresolved text uncertain or transcribe it from the staged image with source-grounded evidence.",
            "ai_transcription requires visually read text, its source-normalized boundingBox contained within the crop, and role text/table/topo_label/map_label/legend/coordinate_text/chart. Preserve every diacritic and never infer missing grades.",
            "For tableCoverageIssues, inspect every flagged immutable cell box. retain/select_hypothesis cannot finalize incomplete cell coverage. Use an allowlisted retry, explicit uncertain, or ai_transcription with role table and tableCells [{rowIndex,columnIndex,boundingBox,text,disposition:transcribed|blank|uncertain}]. Include every flagged cell and any visually corrected cell, preserve exact existing cell boxes, and set text to the complete table transcript obtained by joining corrected cells within rows and rows with newlines. Blank/uncertain cells have empty text; never merge adjacent table panels or turn the table into ordinary prose. Uncertain rows stay unresolved.",
            "Picture, unknown, map, legend, pictogram and chart pixels do not imply ordinary prose or new routes. Suppress dirty OCR and mark uncertain source readings explicitly.",
            "When visually present, also return visualReadings. Each has kind, regionId, cropSha256, boundingBox (source-normalized), sourceWording, optional explicitly printed subjectName, and data. Do not derive subjectName from a filename. All readings remain proposals. Omit visualReadings while any region is awaiting retry.",
            "visualReadings kinds/data: topo_labels or map_labels {labels:[{text,boundingBox,alternatives:[]}]}; legend {symbols:[{shape,colours:[],label,meaning,category,state:active|inactive|unknown,truthValue?:true|false|unknown,unit?,scale?:{min,max,direction}}],section?}; pictogram {criterion,observedState:active|inactive|absent|unknown,shape,colours:[]}; rating {criterion,filled:[0..1 fractions including empty symbols],direction:higher_is_more|higher_is_less|nominal,declaredScale}; chart {title,scope,horizontalAxis,verticalAxis,unit,categories:[{category,value,basis:explicit|estimated,uncertainty}],statedTotal?,gradeSystem?}; attribute {attribute:walking_duration|aspect|elevation|rock|landing|facilities|access|hazard|other,value,unit?,startingPoint?}.",
            "Unknown legend meanings must literally remain unknown; absent pictograms never mean false. Preserve partial/empty stars, publisher-specific rating criteria/scales, exact versus estimated chart values (estimates need nonzero uncertainty), contradictory totals, source units and duration start points. Chart totals never create routes. Never include target IDs, stamps or acceptance decisions.",
            "Use passRecommendation pass only when every parser claim on the page is source-grounded and no parser change is needed.",
            "Source-authored placeholder names such as '?' are acceptable when the parser preserves sourceNameState=source_placeholder and the source citation/table row supports the placeholder.",
            "Inspect the image supplied through --image before setting checklist.checkedPageImage true. codexImagePath identifies that same staged image. Do not output an imagePathReviewed field.",
            "Set checklist.checkedPageImage to true only after inspecting the staged image; otherwise set it to false. This exact key controls whether visually verified PDF facts can enter protected parser fixtures.",
            "Do not fail or require manual review solely because the original imageStoragePath is outside the Codex sandbox when codexImagePath is readable.",
            "Do not create findings for cover-photo captions, photo credits, ambiguous map/approach annotations, or incidental route-style text that is not part of a route table/list/sector list or promoted candidate; record that as a warning. If it does not affect any required extracted fact and every required check is complete, it alone does not prevent pass.",
            "If the page has parser mistakes, add findings and deterministicFeedback with concrete evidenceText and suggestedRule.",
            "If evidence affecting an extracted fact is ambiguous, include an explicit source-bound finding and use pass_with_manual_review or fail. Every negative recommendation must identify at least one actual finding.",
            "",
            "Context JSON:",
            json.dumps(_jsonable(context), ensure_ascii=False, separators=(",", ":")),
        ]
    )


def _stage_runtime_review_images(context: Mapping[str, Any], workspace: Path) -> dict[str, Any]:
    staged_context = dict(context)
    raw_contexts = context.get("contexts")
    if not isinstance(raw_contexts, list):
        return staged_context

    image_dir = workspace / "rendered-page-images"
    if len(raw_contexts) > 20:
        raise ValueError("Runtime review exceeds the 20-image staging bound")
    staged_bytes = 0
    staged_items: list[Any] = []
    for index, item in enumerate(raw_contexts, start=1):
        if not isinstance(item, Mapping):
            staged_items.append(item)
            continue
        staged_item = dict(item)
        image_path = item.get("imageStoragePath")
        if isinstance(image_path, str) and image_path.strip():
            source = Path(image_path)
            try:
                raw_storage_root = os.environ.get("STORAGE_DIR")
                if not raw_storage_root:
                    raise RuntimeError("STORAGE_DIR is required to stage Codex evidence")
                image_dir.mkdir(parents=True, exist_ok=True)
                suffix = source.suffix if source.suffix else ".png"
                page_number = _context_page_number(item) or index
                document_key = re.sub(r"[^A-Za-z0-9_-]", "_", str(item.get("sourceDocumentId") or f"document-{index}"))[:100]
                page_key = re.sub(r"[^A-Za-z0-9_-]", "_", str(item.get("sourcePageId") or index))[:100]
                target = image_dir / f"{document_key}-page-{page_number:04d}-{page_key}{suffix}"
                staged_bytes += source.stat().st_size
                if source.stat().st_size > 64 * 1024 * 1024 or staged_bytes > 128 * 1024 * 1024:
                    raise ValueError("Runtime review image bytes exceed bounded staging capacity")
                copy_storage_file_into_workspace(Path(raw_storage_root), source, target)
                staged_item["codexImagePath"] = str(target)
                staged_item["imageReadableByCodex"] = True
                staged_item["imageAccessInstructions"] = (
                    "Inspect codexImagePath directly; it is a staged copy of imageStoragePath inside the Codex working directory."
                )
            except (OSError, RuntimeError) as error:
                staged_item["imageReadableByCodex"] = False
                staged_item["imageAccessError"] = f"imageStoragePath was rejected before Codex review: {error}"
        staged_items.append(staged_item)

    staged_context["contexts"] = staged_items
    return staged_context


def _run_codex_exec(prompt: str, *, timeout_seconds: int, cwd: Path | None = None) -> str:
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for Codex runtime review")
    run_id = str(uuid4())
    with heavy_job_lease(database_url, workload="runtime_review", run_id=run_id) as acquired:
        if not acquired:
            raise RuntimeError("Runtime review deferred by the global heavy-job gate")
        return _run_codex_exec_locked(
            prompt,
            timeout_seconds=timeout_seconds,
            cwd=cwd,
            run_id=run_id,
        )


def _run_codex_exec_locked(
    prompt: str,
    *,
    timeout_seconds: int,
    cwd: Path | None,
    run_id: str,
    output_schema: Path | None = None,
    images: tuple[Path, ...] = (),
    task: str = "runtime_review",
) -> str:
    schema = json.loads(output_schema.read_text()) if output_schema else None
    return execute_agent(os.environ["DATABASE_URL"], AgentRequest(task=task, prompt=prompt,
        job_id=run_id, cwd=cwd or Path.cwd(), timeout_seconds=timeout_seconds,
        images=images, output_schema=schema),
        _run_openai_subscription_exec_locked).text


def _run_openai_subscription_exec_locked(
    prompt: str, *, timeout_seconds: int, cwd: Path | None, run_id: str,
    model_override: str, reasoning_effort: str | None = None,
    output_schema: Path | None = None, images: tuple[Path, ...] = (),
    credential_file: str,
) -> str:
    cwd = cwd or Path.cwd()
    command = _codex_command()
    model = model_override
    child = codex_child_process_config()
    with disposable_codex_directory(prefix="codex-runtime-review-") as isolated_root:
        isolated_root.chmod(0o711)
        runtime_root = isolated_root / "runtime"
        child_environment = stage_codex_home(child, runtime_root, canonical_auth_path=Path(credential_file))
        output_path = create_child_handoff_file(isolated_root, child)
        args = codex_review_exec_args(
            command,
            cwd=cwd,
            output_path=output_path,
            codex_home=Path(child_environment["CODEX_HOME"]),
            model=model,
            reasoning_effort=reasoning_effort,
            output_schema=output_schema,
            images=images,
            canonical_auth_path=Path(credential_file),
        )
        process: subprocess.Popen[str] | None = None
        try:
            popen_kwargs = codex_popen_kwargs(child)
            popen_kwargs["env"] = child_environment
            process = subprocess.Popen(
                args,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
                **popen_kwargs,
            )
            try:
                from .agent_runtime import bounded_communicate
                stdout, stderr = bounded_communicate(process, prompt, timeout_seconds)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
                stdout, stderr = '', ''
                details = stderr or stdout or f"codex exec timed out after {timeout_seconds}s"
                if len(details) > 4000:
                    details = "[truncated]\n" + details[-4000:]
                raise RuntimeError(f"codex exec timed out after {timeout_seconds}s\n{details}")
        finally:
            try:
                if process is not None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=10)
            finally:
                # Run only after Codex exits, so its own bwrap/unshare setup is
                # not interrupted. The service has a private PID namespace and
                # one dedicated child UID, making this a complete survivor sweep.
                require_child_uid_reaped(child)
                synchronize_refreshed_codex_auth(child_environment, child)
                if process is not None:
                    for stream in (getattr(process,'stdin',None),getattr(process,'stdout',None),getattr(process,'stderr',None)):
                        if stream is not None and not stream.closed:stream.close()
        assert process is not None
        returncode = process.returncode if process.returncode is not None else 0
        if returncode != 0:
            from .agent_runtime import subscription_failure
            raise subscription_failure(stdout,stderr)
        text = (
            read_child_handoff_file(output_path, child).decode("utf-8", errors="replace")
            if output_path.stat().st_size > 0
            else stdout
        )
        if not text.strip():
            raise ReviewResponseError("Codex runtime review returned an empty response.")
        return text.strip()


def _runtime_review_document_job(document: Mapping[str, str]) -> IngestionJob:
    return IngestionJob(
        run_id=str(document["ingestion_run_id"]),
        source_document_id=str(document["source_document_id"]),
        storage_path=str(document.get("storage_path") or ""),
        media_type=str(document.get("media_type") or "application/pdf"),
        original_filename=str(document.get("original_filename") or "document"),
    )


def _context_page_number(review_context: Mapping[str, Any]) -> int | None:
    value = review_context.get("pageNumber")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _context_source_page_id(review_context: Mapping[str, Any]) -> str | None:
    value = review_context.get("sourcePageId")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _review_contexts_for_events(context: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    contexts = context.get("contexts")
    return [item for item in contexts if isinstance(item, Mapping)] if isinstance(contexts, list) else []


def _normalize_auto_review_records(payload: Any, review_contexts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if len(review_contexts) != 1:
        raise ReviewResponseError("Automatic review requires exactly one selected page")
    context = dict(review_contexts[0])
    result = validate_response(payload, context)
    return [{"ingestionRunId": context["ingestionRunId"],
             "sourceDocumentId": context["sourceDocumentId"],
             "sourcePageId": context["sourcePageId"],
             "deterministicParserVersion": DETERMINISTIC_PARSER_VERSION,
             "deterministicCandidateCount": context["deterministicCandidateCount"],
             "result": result}]


def _manual_review_fallback_for_unbound_findings(
    payload: Any,
    review_context: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """Retain a completed inspection without admitting unbound model facts.

    This is used only after the model's single correction attempt also returns
    findings whose claimed facts cannot be matched to the immutable page. The
    controller discards every model finding and sends every deterministic
    candidate through the normal downstream review path.
    """
    result = validate_response(payload, dict(review_context))
    discarded = len(result.get("findings", []))
    candidates = [item for item in review_context.get("deterministicCandidates", [])
                  if isinstance(item, Mapping) and isinstance(item.get("id"), str)]
    candidate_count = int(review_context.get("deterministicCandidateCount", len(candidates)))
    source_text = str(review_context.get("text") or "")
    evidence_text = next((line.strip() for line in source_text.splitlines() if line.strip()),
                         "The retained source-page image requires manual fact review.")[:4000]
    warnings = list(result.get("warnings", []))
    warnings.append(
        "Discarded reviewer findings that were not bound to exact immutable source evidence; "
        "all extracted candidates remain flagged for downstream review."
    )
    result.update({
        "summary": {"overallAssessment":
                    "The source page was inspected, but its proposed reviewer findings were not source-bound."},
        "findings": [{
            "severity": "medium",
            "findingType": "context_gap",
            "entityType": None,
            "evidenceText": evidence_text,
            "currentValue": None,
            "suggestedValue": None,
            "reason": "Reviewer claims without an exact immutable source binding were discarded.",
        }],
        "deterministicFeedback": [],
        "warnings": warnings,
        "passRecommendation": "pass_with_manual_review",
        "candidateAudit": {
            "reviewedCandidateCount": candidate_count,
            "acceptedCandidateCount": 0,
            "suspectCandidateCount": candidate_count,
            "rejectedCandidateCount": 0,
            "deterministicCandidateCount": candidate_count,
        },
        "mustReviewCandidateIds": [str(item["id"]) for item in candidates],
        "confidence": 0.0,
    })
    return [{
        "ingestionRunId": review_context["ingestionRunId"],
        "sourceDocumentId": review_context["sourceDocumentId"],
        "sourcePageId": review_context["sourcePageId"],
        "deterministicParserVersion": DETERMINISTIC_PARSER_VERSION,
        "deterministicCandidateCount": candidate_count,
        "result": result,
    }], discarded


def _coerce_auto_review_records(
    review_records: Sequence[dict[str, Any]],
    review_contexts: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    if len(review_records) != len(review_contexts) or not review_records:
        raise ReviewResponseError("The model did not return every selected page review")
    contexts = {str(context["sourcePageId"]): context for context in review_contexts}
    seen: set[str] = set()
    rebound = 0
    for record in review_records:
        page_id = str(record.get("sourcePageId") or "")
        if page_id not in contexts or page_id in seen:
            raise ReviewResponseError("The model returned an unselected or duplicate page review")
        seen.add(page_id)
        context = contexts[page_id]
        for key in ("ingestionRunId", "sourceDocumentId"):
            record[key] = context.get(key, record.get(key))
        record["deterministicParserVersion"] = DETERMINISTIC_PARSER_VERSION
        record["deterministicCandidateCount"] = context.get("deterministicCandidateCount", 0)
        result = record["result"]
        rebound += _bind_review_facts_with_exact_source_text(result, context, page_id)
        _assert_review_fact_bindings(result, page_id, DETERMINISTIC_PARSER_VERSION)
        _assert_review_fact_consistency(result, context)
        from .ocr_regions import apply_action, validate_action
        from .visual_observations import validate_visual_reading, validate_visual_reading_binding
        region_set = (context.get("pageArtifact") or {}).get("ocrRegionSet") or {}
        regions = {region["regionId"]: region for region in region_set.get("regions", [])}
        actions = result.get("ocrActions", [])
        if len(actions) > 256 or len(actions) != len(regions):
            raise ReviewResponseError("Every source region requires one explicit OCR action")
        action_ids: set[str] = set()
        adjudicated_regions = []
        for action_index, action in enumerate(actions):
            try:
                validate_action(action)
                region = regions[action["regionId"]]
                if action["regionId"] in action_ids:
                    raise ValueError("Duplicate OCR action")
                action_ids.add(action["regionId"])
                if action["action"] == "retry_with_recipe" and context.get("ocrRetryAvailable") is False:
                    raise ValueError("OCR retry is unavailable; inspect the image and return an explicit assessment")
                prior_action = region.get("adjudication") or {}
                if action["action"] == "retry_with_recipe" and prior_action.get("action") == "retry_with_recipe" and prior_action.get("recipe") == action.get("recipe"):
                    raise ValueError("The same OCR retry recipe has already failed")
                adjudicated_regions.append(apply_action(region, action, runtime_review_id="source-binding-preflight",
                             previous_retry_count=int(region.get("retryCount", 0))))
            except (KeyError, TypeError, ValueError) as error:
                detail = str(error).splitlines()[0][:180] if isinstance(error, ValueError) else 'Unknown or malformed source region'
                raise ReviewResponseError('Invalid OCR action or source region binding: '+detail,
                    rule='ocr_source_binding',field_path=f'ocrActions[{action_index}]') from error
        readings = result.get("visualReadings", [])
        if len(readings) > 250:
            raise ReviewResponseError("Visual reading count exceeds the source feature bound")
        if readings and any(action["action"] == "retry_with_recipe" for action in actions):
            raise ReviewResponseError("Visual interpretation must wait for final OCR adjudication",
                rule='visual_source_binding',field_path='visualReadings')
        for reading_index, reading in enumerate(readings):
            try:
                validate_visual_reading(reading)
                # The atomic importer applies these validated actions before
                # binding visual readings. A final decision must replace the
                # previous retry marker in preflight too; the immutable crop
                # and its bounds remain the original source evidence.
                validate_visual_reading_binding(reading, {"regions": adjudicated_regions})
            except (KeyError, TypeError, ValueError) as error:
                detail = str(error).splitlines()[0][:180] if isinstance(error, ValueError) else 'Unknown or malformed source region'
                raise ReviewResponseError('Invalid visual reading or immutable crop binding: '+detail,
                    rule='visual_source_binding',field_path=f'visualReadings[{reading_index}]') from error
        # Manual imports retain their compatibility adapter. Automatic imports
        # reach it only after all model-owned fields have passed strict checks.
        record["result"] = normalize_review_result(record)
    return list(review_records), {"synthesizedReviewCount": 0, "unexpectedReviewCount": 0,
        "duplicateReviewCount": 0, "synthesizedOcrActionCount": 0, "reboundFactCount": rebound}


def _write_runtime_review_campaign_event(
    db: Database,
    *,
    job: IngestionJob,
    review_context: Mapping[str, Any],
    event_type: str,
    status: str,
    message: str,
    payload: Mapping[str, Any] | None = None,
) -> None:
    page_number = _context_page_number(review_context)
    source_page_id = _context_source_page_id(review_context)
    event_payload = {
        "pageNumber": page_number,
        "provider": _review_origin()[0],
        "model": _review_origin()[1],
        "promptVersion": CODEX_REVIEW_PROMPT_VERSION,
        "deterministicCandidateCount": review_context.get("deterministicCandidateCount"),
        "existingReviewCount": review_context.get("existingReviewCount"),
        **dict(payload or {}),
    }
    db.write_campaign_event(
        job=job,
        source_page_id=source_page_id,
        event_type=event_type,
        phase="runtime_review",
        status=status,
        message=message,
        payload=event_payload,
    )



def runtime_review_preflight() -> None:
    child = codex_child_process_config()
    if not shutil.which("bwrap"):
        raise RuntimeError("Review runtime executable is unavailable")
    with disposable_codex_directory(prefix="codex-review-preflight-") as workspace:
        workspace.chmod(0o711)
        probe = workspace / "probe"
        probe.write_text("ready", encoding="ascii")
        probe.chmod(0o444)
        process = subprocess.run(["bwrap", "--unshare-all", "--die-with-parent",
            "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--ro-bind", str(workspace), "/tmp/evidence",
            "--", "/bin/sh", "-c", 'test "$(cat "$1")" = ready && test -w /tmp', "preflight", "/tmp/evidence/probe"],
            timeout=15, capture_output=True, **codex_popen_kwargs(child))
        if process.returncode:
            raise RuntimeError("Review runtime sandbox preflight failed")

def auto_review_once(
    database_url: str,
    *,
    timeout_seconds: int,
    mode: ReviewMode = "all_pages",
    source_document_id: str | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    deadline = _native_review_deadline() if deadline is None else deadline
    # Provider-specific preflight belongs to the selected adapter. Native API
    # connections do not require the OpenAI subscription executable/sandbox.
    pending_id = next_job_id(database_url, "runtime_review", source_document_id=source_document_id)
    if not pending_id:
        return {"action": "idle"}
    with heavy_job_lease(database_url, workload="runtime_review", run_id=pending_id) as acquired:
        if not acquired:
            record_host_pressure_pause(database_url, "runtime_review")
            return {"action": "lease_busy"}
        queue_job = claim_job(database_url, "runtime_review", source_document_id=source_document_id)
        if queue_job is None:
            return {"action": "idle"}
        try:
            automatic_retry = queue_job.input_payload.get("automaticTimeoutRetry")
            retry_number = automatic_retry if type(automatic_retry) is int and 0 <= automatic_retry <= 3 else 0
            review_timeout_seconds = automatic_review_timeout_seconds(timeout_seconds, automatic_retry)
            document = _runtime_review_document_for_job(database_url, queue_job)
            if not document:
                error = RuntimeError("queued runtime-review source page is unavailable")
                fail_job(database_url, queue_job, error)
                return {"action": "failed", "jobId": queue_job.id, "errorCode": sanitized_error_code(error)}

            try:
                input_sha256 = review_input_sha256(database_url, queue_job.resource_id, job_id=queue_job.id)
                context = export_review_contexts(
                    database_url,
                    ingestion_run_id=document["ingestion_run_id"],
                    source_page_id=queue_job.resource_id,
                    limit=1,
                    mode=mode,
                    include_reviewed=True,
                )
                if review_input_sha256(database_url, queue_job.resource_id) != input_sha256:
                    raise RuntimeError("Review runtime evidence changed during context preparation")
            except Exception as error:
                code = sanitized_error_code(error)
                diagnostic = {"stage": "prepare_context", "exceptionType": type(error).__name__}
                if isinstance(getattr(error, "sqlstate", None), str):
                    diagnostic["sqlstate"] = error.sqlstate
                if code in {"codex_runtime_unavailable", "host_pressure"} or is_waiting_error(error):
                    defer_job_for_runtime(database_url, queue_job, code)
                    action = "runtime_unavailable"
                else:
                    fail_job(database_url, queue_job, error, details={"diagnostic": diagnostic})
                    action = "failed"
                return {"action": action, "jobId": queue_job.id, "errorCode": code, "diagnostic": diagnostic}
            context.pop("instructions", None)
            context["postAdjudicationReview"] = bool(queue_job.input_payload.get("postAdjudicationReview"))
            context["contexts"] = [
                item for item in context["contexts"]
                if isinstance(item, Mapping) and str(item.get("sourcePageId")) == queue_job.resource_id
            ]
            if not context["contexts"]:
                error = ReviewResponseError("The selected source page context is unavailable")
                fail_job(database_url, queue_job, error)
                return {"action": "failed", "jobId": queue_job.id, "errorCode": sanitized_error_code(error)}

            db = Database(database_url)
            ingestion_job = _runtime_review_document_job(document)
            review_contexts = _review_contexts_for_events(context)
            if deadline is not None:
                review_timeout_seconds = min(review_timeout_seconds, max(0, int(deadline - time.monotonic())))
            for review_context in review_contexts:
                page_number = _context_page_number(review_context)
                page_label = f"page {page_number}" if page_number else "page"
                _write_runtime_review_campaign_event(
                    db,
                    job=ingestion_job,
                    review_context=review_context,
                    event_type="runtime_review_started",
                    status="processing",
                    message=f"Source verification started for {page_label}.",
                    payload={"mode": mode, "codexJobId": queue_job.id,
                        "automaticTimeoutRetry": retry_number, "timeoutSeconds": review_timeout_seconds},
                )

            stage = "select_review_unit"
            response_length = 0
            unit_manifest = None
            selected_unit = None
            try:
                from . import review_units
                full_page_context = context["contexts"][0]
                units = review_units.partition(full_page_context,
                    post_adjudication=bool(queue_job.input_payload.get("postAdjudicationReview")))
                unit_receipts = {}
                if len(units) > 1:
                    unit_manifest = review_units.manifest_digest(units, input_sha256)
                    unit_receipts = review_units.load_receipts(database_url, queue_job.resource_id, input_sha256, unit_manifest)
                    selected_unit = next((unit for unit in units if unit['reviewUnit']['id'] not in unit_receipts), None)
                    if selected_unit is not None:
                        review_units.select_unit(database_url, queue_job.id, selected_unit['reviewUnit'], unit_manifest, len(unit_receipts))
                        context = {**context, 'contexts': [selected_unit]}
                review_contexts = _review_contexts_for_events(context)
                stage = "stage_context"
                if unit_manifest and selected_unit is None:
                    review_records, context_sha256 = review_units.aggregate(units, unit_receipts, full_page_context)
                    record_stats = {}
                else:
                    _remaining_review_timeout(review_timeout_seconds, deadline)
                    with disposable_codex_directory(prefix="codex-runtime-review-workspace-") as workspace:
                        staged_context = _stage_runtime_review_images(context, workspace)
                        if any(not item.get("imageReadableByCodex") for item in staged_context["contexts"]):
                            raise ReviewResponseError("The immutable source page image could not be staged")
                        schema_path = workspace / "review-response.schema.json"
                        schema_path.write_text(json.dumps(response_schema()), encoding="utf-8")
                        schema_path.chmod(0o444)
                        image_digests = []
                        for item in staged_context["contexts"]:
                            with Path(item["codexImagePath"]).open("rb") as image_file:
                                image_digests.append(hashlib.file_digest(image_file, "sha256").hexdigest())
                        context_sha256 = hashlib.sha256(json.dumps({"context": context, "images": image_digests},
                            sort_keys=True, default=_jsonable).encode()).hexdigest()
                        prepare_codex_workspace(workspace, codex_child_process_config(), writable=False)
                        images = tuple(Path(item["codexImagePath"]) for item in staged_context["contexts"])
                        prompt = _runtime_review_prompt(staged_context)
                        prompt += recovery_prompt(queue_job.input_payload.get('reviewRecovery'),
                            input_sha256=input_sha256, unit_manifest=unit_manifest,
                            unit_id=selected_unit['reviewUnit']['id'] if selected_unit else None)
                        if queue_job.input_payload.get('fixtureEvidenceRefresh'):
                            prompt += "\nRepair evidence refresh: missing-candidate feedback needs a structured expectedFact with entityType, displayName, sourcePageId, exact sourceText and extractionVersion. Inspect the source; do not infer facts from previous feedback prose or invent an expectation."
                        base_prompt = prompt
                        for attempt in range(2):
                            try:
                                stage = "codex_exec"
                                call_timeout_seconds = _remaining_review_timeout(review_timeout_seconds, deadline)
                                start_review_model_call(database_url, queue_job.id)
                                response_text = _run_codex_exec_locked(prompt,
                                    timeout_seconds=call_timeout_seconds, cwd=workspace, run_id=queue_job.id,
                                    output_schema=schema_path, images=images)
                                finish_review_model_call(database_url, queue_job.id)
                                response_length = len(response_text)
                                stage = "parse_response"
                                payload = json.loads(response_text)
                                stage = "validate_review"
                                review_records = _normalize_auto_review_records(payload, review_contexts)
                                review_records, record_stats = _coerce_auto_review_records(review_records, review_contexts)
                                break
                            except (json.JSONDecodeError, ReviewResponseError, InvalidReviewFactError) as error:
                                if attempt:
                                    if isinstance(error, UnboundReviewFactError):
                                        review_records, discarded = _manual_review_fallback_for_unbound_findings(
                                            payload, review_contexts[0]
                                        )
                                        review_records, record_stats = _coerce_auto_review_records(
                                            review_records, review_contexts
                                        )
                                        record_stats["discardedUnboundFindingCount"] = discarded
                                        break
                                    if isinstance(error, json.JSONDecodeError):
                                        raise ReviewResponseError("The reviewer returned malformed JSON twice") from error
                                    raise
                                # One focused correction per job, including both schema
                                # and source-fact errors. Never three calls in one job.
                                correction = "Malformed JSON" if isinstance(error, json.JSONDecodeError) else str(error)
                                prompt = base_prompt + "\nCorrection required: " + correction
                                prompt += "\nReinspect the same source. Return the complete object required by the output schema."
                    if unit_manifest:
                        review_units.save_receipt(database_url, queue_job, input_sha256=input_sha256,
                            manifest=unit_manifest, unit_id=selected_unit['reviewUnit']['id'],
                            record=review_records[0], context_sha256=context_sha256)
                        unit_receipts = review_units.load_receipts(database_url, queue_job.resource_id, input_sha256, unit_manifest)
                        if len(unit_receipts) < len(units):
                            review_units.yield_job(database_url, queue_job, completed=len(unit_receipts), total=len(units))
                            return {'action':'review_unit_completed','jobId':queue_job.id,
                                    'completedUnits':len(unit_receipts),'totalUnits':len(units)}
                        review_records, context_sha256 = review_units.aggregate(units, unit_receipts, full_page_context)
                if unit_manifest:
                    review_contexts = [full_page_context]
                    review_records, record_stats = _coerce_auto_review_records(review_records, review_contexts)
                if review_input_sha256(database_url, queue_job.resource_id) != input_sha256:
                    raise ReviewResponseError('Review evidence changed before page completion')
                with workflow.output_transaction(database_url,queue_job.workflow_claim):
                    stage = "import_review"
                    review_ids = import_reviews(database_url, {"reviews": review_records},
                        review_only=bool(queue_job.input_payload.get("postAdjudicationReview")))
                    if len(review_ids) != 1:
                        raise ReviewResponseError("Native import did not return exactly one review")
                    stage = "record_completion"
                    succeed_job(database_url, queue_job, details={"reviewCount": len(review_ids)},
                        review_receipt={"reviewId": review_ids[0], "inputSha256": input_sha256,
                            "contextSha256": context_sha256, "parserVersion": DETERMINISTIC_PARSER_VERSION},
                        successor=(lambda: enqueue_post_adjudication_review(database_url,queue_job,document))
                            if not queue_job.input_payload.get("postAdjudicationReview") else None)
            except Exception as error:
                code = sanitized_error_code(error)
                diagnostic: dict[str, Any] = {
                    "stage": stage,
                    "exceptionType": type(error).__name__,
                    "inputSha256": input_sha256,
                    "attempt": retry_number,
                    "remainingSeconds": max(0, int(deadline - time.monotonic())) if deadline is not None else None,
                }
                if unit_manifest:
                    diagnostic["unitManifest"] = unit_manifest
                if selected_unit:
                    diagnostic["unitId"] = selected_unit["reviewUnit"]["id"]
                    diagnostic["unitOrdinal"] = selected_unit["reviewUnit"]["ordinal"]
                    diagnostic["totalUnits"] = selected_unit["reviewUnit"]["total"]
                if isinstance(error, (ReviewResponseError, InvalidReviewFactError)):
                    diagnostic["rule"] = getattr(error, "rule", "source_fact_contract")
                    diagnostic["fieldPath"] = getattr(error, "field_path", None)
                    diagnostic["detail"] = str(error).splitlines()[0][:300]
                if stage in {"codex_exec", "retry_malformed_response"}:
                    diagnostic["startupFlags"] = _codex_exec_failure_flags(error)
                if response_length:
                    diagnostic["responseLength"] = response_length
                if isinstance(error, json.JSONDecodeError):
                    diagnostic["jsonLine"] = error.lineno
                    diagnostic["jsonColumn"] = error.colno
                if isinstance(getattr(error, "sqlstate", None), str):
                    diagnostic["sqlstate"] = error.sqlstate
                if stage == "import_review":
                    # Import errors concern bounded review data, not the Codex
                    # subprocess. Keep the first line so an invalid OCR action or
                    # database enum can be diagnosed without replaying the agent.
                    diagnostic["detail"] = str(error).splitlines()[0][:300]
                if code == "subscription_rate_limited":
                    retry_at = rate_limit_job(database_url, queue_job, error)
                    action = "rate_limited"
                elif code in {"codex_runtime_unavailable", "host_pressure"} or is_waiting_error(error):
                    retry_at = defer_job_for_runtime(database_url, queue_job, code, refund_model_call=stage=="codex_exec")
                    action = "runtime_unavailable"
                elif code == "codex_auth_unavailable":
                    retry_at = defer_job_for_auth(database_url, queue_job, error)
                    record_readiness(database_url, ready=False, error_code=code)
                    action = "auth_degraded"
                else:
                    fail_job(database_url, queue_job, error, details={"diagnostic": diagnostic})
                    retry_at = None
                    action = "failed"
                for review_context in review_contexts:
                    _write_runtime_review_campaign_event(
                        db,
                        job=ingestion_job,
                        review_context=review_context,
                        event_type="runtime_review_failed",
                        status=action,
                        message="Source verification did not complete.",
                        payload={"mode": mode, "errorCode": code, "codexJobId": queue_job.id, "diagnostic": diagnostic},
                    )
                return {
                    "action": action,
                    "jobId": queue_job.id,
                    "errorCode": code,
                    "diagnostic": diagnostic,
                    "nextRetryAt": retry_at.isoformat() if retry_at else None,
                }

            contexts_by_page_id = {
                str(review_context["sourcePageId"]): review_context
                for review_context in review_contexts
                if isinstance(review_context.get("sourcePageId"), str)
            }
            for index, record in enumerate(review_records):
                source_page_id = str(record["sourcePageId"])
                review_context = contexts_by_page_id.get(source_page_id, record)
                result = normalize_review_result(record)
                _write_runtime_review_campaign_event(
                    db,
                    job=ingestion_job,
                    review_context=review_context,
                    event_type="runtime_review_waiting_for_ocr" if any(a.get("action") == "retry_with_recipe" for a in result.get("ocrActions", [])) else "runtime_review_completed",
                    status="awaiting_ocr" if any(a.get("action") == "retry_with_recipe" for a in result.get("ocrActions", [])) else str(result.get("passRecommendation", "completed")),
                    message="Targeted OCR must complete before candidate review." if any(a.get("action") == "retry_with_recipe" for a in result.get("ocrActions", [])) else "Source verification completed.",
                    payload={
                        "mode": mode,
                        "codexJobId": queue_job.id,
                        "reviewId": review_ids[index] if index < len(review_ids) else None,
                        "findingCount": len(result.get("findings", [])) if isinstance(result.get("findings"), list) else 0,
                        "feedbackCount": len(result.get("deterministicFeedback", [])) if isinstance(result.get("deterministicFeedback"), list) else 0,
                        "confidence": result.get("confidence"),
                    },
                )
            return {
                "action": "reviewed_pages",
                "jobId": queue_job.id,
                "contextCount": len(context["contexts"]),
                "importedReviewIds": review_ids,
                **record_stats,
                "count": len(review_ids),
            }
        finally:
            from .codex_jobs import release_job
            release_job(queue_job)


def auto_review_loop(
    database_url: str,
    *,
    poll_interval_seconds: int,
    timeout_seconds: int,
    run_once: bool,
    mode: ReviewMode,
    source_document_id: str | None = None,
) -> None:
    from .worker_result import emit_result
    deadline = _native_review_deadline() if run_once else None
    batch_started = time.monotonic()
    completed_items = 0
    while True:
        # Fast responses should use the existing two-minute turn. The finite
        # item bound still guards a zero-cost loop; provider waits and failures
        # below return the slot immediately.
        if deadline is not None and completed_items and (completed_items >= 128 or
                time.monotonic() - batch_started >= 120 or deadline - time.monotonic() < 60):
            emit_result('progressed', 'review_quantum_checkpoint', None)
            return
        requeue_interrupted_jobs(database_url, "runtime_review")
        try:
            from .fact_corrections import run_once as verify_correction_once
            if verify_correction_once(database_url):
                print(json.dumps({"action":"correction_processed"}),flush=True)
                if run_once:
                    emit_result('completed', 'correction_processed', None)
                    return
                continue
            result = auto_review_once(database_url, timeout_seconds=timeout_seconds, mode=mode,
                                      source_document_id=source_document_id, deadline=deadline)
            print(json.dumps(_jsonable(result), sort_keys=True), flush=True)
            action=result['action']
            # Fast units share one admission; a slow unit retains its original
            # provider budget and then gives the slot back. Never reset the
            # hard deadline, sleep with the slot held, or hide a later failure.
            if deadline is not None and action in {'review_unit_completed', 'reviewed_pages'}:
                completed_items += 1
                continue
            outcome='progressed' if action=='review_unit_completed' else 'completed' if action=='reviewed_pages' else 'idle' if action=='idle' else 'failed' if action=='failed' else 'deferred'
            if outcome=='deferred' and completed_items:
                outcome='progressed'
            emit_result('completed' if action=='idle' and completed_items else outcome,
                'review_queue_drained' if action=='idle' and completed_items else result.get('errorCode') or action,
                result.get('nextRetryAt'))
        except Exception as error:
            print(json.dumps({"action": "error", "errorCode": sanitized_error_code(error)}), file=sys.stderr, flush=True)
            from .worker_result import emit_result
            emit_result('failed',sanitized_error_code(error))
        if run_once:
            return
        time.sleep(poll_interval_seconds)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Export pages for Codex runtime review and import Codex-authored reviews.")
    parser.add_argument("--database-url", help="Postgres DATABASE_URL. Defaults only to the required DATABASE_URL environment variable.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    export_parser = subparsers.add_parser("export", help="Export page contexts that need a Codex runtime review.")
    selector = export_parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--campaign-id")
    selector.add_argument("--ingestion-run-id")
    selector.add_argument("--source-document-id")
    export_parser.add_argument("--limit", type=int, default=20)
    export_parser.add_argument("--mode", choices=("selective", "all_pages"), default="selective")
    export_parser.add_argument("--include-reviewed", action="store_true")
    export_parser.add_argument("--output")
    export_parser.set_defaults(func=_cmd_export)

    import_parser = subparsers.add_parser("import", help="Import a Codex-authored runtime review JSON file.")
    import_parser.add_argument("--file", required=True, help="JSON review file path, or - for stdin.")
    import_parser.set_defaults(func=_cmd_import)

    auto_parser = subparsers.add_parser("auto", help="Continuously run local Codex runtime review for active campaign documents.")
    auto_parser.add_argument("--poll-interval-seconds", type=int, default=_env_int("CODEX_REVIEW_POLL_INTERVAL_SECONDS", 20, 1))
    auto_parser.add_argument("--timeout-seconds", type=int, default=_env_int("CODEX_REVIEW_TIMEOUT_SECONDS", 900, 60))
    auto_parser.add_argument("--run-once", action=argparse.BooleanOptionalAction, default=_env_bool("CODEX_REVIEW_RUN_ONCE"))
    auto_parser.add_argument("--mode", choices=("selective", "all_pages"), default="all_pages")
    auto_parser.add_argument("--source-document-id", type=lambda value: str(UUID(value)),
                            help="Select one source's native page jobs for bounded qualification.")
    auto_parser.set_defaults(func=_cmd_auto)

    return parser


def _cmd_export(args: argparse.Namespace) -> None:
    payload = export_review_contexts(
        _database_url(args.database_url),
        campaign_id=args.campaign_id,
        ingestion_run_id=args.ingestion_run_id,
        source_document_id=args.source_document_id,
        limit=args.limit,
        mode=args.mode,
        include_reviewed=args.include_reviewed,
    )
    _write_json(args.output, payload)


def _cmd_import(args: argparse.Namespace) -> None:
    review_ids = import_reviews(_database_url(args.database_url), _load_json(args.file))
    print(json.dumps({"importedReviewIds": review_ids, "count": len(review_ids)}, indent=2))


def _cmd_auto(args: argparse.Namespace) -> None:
    auto_review_loop(
        _database_url(args.database_url),
        poll_interval_seconds=max(1, args.poll_interval_seconds),
        timeout_seconds=max(60, args.timeout_seconds),
        run_once=bool(args.run_once),
        mode=args.mode,
        source_document_id=args.source_document_id,
    )


def main(argv: Iterable[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    args.func(args)


if __name__ == "__main__":
    main()
