from __future__ import annotations

from contextlib import contextmanager

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .config import WorkerRuntimeSettings, resolve_worker_runtime_settings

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
    service_class: str = "foreground"
    next_page_number: int = 1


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


def _runtime_review_status(result: dict[str, Any]) -> str:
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
    return "pending" if review_requires_operator else "reviewed"


class Database:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self._workflow_claim = None
        self._workflow_context = None

    @contextmanager
    def connect(self):
        import psycopg
        from psycopg.rows import dict_row

        from .workflow import connection
        with connection(self.database_url,row_factory=dict_row) as conn:
            if getattr(self,'_workflow_claim',None) is not None:
                self._workflow_claim.heartbeat(conn)
            yield conn

    def cycle_allowed(self, run_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT rockingest_cycle_allowed(%s::uuid) AS allowed", [run_id]).fetchone()
            return bool(row and row["allowed"])

    def automation_allowed(self) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT rockingest_automation_allowed() AS allowed").fetchone()
            return bool(row and row["allowed"])

    def _next_extraction_task(self, service_class: str, source_kind: str):
        from .workflow import peek
        executors = ('rockingest-web-extraction',) if source_kind == 'web' else (
            ('rockingest-ingestion',) if source_kind == 'file' else ('rockingest-ingestion', 'rockingest-web-extraction'))
        for executor in executors:
            task = peek(self, executor, service_class, kind='source.extract')
            if task:
                return task
        return None

    def next_queued_job_id(self, service_class: str, source_kind: str = "all") -> str | None:
        task = self._next_extraction_task(service_class, source_kind)
        return task['input']['ingestionRunId'] if task else None

    def _release_workflow_claim(self) -> None:
        context = getattr(self, '_workflow_context', None)
        self._workflow_claim = None
        self._workflow_context = None
        if context:
            context.__exit__(None, None, None)

    def claim_next_job(self, service_class: str, lease_seconds: int, source_kind: str = "all") -> IngestionJob | None:
        from .workflow import claim
        if getattr(self, '_workflow_claim', None):
            raise RuntimeError('Previous ingestion claim must finish or yield before another claim')
        task = self._next_extraction_task(service_class, source_kind)
        if not task:
            return None
        context = claim(self, task['executor'], service_class, task_id=task['id'], lease_seconds=min(900, lease_seconds))
        owned = context.__enter__()
        if owned is None:
            context.__exit__(None, None, None)
            return None
        self._workflow_context, self._workflow_claim = context, owned
        try:
            with self.connect() as conn:
                row = conn.execute("""SELECT r.id AS run_id,d.id AS source_document_id,d.storage_path,d.media_type,
                    d.original_filename,d.sha256 AS source_sha256,r.service_class,r.next_page_number
                    FROM ingestion_runs r JOIN source_documents d ON d.id=r.source_document_id
                    WHERE r.id=%s AND r.workflow_task_id=%s AND rockingest_cycle_allowed(r.id) FOR UPDATE OF r""",
                    [task['input']['ingestionRunId'], task['id']]).fetchone()
                if not row:
                    owned.defer(conn, 'source_cycle_unavailable', state='external', classification='working', retry_seconds=60)
                else:
                    conn.execute("""UPDATE ingestion_runs SET status='processing',last_dispatched_at=now(),
                        started_at=COALESCE(started_at,now()),completed_at=NULL,error_message=NULL,
                        lease_expires_at=now()+make_interval(secs=>%s) WHERE id=%s""", [owned.lease_seconds,row['run_id']])
                    conn.execute("UPDATE source_documents SET status='processing',updated_at=now() WHERE id=%s", [row['source_document_id']])
            if not row:
                self._release_workflow_claim()
                return None
            return IngestionJob(run_id=str(row['run_id']),source_document_id=str(row['source_document_id']),
                storage_path=row['storage_path'],media_type=row['media_type'],original_filename=row['original_filename'],
                source_sha256=row['source_sha256'],service_class=row['service_class'],next_page_number=row['next_page_number'])
        except BaseException:
            self._release_workflow_claim()
            raise

    def requeue_interrupted_jobs(self) -> list[IngestionJob]:
        from .workflow import transition
        with self.connect() as conn:
            transition(conn, 'reconcile')
        return []

    def read_source_verification(self, job: IngestionJob) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("""SELECT evidence FROM processing_checkpoints
                WHERE resource_type='ingestion' AND resource_id=%s
                  AND phase='source_bytes_verified' AND state='verified'
                ORDER BY created_at DESC,id DESC LIMIT 1""", [job.run_id]).fetchone()
            return row['evidence'] if row else None

    def write_source_verification(self, job: IngestionJob, evidence: dict[str, Any]) -> None:
        from psycopg.types.json import Jsonb
        with self.connect() as conn, conn.transaction():
            result = conn.execute("""INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
                SELECT 'ingestion',r.id,'source_bytes_verified','verified',%s
                FROM ingestion_runs r JOIN source_documents d ON d.id=r.source_document_id
                WHERE r.id=%s AND r.source_document_id=%s AND r.status='processing'
                  AND d.sha256=%s AND d.storage_path=%s AND rockingest_cycle_allowed(r.id)""",
                [Jsonb(evidence),job.run_id,job.source_document_id,job.source_sha256,job.storage_path])
            if result.rowcount != 1:
                raise RuntimeError("Ingestion source verification lost its active source binding")

    def checkpoint_job(self, job: IngestionJob, *, next_page_number: int, page_count: int,
                       review_input: dict | None = None) -> None:
        if not self._workflow_claim or self._workflow_claim.task['input'].get('ingestionRunId') != job.run_id:
            raise RuntimeError('extraction_workflow_claim_missing')
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET next_page_number = GREATEST(next_page_number, %s),
                        page_count = %s,
                        checkpoint_at = now()
                    WHERE id = %s AND status = 'processing'
                    """,
                    [next_page_number, page_count, job.run_id],
                )
                if self._workflow_claim:
                    page = conn.execute('SELECT id FROM source_pages WHERE ingestion_run_id=%s AND page_number=%s',
                        [job.run_id, next_page_number - 1]).fetchone()
                    if not page:
                        raise RuntimeError('Cannot checkpoint extraction without the immutable page')
                    self._workflow_claim.checkpoint(conn, f'page:{next_page_number - 1}', {
                        'sourcePageId': str(page['id']), 'sourceSha256': job.source_sha256,
                        'pageNumber': next_page_number - 1, 'totalPages': page_count})
                    conn.execute("""INSERT INTO source_page_presentation_jobs(source_page_id,source_sha256,recipe_version)
                        VALUES(%s,%s,'review-page-presentation-v1') ON CONFLICT DO NOTHING""", [page['id'],job.source_sha256])
                    self.enqueue_codex_job(workload='runtime_review',resource_type='source_page',resource_id=str(page['id']),
                        input_payload=review_input or {'ingestionRunId':job.run_id,'sourceDocumentId':job.source_document_id,'includeImage':True},
                        connection=conn)

    def yield_job(self, job: IngestionJob) -> None:
        if self._workflow_claim is None or self._workflow_claim.task['input'].get('ingestionRunId')!=job.run_id:
            raise RuntimeError('Extraction control requires its workflow owner')
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET status = 'queued', lease_expires_at = NULL, checkpoint_at = now()
                    WHERE id = %s AND status = 'processing'
                    """,
                    [job.run_id],
                )
                conn.execute(
                    """UPDATE source_documents SET status = 'queued', updated_at = now() WHERE id = %s""",
                    [job.source_document_id],
                )
                if self._workflow_claim:
                    self._workflow_claim.defer(conn, 'quantum_complete')
        self._release_workflow_claim()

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

    def enqueue_codex_job(
        self,
        *,
        workload: str,
        resource_type: str,
        resource_id: str,
        input_payload: dict[str, Any] | None = None,
        connection: Any = None,
    ) -> str | None:
        from psycopg.types.json import Jsonb

        if connection is None:
            with self.connect() as conn:
                return self.enqueue_codex_job(workload=workload, resource_type=resource_type, resource_id=resource_id,
                    input_payload=input_payload, connection=conn)

        row = connection.execute("""INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
            VALUES(%s,%s,%s,%s) ON CONFLICT(workload,resource_type,resource_id)
            WHERE state IN ('queued','running','rate_limited') DO NOTHING RETURNING id""",
            [workload,resource_type,resource_id,Jsonb(input_payload or {})]).fetchone()
        return str(row['id']) if row else None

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
                    ON CONFLICT (ingestion_run_id, page_number) DO NOTHING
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
                if page is None:
                    page = conn.execute(
                        """
                        SELECT id
                        FROM source_pages
                        WHERE ingestion_run_id = %s
                          AND page_number = %s
                          AND source_document_id = %s
                          AND web_snapshot_page_id IS NOT DISTINCT FROM %s::uuid
                          AND source_url IS NOT DISTINCT FROM %s
                          AND source_title IS NOT DISTINCT FROM %s
                          AND width IS NOT DISTINCT FROM %s
                          AND height IS NOT DISTINCT FROM %s
                          AND image_storage_path IS NOT DISTINCT FROM %s
                          AND text_content IS NOT DISTINCT FROM %s
                          AND artifact = %s
                        FOR UPDATE
                        """,
                        [
                            job.run_id,
                            page_number,
                            job.source_document_id,
                            web_snapshot_page_id,
                            source_url,
                            source_title,
                            width,
                            height,
                            image_storage_path,
                            text_content,
                            Jsonb(artifact),
                        ],
                    ).fetchone()
                    if page is None:
                        raise RuntimeError(
                            f"Immutable source-page evidence differs for run {job.run_id} page {page_number}."
                        )
                page_id = str(page["id"])
                layout_extractor = str(artifact.get("parser", "unknown-parser"))
                layout_confidence = artifact.get("confidence")
                page_layout_rows = conn.execute(
                    """
                    SELECT
                      id,
                      (
                        extractor_name = %s
                        AND extractor_version IS NOT DISTINCT FROM '0.1.0'
                        AND storage_path IS NULL
                        AND payload = %s
                        AND confidence IS NOT DISTINCT FROM %s
                      ) AS exact_match
                    FROM extraction_artifacts
                    WHERE ingestion_run_id = %s
                      AND source_page_id = %s
                      AND artifact_type = 'page_layout'
                    ORDER BY created_at ASC, id ASC
                    FOR UPDATE
                    """,
                    [
                        layout_extractor,
                        Jsonb(artifact),
                        layout_confidence,
                        job.run_id,
                        page_id,
                    ],
                ).fetchall()
                if page_layout_rows:
                    if len(page_layout_rows) != 1:
                        raise RuntimeError(
                            "Immutable page-layout evidence contains duplicate rows."
                        )
                    if page_layout_rows[0].get("exact_match") is not True:
                        raise RuntimeError(
                            f"Immutable page-layout evidence differs for source page {page_id}."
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
                            layout_extractor,
                            Jsonb(artifact),
                            layout_confidence,
                        ],
                    )

                tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
                for table_index, table_payload in enumerate(tables):
                    if not isinstance(table_payload, dict):
                        continue
                    rows = table_payload.get("rows") if isinstance(table_payload.get("rows"), list) else []
                    warnings = table_payload.get("warnings") if isinstance(table_payload.get("warnings"), list) else []
                    rendered_table_key = _safe_string(table_payload.get("renderedTableKey")) or f"page-{page_number}-table-{table_index}"
                    rendered_extractor = _safe_string(table_payload.get("extractor")) or "unknown-rendered-table-extractor"
                    rendered_extractor_version = _safe_string(table_payload.get("extractorVersion"))
                    orientation_degrees = int(table_payload.get("orientationDegrees") or 0)
                    stored_table_index = int(table_payload.get("tableIndex") or table_index)
                    bounding_box = table_payload.get("boundingBox") if isinstance(table_payload.get("boundingBox"), dict) else {}
                    rendered_confidence = _safe_number(table_payload.get("confidence"))
                    rendered_table = conn.execute(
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
                        ON CONFLICT (ingestion_run_id, source_page_id, rendered_table_key) DO NOTHING
                        RETURNING id
                        """,
                        [
                            job.run_id,
                            job.source_document_id,
                            page_id,
                            page_number,
                            rendered_table_key,
                            rendered_extractor,
                            rendered_extractor_version,
                            orientation_degrees,
                            stored_table_index,
                            Jsonb(bounding_box),
                            Jsonb(rows),
                            Jsonb(table_payload),
                            Jsonb(warnings),
                            rendered_confidence,
                        ],
                    ).fetchone()
                    if rendered_table is None:
                        rendered_table = conn.execute(
                            """
                            SELECT id
                            FROM rendered_page_tables
                            WHERE ingestion_run_id = %s
                              AND source_document_id = %s
                              AND source_page_id = %s
                              AND page_number = %s
                              AND rendered_table_key = %s
                              AND extractor_name = %s
                              AND extractor_version IS NOT DISTINCT FROM %s
                              AND orientation_degrees = %s
                              AND table_index = %s
                              AND bbox_json = %s
                              AND rows_json = %s
                              AND payload_json = %s
                              AND warnings = %s
                              AND confidence IS NOT DISTINCT FROM %s
                            FOR UPDATE
                            """,
                            [
                                job.run_id,
                                job.source_document_id,
                                page_id,
                                page_number,
                                rendered_table_key,
                                rendered_extractor,
                                rendered_extractor_version,
                                orientation_degrees,
                                stored_table_index,
                                Jsonb(bounding_box),
                                Jsonb(rows),
                                Jsonb(table_payload),
                                Jsonb(warnings),
                                rendered_confidence,
                            ],
                        ).fetchone()
                        if rendered_table is None:
                            raise RuntimeError(
                                f"Immutable rendered-table evidence differs for {rendered_table_key}."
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

    def write_runtime_review(
        self,
        *,
        job: IngestionJob,
        source_page_id: str,
        result: dict[str, Any],
        deterministic_candidate_count: int,
        deterministic_parser_version: str,
        staged: bool = False,
    ) -> str:
        from psycopg.types.json import Jsonb

        findings = [finding for finding in result.get("findings", []) if isinstance(finding, dict)]
        feedback_items = [item for item in result.get("deterministicFeedback", []) if isinstance(item, dict)]
        pass_recommendation = _safe_review_pass_recommendation(result.get("passRecommendation"))
        status = "failed" if staged else _runtime_review_status(result)
        summary_payload = _runtime_review_summary_payload(result, pass_recommendation)
        if staged:
            summary_payload["importState"] = "incomplete"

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
                        Jsonb(summary_payload),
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

    def finalize_runtime_review(self, review_id: str, result: dict[str, Any]) -> None:
        """Publish a staged review only after all source-bound evidence commits."""
        with self.connect() as conn:
            with conn.transaction():
                updated = conn.execute(
                    """
                    UPDATE llm_runtime_reviews
                    SET status = %s, summary_json = summary_json - 'importState', updated_at = now()
                    WHERE id = %s AND status = 'failed'
                    RETURNING id
                    """,
                    [_runtime_review_status(result), review_id],
                ).fetchone()
                if updated is None:
                    raise RuntimeError("Runtime review could not be finalized from its staged state.")

    def fail_runtime_review(self, review_id: str) -> None:
        """Keep an interrupted import as a non-blocking audit record."""
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE llm_runtime_reviews
                    SET status = 'failed', summary_json = summary_json || '{"importState":"incomplete"}'::jsonb,
                        updated_at = now()
                    WHERE id = %s
                    """,
                    [review_id],
                )
                conn.execute(
                    """
                    UPDATE llm_runtime_review_findings
                    SET status = 'rejected', rejected_at = COALESCE(rejected_at, now()), updated_at = now()
                    WHERE review_id = %s AND status = 'pending'
                    """,
                    [review_id],
                )
                conn.execute(
                    """
                    UPDATE deterministic_feedback_items
                    SET status = 'ignored', updated_at = now()
                    WHERE review_id = %s AND status = 'pending'
                    """,
                    [review_id],
                )
                conn.execute(
                    """
                    UPDATE parser_gap_evidence
                    SET human_status = 'rejected', updated_at = now()
                    WHERE review_id = %s AND human_status = 'pending'
                    """,
                    [review_id],
                )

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
        if self._workflow_claim is None or self._workflow_claim.task['input'].get('ingestionRunId')!=job.run_id:
            raise RuntimeError('Extraction control requires its workflow owner')
        with self.connect() as conn:
            with conn.transaction():
                counts = conn.execute("""SELECT r.page_count,r.next_page_number,
                    (SELECT count(*) FROM source_pages p WHERE p.ingestion_run_id=r.id) AS stored_pages
                    FROM ingestion_runs r WHERE r.id=%s""", [job.run_id]).fetchone()
                if not counts or counts['page_count'] is None or counts['stored_pages'] != counts['page_count'] or counts['next_page_number'] != counts['page_count'] + 1:
                    raise RuntimeError('Cannot complete extraction before every expected page is durable')
                # These successors and completion must survive or roll back
                # together. Previously targeted repair was queued after commit.
                self.enqueue_codex_job(workload='candidate_review', resource_type='ingestion_run', resource_id=job.run_id,
                    input_payload={'sourceDocumentId': job.source_document_id}, connection=conn)
                self.enqueue_codex_job(workload='targeted_repair', resource_type='ingestion_run', resource_id=job.run_id,
                    input_payload={'task': 'match_topo_labels', 'sourceDocumentId': job.source_document_id}, connection=conn)
                from .workflow import transition
                dependencies=[str(row['id']) for row in conn.execute("""SELECT id FROM workflow_tasks
                    WHERE run_id=%s AND kind IN ('source.extract','page.finalize')""",[self._workflow_claim.task['run_id']])]
                transition(conn,'enqueue',runId=self._workflow_claim.task['run_id'],key='topo-plan:'+job.run_id,
                    kind='source.topo_plan',executor='rockingest-candidate-review',serviceClass='background',
                    input={'ingestionRunId':job.run_id,'sourceDocumentId':job.source_document_id},dependencies=dependencies)
                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET status = 'completed', completed_at = now(), lease_expires_at = NULL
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
                if self._workflow_claim:
                    self._workflow_claim.finish(conn, {'ingestionRunId': job.run_id, 'sourceSha256': job.source_sha256,
                        'pages': counts['page_count']})
        self._release_workflow_claim()

    def fail_job(self, job: IngestionJob, message: str) -> None:
        if self._workflow_claim is None or self._workflow_claim.task['input'].get('ingestionRunId')!=job.run_id:
            raise RuntimeError('Extraction control requires its workflow owner')
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE ingestion_runs
                    SET status = 'failed', completed_at = now(), error_message = %s,
                        lease_expires_at = NULL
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
                if self._workflow_claim:
                    self._workflow_claim.defer(conn, 'deterministic_ingestion_failed', state='defective',
                        classification='defective', retry_seconds=300)
        self._release_workflow_claim()
