from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .config import WorkerRuntimeSettings, resolve_worker_runtime_settings
from .llm_budget import LlmSpendSnapshot

if TYPE_CHECKING:
    import psycopg


WEB_SNAPSHOT_PAGE_LOOKUP_SQL = """
    SELECT wsp.id
    FROM web_snapshot_pages wsp
    JOIN web_snapshots ws ON ws.id = wsp.web_snapshot_id
    WHERE ws.source_document_id = %s
      AND (
        (%s::text IS NOT NULL AND wsp.page_key = %s)
        OR wsp.page_number = %s
        OR (%s::text IS NOT NULL AND wsp.source_url = %s)
      )
    ORDER BY
      CASE WHEN %s::text IS NOT NULL AND wsp.page_key = %s THEN 0 ELSE 1 END,
      CASE WHEN wsp.page_number = %s THEN 0 ELSE 1 END,
      wsp.created_at ASC
    LIMIT 1
"""


@dataclass(frozen=True)
class IngestionJob:
    run_id: str
    source_document_id: str
    storage_path: str
    media_type: str
    original_filename: str
    source_sha256: str | None = None


def _safe_int(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _safe_number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0 else None


def _safe_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _safe_review_pass_recommendation(value: Any) -> str:
    return value if value in {"pass", "pass_with_manual_review", "fail"} else "pass_with_manual_review"


def _nonnegative_int_from_mapping(mapping: Any, key: str) -> int:
    if not isinstance(mapping, dict):
        return 0
    value = mapping.get(key)
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0 else 0


def _runtime_review_checked_every_candidate(checklist: Any) -> bool:
    if not isinstance(checklist, dict):
        return False
    return any(
        checklist.get(key) is True
        for key in (
            "checkedEveryCandidate",
            "checkedDeterministicCandidates",
            "deterministicCandidatesReviewed",
        )
    )


def _runtime_review_summary_payload(result: dict[str, Any], pass_recommendation: str) -> dict[str, Any]:
    summary = dict(result.get("summary") if isinstance(result.get("summary"), dict) else {})
    candidate_audit = result.get("candidateAudit") if isinstance(result.get("candidateAudit"), dict) else {}
    checklist = dict(result.get("checklist") if isinstance(result.get("checklist"), dict) else {})
    must_review_candidate_ids = result.get("mustReviewCandidateIds") if isinstance(result.get("mustReviewCandidateIds"), list) else []
    if _runtime_review_checked_every_candidate(checklist):
        checklist.setdefault("checkedEveryCandidate", True)
    summary["passRecommendation"] = pass_recommendation
    summary["candidateAudit"] = candidate_audit
    summary["mustReviewCandidateIds"] = [value for value in must_review_candidate_ids if isinstance(value, str)]
    summary["checklist"] = checklist
    return summary


class Database:
    def __init__(self, database_url: str):
        self.database_url = database_url

    def connect(self) -> psycopg.Connection[dict[str, Any]]:
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.database_url, row_factory=dict_row)

    def next_queued_job_id(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT id::text AS run_id
                  FROM ingestion_runs
                 WHERE status = 'queued'
                 ORDER BY created_at ASC
                 LIMIT 1
                """
            ).fetchone()
            return str(row["run_id"]) if row else None

    def claim_next_job(self) -> IngestionJob | None:
        with self.connect() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    SELECT
                      r.id AS run_id,
                      d.id AS source_document_id,
                      d.storage_path,
                      d.media_type,
                      d.original_filename,
                      d.sha256 AS source_sha256
                    FROM ingestion_runs r
                    JOIN source_documents d ON d.id = r.source_document_id
                    WHERE r.status = 'queued'
                    ORDER BY r.created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                    """
                ).fetchone()

                if row is None:
                    return None

                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET status = 'processing', started_at = now()
                    WHERE id = %s
                    """,
                    [row["run_id"]],
                )
                conn.execute(
                    """
                    UPDATE source_documents
                    SET status = 'processing', updated_at = now()
                    WHERE id = %s
                    """,
                    [row["source_document_id"]],
                )

                return IngestionJob(
                    run_id=str(row["run_id"]),
                    source_document_id=str(row["source_document_id"]),
                    storage_path=str(row["storage_path"]),
                    media_type=str(row["media_type"]),
                    original_filename=str(row["original_filename"]),
                    source_sha256=str(row["source_sha256"]),
                )

    def requeue_interrupted_jobs(self) -> list[IngestionJob]:
        with self.connect() as conn:
            with conn.transaction():
                rows = conn.execute(
                    """
                    SELECT
                      r.id AS run_id,
                      d.id AS source_document_id,
                      d.storage_path,
                      d.media_type,
                      d.original_filename,
                      d.sha256 AS source_sha256
                    FROM ingestion_runs r
                    JOIN source_documents d ON d.id = r.source_document_id
                    WHERE r.status = 'processing'
                    ORDER BY r.started_at ASC NULLS FIRST, r.created_at ASC
                    FOR UPDATE OF r
                    """
                ).fetchall()

                jobs = [
                    IngestionJob(
                        run_id=str(row["run_id"]),
                        source_document_id=str(row["source_document_id"]),
                        storage_path=str(row["storage_path"]),
                        media_type=str(row["media_type"]),
                        original_filename=str(row["original_filename"]),
                        source_sha256=str(row["source_sha256"]),
                    )
                    for row in rows
                ]
                for job in jobs:
                    conn.execute(
                        """
                        UPDATE ingestion_runs
                        SET status = 'queued',
                            started_at = NULL,
                            completed_at = NULL,
                            error_message = NULL
                        WHERE id = %s
                        """,
                        [job.run_id],
                    )
                    conn.execute(
                        """
                        UPDATE source_documents
                        SET status = 'queued', updated_at = now()
                        WHERE id = %s
                        """,
                        [job.source_document_id],
                    )
                    conn.execute(
                        """
                        UPDATE training_campaign_documents
                        SET status = 'queued', updated_at = now()
                        WHERE latest_ingestion_run_id = %s
                        """,
                        [job.run_id],
                    )
                return jobs

    def clear_pending_candidates(self, job: IngestionJob) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    DELETE FROM candidate_entities
                    WHERE ingestion_run_id = %s
                      AND review_state = 'pending'
                    """,
                    [job.run_id],
                )

    def read_worker_runtime_settings(self) -> WorkerRuntimeSettings:
        try:
            with self.connect() as conn:
                rows = conn.execute("SELECT key, value_json FROM runtime_settings").fetchall()
        except Exception as error:
            if getattr(error, "sqlstate", None) == "42P01":
                return resolve_worker_runtime_settings()
            raise
        return resolve_worker_runtime_settings({str(row["key"]): row["value_json"] for row in rows})

    def read_llm_spend_snapshot_eur(self, job: IngestionJob) -> LlmSpendSnapshot:
        try:
            with self.connect() as conn:
                row = conn.execute(
                    """
                    SELECT
                      COALESCE(sum(estimated_cost_amount) FILTER (WHERE ingestion_run_id = %s), 0)::float AS run_eur,
                      COALESCE(sum(estimated_cost_amount) FILTER (WHERE source_document_id = %s), 0)::float AS document_eur,
                      COALESCE(sum(estimated_cost_amount) FILTER (WHERE created_at >= date_trunc('day', now())), 0)::float AS day_eur,
                      COALESCE(sum(estimated_cost_amount) FILTER (WHERE created_at >= date_trunc('month', now())), 0)::float AS month_eur
                    FROM llm_usage_events
                    WHERE estimated_cost_currency = 'eur'
                    """,
                    [job.run_id, job.source_document_id],
                ).fetchone()
        except Exception as error:
            if getattr(error, "sqlstate", None) == "42P01":
                return LlmSpendSnapshot()
            raise

        if row is None:
            return LlmSpendSnapshot()
        return LlmSpendSnapshot(
            run_eur=float(row["run_eur"] or 0),
            document_eur=float(row["document_eur"] or 0),
            day_eur=float(row["day_eur"] or 0),
            month_eur=float(row["month_eur"] or 0),
        )

    def read_llm_page_spend_eur(self, source_page_id: str) -> float:
        try:
            with self.connect() as conn:
                row = conn.execute(
                    """
                    SELECT COALESCE(sum(estimated_cost_amount), 0)::float AS page_eur
                    FROM llm_usage_events
                    WHERE source_page_id = %s
                      AND estimated_cost_currency = 'eur'
                    """,
                    [source_page_id],
                ).fetchone()
        except Exception as error:
            if getattr(error, "sqlstate", None) == "42P01":
                return 0.0
            raise

        return float(row["page_eur"] or 0) if row is not None else 0.0

    def write_campaign_event(
        self,
        *,
        job: IngestionJob,
        event_type: str,
        phase: str,
        status: str,
        message: str,
        payload: dict[str, Any] | None = None,
        source_page_id: str | None = None,
    ) -> None:
        from psycopg.types.json import Jsonb

        try:
            with self.connect() as conn:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO training_campaign_events (
                          campaign_id,
                          iteration_id,
                          source_document_id,
                          ingestion_run_id,
                          source_page_id,
                          event_type,
                          phase,
                          status,
                          message,
                          payload_json
                        )
                        SELECT
                          cd.campaign_id,
                          c.current_iteration_id,
                          %s,
                          %s,
                          %s,
                          %s,
                          %s,
                          %s,
                          %s,
                          %s
                        FROM training_campaign_documents cd
                        JOIN training_campaigns c ON c.id = cd.campaign_id
                        WHERE cd.latest_ingestion_run_id = %s
                        """,
                        [
                            job.source_document_id,
                            job.run_id,
                            source_page_id,
                            event_type,
                            phase,
                            status,
                            message,
                            Jsonb(payload or {}),
                            job.run_id,
                        ],
                    )
        except Exception as error:
            if getattr(error, "sqlstate", None) == "42P01":
                return
            raise

    def write_page_artifact(
        self,
        *,
        job: IngestionJob,
        page_number: int,
        width: int | None,
        height: int | None,
        image_storage_path: str | None,
        text_content: str | None,
        artifact: dict[str, Any],
    ) -> str:
        from psycopg.types.json import Jsonb

        with self.connect() as conn:
            with conn.transaction():
                source = artifact.get("source") if isinstance(artifact.get("source"), dict) else {}
                source_url = (
                    _safe_string(source.get("sourceUrl"))
                    or _safe_string(source.get("finalUrl"))
                    or _safe_string(source.get("normalizedUrl"))
                    or _safe_string(source.get("canonicalUrl"))
                )
                source_title = _safe_string(source.get("sourceTitle")) or _safe_string(source.get("title"))
                web_snapshot_page_id = _safe_string(source.get("webSnapshotPageId"))
                if web_snapshot_page_id is None and source.get("kind") == "web_snapshot":
                    page_key = _safe_string(source.get("pageKey"))
                    snapshot_page = conn.execute(
                        WEB_SNAPSHOT_PAGE_LOOKUP_SQL,
                        [
                            job.source_document_id,
                            page_key,
                            page_key,
                            page_number,
                            source_url,
                            source_url,
                            page_key,
                            page_key,
                            page_number,
                        ],
                    ).fetchone()
                    if snapshot_page is not None:
                        web_snapshot_page_id = str(snapshot_page["id"])

                page = conn.execute(
                    """
                    INSERT INTO source_pages (
                      ingestion_run_id,
                      source_document_id,
                      web_snapshot_page_id,
                      page_number,
                      source_url,
                      source_title,
                      width,
                      height,
                      image_storage_path,
                      text_content,
                      artifact
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (ingestion_run_id, page_number) DO UPDATE
                    SET
                      source_document_id = EXCLUDED.source_document_id,
                      web_snapshot_page_id = EXCLUDED.web_snapshot_page_id,
                      source_url = EXCLUDED.source_url,
                      source_title = EXCLUDED.source_title,
                      width = EXCLUDED.width,
                      height = EXCLUDED.height,
                      image_storage_path = EXCLUDED.image_storage_path,
                      text_content = EXCLUDED.text_content,
                      artifact = EXCLUDED.artifact
                    RETURNING id
                    """,
                    [
                        job.run_id,
                        job.source_document_id,
                        web_snapshot_page_id,
                        page_number,
                        source_url,
                        source_title,
                        width,
                        height,
                        image_storage_path,
                        text_content,
                        Jsonb(artifact),
                    ],
                ).fetchone()

                assert page is not None
                page_id = str(page["id"])
                page_layout_rows = conn.execute(
                    """
                    SELECT id
                    FROM extraction_artifacts
                    WHERE ingestion_run_id = %s
                      AND source_page_id = %s
                      AND artifact_type = 'page_layout'
                    ORDER BY created_at ASC, id ASC
                    FOR UPDATE
                    """,
                    [job.run_id, page_id],
                ).fetchall()
                if page_layout_rows:
                    retained_page_layout_id = page_layout_rows[0]["id"]
                    conn.execute(
                        """
                        UPDATE extraction_artifacts
                        SET extractor_name = %s,
                            extractor_version = '0.1.0',
                            payload = %s,
                            confidence = %s
                        WHERE id = %s
                        """,
                        [
                            str(artifact.get("parser", "unknown-parser")),
                            Jsonb(artifact),
                            artifact.get("confidence"),
                            retained_page_layout_id,
                        ],
                    )
                    duplicate_page_layout_ids = [row["id"] for row in page_layout_rows[1:]]
                    if duplicate_page_layout_ids:
                        conn.execute(
                            "DELETE FROM extraction_artifacts WHERE id = ANY(%s)",
                            [duplicate_page_layout_ids],
                        )
                else:
                    conn.execute(
                        """
                        INSERT INTO extraction_artifacts (
                          ingestion_run_id,
                          source_page_id,
                          artifact_type,
                          extractor_name,
                          extractor_version,
                          payload,
                          confidence
                        )
                        VALUES (%s, %s, 'page_layout', %s, '0.1.0', %s, %s)
                        """,
                        [
                            job.run_id,
                            page_id,
                            str(artifact.get("parser", "unknown-parser")),
                            Jsonb(artifact),
                            artifact.get("confidence"),
                        ],
                    )

                tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
                conn.execute(
                    """
                    DELETE FROM rendered_page_tables
                    WHERE ingestion_run_id = %s
                      AND source_page_id = %s
                    """,
                    [job.run_id, page_id],
                )
                for table_index, table_payload in enumerate(tables):
                    if not isinstance(table_payload, dict):
                        continue
                    rows = table_payload.get("rows") if isinstance(table_payload.get("rows"), list) else []
                    warnings = table_payload.get("warnings") if isinstance(table_payload.get("warnings"), list) else []
                    rendered_table_key = _safe_string(table_payload.get("renderedTableKey")) or f"page-{page_number}-table-{table_index}"
                    conn.execute(
                        """
                        INSERT INTO rendered_page_tables (
                          ingestion_run_id,
                          source_document_id,
                          source_page_id,
                          page_number,
                          rendered_table_key,
                          extractor_name,
                          extractor_version,
                          orientation_degrees,
                          table_index,
                          bbox_json,
                          rows_json,
                          payload_json,
                          warnings,
                          confidence
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (ingestion_run_id, source_page_id, rendered_table_key) DO UPDATE
                        SET
                          extractor_name = EXCLUDED.extractor_name,
                          extractor_version = EXCLUDED.extractor_version,
                          orientation_degrees = EXCLUDED.orientation_degrees,
                          table_index = EXCLUDED.table_index,
                          bbox_json = EXCLUDED.bbox_json,
                          rows_json = EXCLUDED.rows_json,
                          payload_json = EXCLUDED.payload_json,
                          warnings = EXCLUDED.warnings,
                          confidence = EXCLUDED.confidence
                        """,
                        [
                            job.run_id,
                            job.source_document_id,
                            page_id,
                            page_number,
                            rendered_table_key,
                            _safe_string(table_payload.get("extractor")) or "unknown-rendered-table-extractor",
                            _safe_string(table_payload.get("extractorVersion")),
                            int(table_payload.get("orientationDegrees") or 0),
                            int(table_payload.get("tableIndex") or table_index),
                            Jsonb(table_payload.get("boundingBox") if isinstance(table_payload.get("boundingBox"), dict) else {}),
                            Jsonb(rows),
                            Jsonb(table_payload),
                            Jsonb(warnings),
                            _safe_number(table_payload.get("confidence")),
                        ],
                    )

                return page_id

    def write_extraction_artifact(
        self,
        *,
        job: IngestionJob,
        source_page_id: str | None,
        artifact_type: str,
        extractor_name: str,
        extractor_version: str | None,
        payload: dict[str, Any],
        confidence: float | None = None,
    ) -> str:
        from psycopg.types.json import Jsonb

        with self.connect() as conn:
            with conn.transaction():
                artifact = conn.execute(
                    """
                    INSERT INTO extraction_artifacts (
                      ingestion_run_id,
                      source_page_id,
                      artifact_type,
                      extractor_name,
                      extractor_version,
                      payload,
                      confidence
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    [
                        job.run_id,
                        source_page_id,
                        artifact_type,
                        extractor_name,
                        extractor_version,
                        Jsonb(payload),
                        confidence,
                    ],
                ).fetchone()
                assert artifact is not None
                return str(artifact["id"])

    def write_llm_usage_event(
        self,
        *,
        job: IngestionJob,
        source_page_id: str | None,
        task: str,
        usage: dict[str, Any] | None,
        prompt_version: str | None = None,
        extraction_artifact_id: str | None = None,
        runtime_review_id: str | None = None,
    ) -> str | None:
        from psycopg.types.json import Jsonb

        if not isinstance(usage, dict):
            return None

        tokens = usage.get("tokens") if isinstance(usage.get("tokens"), dict) else {}
        estimated_cost = usage.get("estimatedCost") if isinstance(usage.get("estimatedCost"), dict) else {}
        pricing_snapshot = estimated_cost.get("pricingSnapshot") if isinstance(estimated_cost.get("pricingSnapshot"), dict) else {}
        raw_usage = tokens.get("rawUsage") if isinstance(tokens.get("rawUsage"), dict) else {}

        with self.connect() as conn:
            with conn.transaction():
                event = conn.execute(
                    """
                    INSERT INTO llm_usage_events (
                      ingestion_run_id,
                      source_document_id,
                      source_page_id,
                      extraction_artifact_id,
                      runtime_review_id,
                      provider,
                      model,
                      task,
                      prompt_version,
                      response_id,
                      service_tier,
                      input_tokens,
                      cached_input_tokens,
                      output_tokens,
                      reasoning_tokens,
                      total_tokens,
                      estimated_cost_amount,
                      estimated_cost_currency,
                      pricing_snapshot_json,
                      raw_usage_json,
                      metadata_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    [
                        job.run_id,
                        job.source_document_id,
                        source_page_id,
                        extraction_artifact_id,
                        runtime_review_id,
                        _safe_string(usage.get("provider")) or "unknown",
                        _safe_string(usage.get("model")),
                        task,
                        prompt_version,
                        _safe_string(usage.get("responseId")),
                        _safe_string(usage.get("serviceTier")),
                        _safe_int(tokens.get("inputTokens")),
                        _safe_int(tokens.get("cachedInputTokens")),
                        _safe_int(tokens.get("outputTokens")),
                        _safe_int(tokens.get("reasoningTokens")),
                        _safe_int(tokens.get("totalTokens")),
                        _safe_number(estimated_cost.get("totalCost")),
                        _safe_string(estimated_cost.get("currency")),
                        Jsonb(pricing_snapshot),
                        Jsonb(raw_usage),
                        Jsonb(usage),
                    ],
                ).fetchone()
                assert event is not None
                return str(event["id"])

    def write_runtime_review(
        self,
        *,
        job: IngestionJob,
        source_page_id: str,
        result: dict[str, Any],
        deterministic_candidate_count: int,
        deterministic_parser_version: str,
    ) -> str:
        from psycopg.types.json import Jsonb

        findings = [finding for finding in result.get("findings", []) if isinstance(finding, dict)]
        feedback_items = [item for item in result.get("deterministicFeedback", []) if isinstance(item, dict)]
        pass_recommendation = _safe_review_pass_recommendation(result.get("passRecommendation"))
        candidate_audit = result.get("candidateAudit") if isinstance(result.get("candidateAudit"), dict) else {}
        checklist = result.get("checklist") if isinstance(result.get("checklist"), dict) else {}
        must_review_candidate_ids = result.get("mustReviewCandidateIds") if isinstance(result.get("mustReviewCandidateIds"), list) else []
        review_requires_operator = (
            pass_recommendation != "pass"
            or bool(findings)
            or bool(feedback_items)
            or bool(must_review_candidate_ids)
            or _nonnegative_int_from_mapping(candidate_audit, "suspectCandidateCount") > 0
            or _nonnegative_int_from_mapping(candidate_audit, "rejectedCandidateCount") > 0
            or not _runtime_review_checked_every_candidate(checklist)
        )
        status = "pending" if review_requires_operator else "reviewed"

        with self.connect() as conn:
            with conn.transaction():
                review = conn.execute(
                    """
                    INSERT INTO llm_runtime_reviews (
                      ingestion_run_id,
                      source_document_id,
                      source_page_id,
                      provider,
                      model,
                      prompt_version,
                      deterministic_parser_version,
                      status,
                      summary_json,
                      deterministic_candidate_count,
                      confidence,
                      warnings
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    [
                        job.run_id,
                        job.source_document_id,
                        source_page_id,
                        str(result.get("provider", "unknown")),
                        result.get("model") if isinstance(result.get("model"), str) else None,
                        str(result.get("promptVersion", "unknown")),
                        deterministic_parser_version,
                        status,
                        Jsonb(_runtime_review_summary_payload(result, pass_recommendation)),
                        deterministic_candidate_count,
                        result.get("confidence") if isinstance(result.get("confidence"), int | float) else None,
                        Jsonb(result.get("warnings") if isinstance(result.get("warnings"), list) else []),
                    ],
                ).fetchone()
                assert review is not None
                review_id = str(review["id"])

                for finding in findings:
                    conn.execute(
                        """
                        INSERT INTO llm_runtime_review_findings (
                          review_id,
                          severity,
                          finding_type,
                          entity_type,
                          current_value_json,
                          suggested_value_json,
                          evidence_text,
                          citation_json,
                          reason
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        [
                            review_id,
                            finding.get("severity"),
                            finding.get("findingType"),
                            finding.get("entityType"),
                            Jsonb(finding.get("currentValue")) if "currentValue" in finding else None,
                            Jsonb(finding.get("suggestedValue")) if "suggestedValue" in finding else None,
                            str(finding.get("evidenceText", "")),
                            Jsonb(finding.get("citation") if isinstance(finding.get("citation"), dict) else {}),
                            finding.get("reason") if isinstance(finding.get("reason"), str) else None,
                        ],
                    )

                for item in feedback_items:
                    conn.execute(
                        """
                        INSERT INTO deterministic_feedback_items (
                          review_id,
                          component,
                          problem,
                          suggested_rule,
                          evidence_text,
                          severity,
                          evidence_count
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        [
                            review_id,
                            str(item.get("component", "deterministic_parser")),
                            str(item.get("problem", "Unspecified deterministic extraction issue.")),
                            str(item.get("suggestedRule", "Review parser behavior.")),
                            item.get("evidenceText") if isinstance(item.get("evidenceText"), str) else None,
                            item.get("severity") if item.get("severity") in ("low", "medium", "high") else "medium",
                            int(item.get("evidenceCount", 1)) if isinstance(item.get("evidenceCount", 1), int | float) else 1,
                        ],
                    )

                return review_id

    def write_runtime_review_error(
        self,
        *,
        job: IngestionJob,
        source_page_id: str,
        provider: str,
        message: str,
        deterministic_candidate_count: int,
        deterministic_parser_version: str,
    ) -> str:
        from psycopg.types.json import Jsonb

        with self.connect() as conn:
            with conn.transaction():
                review = conn.execute(
                    """
                    INSERT INTO llm_runtime_reviews (
                      ingestion_run_id,
                      source_document_id,
                      source_page_id,
                      provider,
                      prompt_version,
                      deterministic_parser_version,
                      status,
                      summary_json,
                      deterministic_candidate_count,
                      warnings
                    )
                    VALUES (%s, %s, %s, %s, 'runtime-review-error-v1', %s, 'failed', %s, %s, %s)
                    RETURNING id
                    """,
                    [
                        job.run_id,
                        job.source_document_id,
                        source_page_id,
                        provider,
                        deterministic_parser_version,
                        Jsonb({"overallAssessment": message, "didWell": [], "likelyWrong": []}),
                        deterministic_candidate_count,
                        Jsonb([message]),
                    ],
                ).fetchone()
                assert review is not None
                return str(review["id"])

    def write_candidate(
        self,
        *,
        job: IngestionJob,
        source_page_id: str,
        entity_type: str,
        display_name: str | None,
        raw_payload: dict[str, Any],
        normalized_payload: dict[str, Any],
        source_citations: list[dict[str, Any]],
        confidence: float | None,
    ) -> str:
        from psycopg.types.json import Jsonb

        with self.connect() as conn:
            with conn.transaction():
                candidate_fingerprint = _safe_string(normalized_payload.get("candidateFingerprint"))
                candidate = conn.execute(
                    """
                    INSERT INTO candidate_entities (
                      ingestion_run_id,
                      source_document_id,
                      source_page_id,
                      entity_type,
                      display_name,
                      raw_payload,
                      normalized_payload,
                      source_citations,
                      confidence
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    RETURNING id
                    """,
                    [
                        job.run_id,
                        job.source_document_id,
                        source_page_id,
                        entity_type,
                        display_name,
                        Jsonb(raw_payload),
                        Jsonb(normalized_payload),
                        Jsonb(source_citations),
                        confidence,
                    ],
                ).fetchone()
                if candidate is None and candidate_fingerprint is not None:
                    candidate = conn.execute(
                        """
                        SELECT id
                        FROM candidate_entities
                        WHERE ingestion_run_id = %s
                          AND normalized_payload->>'candidateFingerprint' = %s
                        ORDER BY created_at ASC, id ASC
                        LIMIT 1
                        """,
                        [job.run_id, candidate_fingerprint],
                    ).fetchone()
                if candidate is None:
                    raise RuntimeError("Candidate insert was skipped without an existing fingerprint match.")
                return str(candidate["id"])

    def complete_job(self, job: IngestionJob) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET status = 'completed', completed_at = now()
                    WHERE id = %s
                    """,
                    [job.run_id],
                )
                conn.execute(
                    """
                    UPDATE source_documents
                    SET status = 'processed', updated_at = now()
                    WHERE id = %s
                    """,
                    [job.source_document_id],
                )

    def fail_job(self, job: IngestionJob, message: str) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET status = 'failed', completed_at = now(), error_message = %s
                    WHERE id = %s
                    """,
                    [message, job.run_id],
                )
                conn.execute(
                    """
                    UPDATE source_documents
                    SET status = 'failed', updated_at = now()
                    WHERE id = %s
                    """,
                    [job.source_document_id],
                )
