from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Mapping
from uuid import UUID

CodexWorkload = Literal["runtime_review", "candidate_review", "targeted_repair", "parser_patch"]
# Arrival order within a source remains stable. Across sources, a website's
# hundreds of page jobs must not consume every review slot before a later PDF.
# Start receipts survive interruption recovery, which clears job.started_at.
REVIEW_DISPATCH_CTE_SQL = """WITH review_dispatch AS MATERIALIZED (
  SELECT DISTINCT ON (p.ingestion_run_id) p.ingestion_run_id,e.occurred_at AS last_started,
    COALESCE((e.details_json->>'recovery')::boolean,served.input_json ? 'retryOfJobId') AS last_recovery
  FROM codex_runtime_events e JOIN codex_jobs served ON served.id=e.job_id
  JOIN source_pages p ON p.id=served.resource_id
  WHERE e.workload='runtime_review' AND e.event_type='start'
    AND served.workload='runtime_review' AND served.resource_type='source_page'
  ORDER BY p.ingestion_run_id,e.occurred_at DESC,e.id DESC
), review_arrivals AS MATERIALIZED (
  SELECT resource_id,min(LEAST(created_at,available_at)) AS first_queued_at FROM codex_jobs
  WHERE workload='runtime_review' AND resource_type='source_page' GROUP BY resource_id
)"""
REVIEW_DISPATCH_ORDER_SQL = """CASE WHEN workload='runtime_review' AND resource_type='source_page' THEN
  (SELECT last_started FROM review_dispatch WHERE ingestion_run_id=(
    SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id))
  END ASC NULLS FIRST,
  CASE WHEN workload='runtime_review' AND resource_type='source_page' THEN
    CASE WHEN ((attempt_count>0 OR input_json ? 'retryOfJobId') AND input_json->>'reviewContinuation' IS DISTINCT FROM 'true') = NOT COALESCE(
      (SELECT last_recovery FROM review_dispatch WHERE ingestion_run_id=(
        SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id)),false)
      THEN 0 ELSE 1 END ELSE 0 END,
  COALESCE((SELECT first_queued_at FROM review_arrivals WHERE resource_id=codex_jobs.resource_id),available_at),
  available_at ASC,created_at ASC,id ASC"""
ADJUDICATION_GATE_SQL = """(
  rockingest_automation_allowed()
  AND (workload NOT IN('runtime_review','candidate_review','targeted_repair','parser_patch') OR
    (rockingest_task_readiness(CASE WHEN workload='parser_patch' THEN 'parser_repair' ELSE workload END)->>'ready')::boolean)
  AND (workload<>'parser_patch' OR EXISTS(SELECT 1 FROM parser_gap_clusters c
    WHERE c.id=codex_jobs.resource_id AND c.fixture_readiness='ready'))
  AND (
    resource_type NOT IN ('ingestion_run','candidate','source_page','source_page_decision','fact_feedback')
    OR rockingest_cycle_allowed(CASE
      WHEN resource_type='ingestion_run' THEN resource_id
      WHEN resource_type='candidate' THEN (SELECT c.ingestion_run_id FROM candidate_entities c WHERE c.id=codex_jobs.resource_id)
      WHEN resource_type='source_page' THEN (SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id)
      WHEN resource_type='fact_feedback' THEN (SELECT ingestion_run_id FROM fact_feedback_batches WHERE id=codex_jobs.resource_id)
      WHEN resource_type='source_page_decision' THEN (SELECT d.cycle_id FROM source_page_decisions d WHERE d.id=codex_jobs.resource_id)
      ELSE NULL END))
  AND (
  workload NOT IN ('candidate_review','targeted_repair')
  OR (resource_type='training_campaign'
    AND EXISTS (SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id)
    AND NOT EXISTS (SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id
      AND NOT rockingest_page_adjudications_complete(td.latest_ingestion_run_id)))
  OR rockingest_page_adjudications_complete(CASE
    WHEN resource_type='ingestion_run' THEN resource_id
    WHEN resource_type='candidate' THEN (SELECT c.ingestion_run_id FROM candidate_entities c WHERE c.id=codex_jobs.resource_id)
    WHEN resource_type='fact_feedback' THEN (SELECT ingestion_run_id FROM fact_feedback_batches WHERE id=codex_jobs.resource_id)
      WHEN resource_type='source_page_decision' THEN (SELECT d.cycle_id FROM source_page_decisions d WHERE d.id=codex_jobs.resource_id)
    ELSE NULL END))
)"""


@dataclass(frozen=True)
class CodexJob:
    id: str
    workload: CodexWorkload
    resource_type: str
    resource_id: str
    attempt_count: int
    input_payload: dict[str, Any]


def sanitized_error_code(error: BaseException) -> str:
    typed_code = getattr(error, "error_code", None)
    if isinstance(typed_code, str) and (typed_code.startswith("agent_") or typed_code == "subscription_rate_limited"):
        return typed_code
    if typed_code in {"codex_invalid_output", "codex_invalid_source_fact", "codex_runtime_unavailable"}:
        return typed_code
    message = str(error).casefold()
    if any(marker in message for marker in (
        "not logged in", "login required", "authentication", "unauthorized", "forbidden",
        "invalid_grant", "account challenge", "account changed", "auth cache",
        "refresh_token", "access_token", "id_token",
    )):
        return "codex_auth_unavailable"
    if any(marker in message for marker in (
        "429", "rate limit", "rate_limit", "too many requests", "usage limit", "temporarily limited",
    )):
        return "subscription_rate_limited"
    if any(marker in message for marker in ("bwrap:", "permission denied", "operation not permitted", "no space left on device", "cannot allocate memory", "sandbox preflight")):
        return "codex_runtime_unavailable"
    if "timed out" in message or "timeout" in message:
        return "codex_timeout"
    if "host pressure" in message or "safe mode" in message:
        return "host_pressure"
    if "output" in message and ("large" in message or "limit" in message):
        return "codex_output_limit"
    return "codex_run_failed"


def retry_delay_seconds(error: BaseException, attempt_count: int) -> int:
    message = str(error)
    explicit = re.search(r"retry(?:-|\s+)after[:=\s]+([0-9]{1,6})", message, re.IGNORECASE)
    if explicit:
        return min(86_400, max(5, int(explicit.group(1))))
    return min(3_600, max(15, 15 * (2 ** min(max(attempt_count - 1, 0), 8))))


def _insert_event(
    conn: Any,
    *,
    event_type: str,
    status: str,
    workload: str | None = None,
    job_id: str | None = None,
    run_id: str | None = None,
    error_code: str | None = None,
    next_retry_at: datetime | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    from psycopg.types.json import Jsonb

    conn.execute(
        """
        INSERT INTO codex_runtime_events (
          workload, job_id, run_id, event_type, status, error_code,
          next_retry_at, details_json
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        [
            workload,
            job_id,
            run_id,
            event_type,
            status,
            error_code,
            next_retry_at,
            Jsonb(dict(details or {})),
        ],
    )


def record_readiness(database_url: str, *, ready: bool, error_code: str | None = None) -> None:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            desired_type = "readiness" if ready else "auth_failure"
            desired_status = "ready" if ready else "degraded"
            latest = conn.execute(
                """
                SELECT event_type, status, error_code
                FROM codex_runtime_events
                WHERE workload IS NULL
                  AND event_type IN ('readiness', 'auth_failure')
                ORDER BY occurred_at DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
            desired_error = None if ready else (error_code or "codex_auth_unavailable")
            if latest is not None and tuple(latest) == (desired_type, desired_status, desired_error):
                return
            _insert_event(
                conn,
                event_type=desired_type,
                status=desired_status,
                error_code=desired_error,
            )


def record_host_pressure_pause(database_url: str, workload: CodexWorkload) -> None:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            _insert_event(
                conn,
                workload=workload,
                event_type="host_pressure_pause",
                status="paused",
                error_code="host_pressure",
            )


def _source_scope(workload: CodexWorkload, source_document_id: str | None) -> tuple[str, list[str]]:
    if source_document_id is None:
        return "", []
    if workload != "runtime_review":
        raise ValueError("Source selection applies only to native page review")
    document = str(UUID(source_document_id))
    return """AND resource_type='source_page' AND EXISTS(SELECT 1 FROM source_pages scoped_page
        WHERE scoped_page.id=codex_jobs.resource_id AND scoped_page.source_document_id=%s)""", [document]


def next_job_id(database_url: str, workload: CodexWorkload, *, source_document_id: str | None = None) -> str | None:
    import psycopg
    from psycopg.rows import dict_row

    scope_sql, scope_values = _source_scope(workload, source_document_id)
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        with conn.transaction():
            if workload == "runtime_review":
                enqueue_automatic_review_recovery(conn)
            conn.execute(
                """
                UPDATE codex_jobs
                SET state = 'queued', next_retry_at = NULL, updated_at = now()
                WHERE workload = %s
                  AND state = 'rate_limited'
                  AND next_retry_at <= now()
                """,
                [workload],
            )
            row = conn.execute(
                f"""
                {REVIEW_DISPATCH_CTE_SQL}
                SELECT id::text
                FROM codex_jobs
                WHERE workload = %s
                  AND state = 'queued'
                  AND available_at <= now()
                  AND {ADJUDICATION_GATE_SQL}
                  {scope_sql}
                ORDER BY {REVIEW_DISPATCH_ORDER_SQL}
                LIMIT 1
                """,
                [workload, *scope_values],
            ).fetchone()
            return str(row["id"]) if row else None


def enqueue_automatic_review_recovery(conn: Any, *, timeout_only: bool | None = None) -> int:
    rows = conn.execute(
        """
        INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json,available_at,last_error_code)
        SELECT 'runtime_review','source_page',page_id,input_json,available_at,error_code
        FROM rockingest_review_recovery_candidates()
        WHERE (%s::boolean IS NULL OR (error_code IN('codex_timeout','agent_timeout'))=%s)
        ORDER BY available_at,page_id LIMIT 20
        ON CONFLICT(workload,resource_type,resource_id)
          WHERE state IN('queued','running','rate_limited') DO NOTHING
        RETURNING id, resource_id, available_at,last_error_code,
          input_json->>'retryOfJobId' AS previous_job_id
        """, [timeout_only, timeout_only]).fetchall()
    for row in rows:
        _insert_event(conn, workload="runtime_review", job_id=str(row["id"]),
            run_id=str(row["resource_id"]), event_type="next_retry", status="waiting",
            error_code=row.get("last_error_code"), next_retry_at=row["available_at"],
            details={"automatic": True, "retryOfJobId": row["previous_job_id"],
                     "policyVersion": "ai-extraction-review-v2"})
    # Persist one optional health notice per exhausted burst. The native queue
    # starts another bounded burst after a day without a reviewer action.
    exhausted = conn.execute("""
        SELECT j.id,j.resource_id,j.last_error_code,j.finished_at FROM codex_jobs j
        JOIN source_pages p ON p.id=j.resource_id
        WHERE j.workload='runtime_review' AND j.resource_type='source_page' AND j.state='failed'
          AND j.input_json->>'reviewRecoveryPolicy'='ai-extraction-review-v2'
          AND (j.input_json->>'automaticOutputRetry'='2' OR j.input_json->>'automaticTimeoutRetry'='3'
            OR j.input_json->>'reviewModelCalls'='6')
          AND rockingest_cycle_allowed(p.ingestion_run_id)
          AND NOT EXISTS(SELECT 1 FROM codex_jobs newer WHERE newer.workload=j.workload
            AND newer.resource_type=j.resource_type AND newer.resource_id=j.resource_id
            AND (newer.created_at,newer.id)>(j.created_at,j.id))
          AND NOT EXISTS(SELECT 1 FROM codex_runtime_events e WHERE e.job_id=j.id
            AND e.event_type='failure' AND e.details_json->>'recoveryExhausted'='true')
        LIMIT 20
        """).fetchall()
    for row in exhausted:
        _insert_event(conn, workload="runtime_review", job_id=str(row["id"]),
            run_id=str(row["resource_id"]), event_type="failure", status="failed",
            error_code=row["last_error_code"], details={"recoveryExhausted": True,
                "policyVersion": "ai-extraction-review-v2", "requiresMaintainerFix": False,
                "automaticRetryAt": (row['finished_at']+timedelta(days=1)).isoformat()})
    return len(rows)


def enqueue_automatic_timeout_retries(conn: Any) -> int:
    return enqueue_automatic_review_recovery(conn, timeout_only=True)


def enqueue_automatic_run_failure_retries(conn: Any) -> int:
    return enqueue_automatic_review_recovery(conn, timeout_only=False)


def review_input_sha256(database_url: str, page_id: str, *, job_id: str | None = None) -> str:
    import psycopg
    with psycopg.connect(database_url) as conn:
        value = conn.execute("SELECT rockingest_review_input_sha256(%s)", [page_id]).fetchone()
        if not value or not value[0]:
            raise RuntimeError("Review source page is unavailable")
        if job_id is not None:
            updated=conn.execute("""UPDATE codex_jobs SET input_json=input_json||jsonb_build_object(
                'reviewInputSha256',%s::text,'reviewRecoveryPolicy','ai-extraction-review-v2',
                'reviewModelCalls',CASE WHEN input_json->>'reviewRecoveryPolicy'='ai-extraction-review-v2'
                  AND input_json->>'reviewInputSha256'=%s THEN COALESCE(input_json->'reviewModelCalls','0'::jsonb) ELSE '0'::jsonb END),
                updated_at=now() WHERE id=%s AND state='running'""",[value[0],value[0],job_id])
            if updated.rowcount != 1:
                raise RuntimeError("Review source snapshot lost its running job")
        return str(value[0])


def start_review_model_call(database_url: str, job_id: str) -> None:
    import psycopg
    from .review_response import ReviewResponseError
    with psycopg.connect(database_url) as conn:
        row=conn.execute("""UPDATE codex_jobs SET input_json=jsonb_set(input_json,'{reviewModelCalls}',
            to_jsonb(COALESCE((input_json->>'reviewModelCalls')::int,0)+1))
              ||'{"reviewModelCallInFlight":true}'::jsonb,updated_at=now()
            WHERE id=%s AND state='running' AND COALESCE((input_json->>'reviewModelCalls')::int,0)<6
            RETURNING id""",[job_id]).fetchone()
        if row is None:
            raise ReviewResponseError("The automatic review model call budget is exhausted")


def finish_review_model_call(database_url: str, job_id: str) -> None:
    """Retain the output budget charge once the subprocess returns a response."""
    import psycopg
    with psycopg.connect(database_url) as conn:
        row=conn.execute("""UPDATE codex_jobs SET input_json=input_json-'reviewModelCallInFlight',updated_at=now()
            WHERE id=%s AND state='running' RETURNING id""",[job_id]).fetchone()
        if row is None:
            raise RuntimeError("Review model response lost its running job")


def claim_job(database_url: str, workload: CodexWorkload, *, source_document_id: str | None = None) -> CodexJob | None:
    import psycopg
    from psycopg.rows import dict_row

    scope_sql, scope_values = _source_scope(workload, source_document_id)
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        with conn.transaction():
            row = conn.execute(
                f"""
                {REVIEW_DISPATCH_CTE_SQL}
                SELECT id, workload, resource_type, resource_id, attempt_count, input_json
                FROM codex_jobs
                WHERE workload = %s
                  AND state = 'queued'
                  AND available_at <= now()
                  AND {ADJUDICATION_GATE_SQL}
                  {scope_sql}
                ORDER BY {REVIEW_DISPATCH_ORDER_SQL}
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                [workload, *scope_values],
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE codex_jobs
                SET state = 'running',
                    input_json=input_json-'reviewContinuation',
                    attempt_count = attempt_count + 1,
                    started_at = now(),
                    finished_at = NULL,
                    next_retry_at = NULL,
                    last_error_code = NULL,
                    updated_at = now()
                WHERE id = %s
                """,
                [row["id"]],
            )
            _insert_event(
                conn,
                workload=str(row["workload"]),
                job_id=str(row["id"]),
                run_id=str(row["resource_id"]),
                event_type="start",
                status="running",
                details={"resourceType": str(row["resource_type"]),
                         "recovery": (int(row['attempt_count']) > 0 or 'retryOfJobId' in (row['input_json'] or {}))
                         and (row['input_json'] or {}).get('reviewContinuation') is not True},
            )
            payload = row["input_json"] if isinstance(row["input_json"], dict) else {}
            return CodexJob(
                id=str(row["id"]),
                workload=str(row["workload"]),  # type: ignore[arg-type]
                resource_type=str(row["resource_type"]),
                resource_id=str(row["resource_id"]),
                attempt_count=int(row["attempt_count"]) + 1,
                input_payload=payload,
            )


def succeed_job(database_url: str, job: CodexJob, *, details: Mapping[str, Any] | None = None,
                review_receipt: Mapping[str, Any] | None = None) -> None:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            if job.workload == "runtime_review":
                if review_receipt is None:
                    raise RuntimeError("AI Extraction Review cannot succeed without a native completion receipt")
                receipt = conn.execute("""
                    INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,
                      ingestion_run_id,source_page_id,parser_version,validator_version,
                      input_sha256,context_sha256,result_sha256)
                    SELECT %s,rr.id,rr.source_document_id,rr.ingestion_run_id,rr.source_page_id,%s,
                      'ai-extraction-review-v2',%s,%s,
                      encode(sha256(convert_to((a.payload->'result')::text,'UTF8')),'hex')
                    FROM llm_runtime_reviews rr JOIN extraction_artifacts a
                      ON a.artifact_type='llm_runtime_review' AND a.payload->>'reviewId'=rr.id::text
                      AND a.source_page_id=rr.source_page_id AND a.ingestion_run_id=rr.ingestion_run_id
                    WHERE rr.id=%s AND rr.source_page_id=%s RETURNING id
                    """, [job.id, review_receipt["parserVersion"], review_receipt["inputSha256"],
                        review_receipt["contextSha256"], review_receipt["reviewId"], job.resource_id]).fetchone()
                if not receipt:
                    raise RuntimeError("Review completion receipt could not be issued")
            updated = conn.execute(
                """
                UPDATE codex_jobs
                SET input_json=input_json-'reviewModelCallInFlight',
                    state = 'succeeded', finished_at = now(), updated_at = now()
                WHERE id = %s AND state = 'running'
                """,
                [job.id],
            )
            if updated.rowcount != 1:
                raise RuntimeError("Codex job lost its running-state claim.")
            _insert_event(
                conn,
                workload=job.workload,
                job_id=job.id,
                run_id=job.resource_id,
                event_type="success",
                status="succeeded",
                details=details,
            )


def fail_job(database_url: str, job: CodexJob, error: BaseException, *,
             details: Mapping[str, Any] | None = None) -> str:
    import psycopg

    code = sanitized_error_code(error)
    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE codex_jobs
                SET input_json=input_json-'reviewModelCallInFlight',
                    state = 'failed', finished_at = now(), last_error_code = %s, updated_at = now()
                WHERE id = %s AND state = 'running'
                """,
                [code, job.id],
            )
            _insert_event(
                conn,
                workload=job.workload,
                job_id=job.id,
                run_id=job.resource_id,
                event_type="auth_failure" if code == "codex_auth_unavailable" else "failure",
                status="failed" if code != "codex_auth_unavailable" else "degraded",
                error_code=code,
                details=details,
            )
    return code


def rate_limit_job(database_url: str, job: CodexJob, error: BaseException) -> datetime:
    import psycopg

    delay = retry_delay_seconds(error, job.attempt_count)
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE codex_jobs
                SET input_json=(CASE WHEN workload='runtime_review' AND input_json->>'reviewModelCallInFlight'='true'
                      THEN jsonb_set(input_json,'{reviewModelCalls}',to_jsonb(GREATEST(0,(input_json->>'reviewModelCalls')::int-1)))
                      ELSE input_json END)-'reviewModelCallInFlight', state = 'rate_limited',
                    available_at = %s,
                    next_retry_at = %s,
                    started_at = NULL,
                    finished_at = NULL,
                    last_error_code = 'subscription_rate_limited',
                    updated_at = now()
                WHERE id = %s AND state = 'running'
                """,
                [retry_at, retry_at, job.id],
            )
            _insert_event(
                conn,
                workload=job.workload,
                job_id=job.id,
                run_id=job.resource_id,
                event_type="rate_limited",
                status="waiting",
                error_code="subscription_rate_limited",
                next_retry_at=retry_at,
            )
            _insert_event(
                conn,
                workload=job.workload,
                job_id=job.id,
                run_id=job.resource_id,
                event_type="next_retry",
                status="waiting",
                next_retry_at=retry_at,
            )
    return retry_at


def defer_job_for_auth(database_url: str, job: CodexJob, error: BaseException) -> datetime:
    """Keep claimed model work durable until the same subscription is ready."""

    import psycopg

    delay = retry_delay_seconds(error, job.attempt_count)
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            updated = conn.execute(
                """
                UPDATE codex_jobs
                SET input_json=(CASE WHEN workload='runtime_review' AND input_json->>'reviewModelCallInFlight'='true'
                      THEN jsonb_set(input_json,'{reviewModelCalls}',to_jsonb(GREATEST(0,(input_json->>'reviewModelCalls')::int-1)))
                      ELSE input_json END)-'reviewModelCallInFlight', state = 'queued',
                    available_at = %s,
                    started_at = NULL,
                    finished_at = NULL,
                    next_retry_at = NULL,
                    last_error_code = 'codex_auth_unavailable',
                    updated_at = now()
                WHERE id = %s AND state = 'running'
                """,
                [retry_at, job.id],
            )
            if updated.rowcount != 1:
                raise RuntimeError("Codex job lost its running-state claim.")
            _insert_event(
                conn,
                workload=job.workload,
                job_id=job.id,
                run_id=job.resource_id,
                event_type="auth_failure",
                status="degraded",
                error_code="codex_auth_unavailable",
            )
            _insert_event(
                conn,
                workload=job.workload,
                job_id=job.id,
                run_id=job.resource_id,
                event_type="next_retry",
                status="waiting",
                next_retry_at=retry_at,
            )
    return retry_at



def defer_job_for_runtime(database_url: str, job: CodexJob, code: str, *, refund_model_call: bool = False) -> datetime:
    import psycopg
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=60)
    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            updated = conn.execute("""UPDATE codex_jobs SET input_json=(CASE WHEN %s AND input_json->>'reviewModelCallInFlight'='true'
                THEN jsonb_set(input_json,'{reviewModelCalls}',to_jsonb(GREATEST(0,(input_json->>'reviewModelCalls')::int-1))) ELSE input_json END)-'reviewModelCallInFlight',
                state='queued',available_at=%s,
                started_at=NULL,finished_at=NULL,next_retry_at=NULL,last_error_code=%s,updated_at=now()
                WHERE id=%s AND state='running'""", [refund_model_call, retry_at, code, job.id])
            if updated.rowcount != 1:
                raise RuntimeError("Codex job lost its running-state claim")
            _insert_event(conn, workload=job.workload,job_id=job.id,run_id=job.resource_id,
                event_type="next_retry",status="waiting",error_code=code,next_retry_at=retry_at)
    return retry_at

def requeue_interrupted_jobs(database_url: str, workload: CodexWorkload) -> int:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            if workload == "runtime_review":
                from .heavy_job import INGESTION_WORK_ADVISORY_LOCK
                if not conn.execute("SELECT pg_try_advisory_xact_lock(%s)",
                                    [INGESTION_WORK_ADVISORY_LOCK]).fetchone()[0]:
                    return 0
            rows = conn.execute(
                """
                UPDATE codex_jobs
                SET input_json=(CASE WHEN workload='runtime_review' AND input_json->>'reviewModelCallInFlight'='true'
                      THEN jsonb_set(input_json,'{reviewModelCalls}',to_jsonb(GREATEST(0,(input_json->>'reviewModelCalls')::int-1)))
                      ELSE input_json END)-'reviewModelCallInFlight',
                    state = 'queued',
                    available_at = now(),
                    started_at = NULL,
                    finished_at = NULL,
                    next_retry_at = NULL,
                    last_error_code = 'controller_restarted',
                    updated_at = now()
                WHERE workload = %s AND state = 'running'
                RETURNING id, resource_id
                """,
                [workload],
            ).fetchall()
            for row in rows:
                _insert_event(
                    conn,
                    workload=workload,
                    job_id=str(row[0]),
                    run_id=str(row[1]),
                    event_type="failure",
                    status="failed",
                    error_code="controller_restarted",
                )
            return len(rows)
