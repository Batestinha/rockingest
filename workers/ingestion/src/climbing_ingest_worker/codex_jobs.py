from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Mapping

CodexWorkload = Literal["runtime_review", "candidate_review", "targeted_repair", "parser_patch"]
ADJUDICATION_GATE_SQL = """(
  rockingest_automation_allowed()
  AND (
    resource_type NOT IN ('ingestion_run','candidate','source_page','source_page_decision')
    OR rockingest_cycle_allowed(CASE
      WHEN resource_type='ingestion_run' THEN resource_id
      WHEN resource_type='candidate' THEN (SELECT c.ingestion_run_id FROM candidate_entities c WHERE c.id=codex_jobs.resource_id)
      WHEN resource_type='source_page' THEN (SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id)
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


def next_job_id(database_url: str, workload: CodexWorkload) -> str | None:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        with conn.transaction():
            if workload == "runtime_review":
                enqueue_automatic_timeout_retries(conn)
                enqueue_automatic_run_failure_retries(conn)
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
                SELECT id::text
                FROM codex_jobs
                WHERE workload = %s
                  AND state = 'queued'
                  AND available_at <= now()
                  AND {ADJUDICATION_GATE_SQL}
                ORDER BY available_at ASC, created_at ASC, id ASC
                LIMIT 1
                """,
                [workload],
            ).fetchone()
            return str(row["id"]) if row else None


def enqueue_automatic_timeout_retries(conn: Any) -> int:
    """Append bounded retries for the latest timed-out review of active pages.

    A terminal failure remains in the audit trail. The unique live-job index
    resolves races with a human retry or another worker.
    """
    rows = conn.execute(
        """
        WITH latest_timeout AS (
          SELECT j.id, j.resource_id, j.input_json, j.finished_at,
            CASE
              WHEN NOT (j.input_json ? 'automaticTimeoutRetry') THEN 0
              WHEN j.input_json->>'automaticTimeoutRetry' ~ '^[0-2]$'
                THEN (j.input_json->>'automaticTimeoutRetry')::integer
              ELSE 3
            END AS retry_count
          FROM codex_jobs j
          JOIN source_pages p ON p.id = j.resource_id
          JOIN ingestion_runs r ON r.id = p.ingestion_run_id
          WHERE j.workload = 'runtime_review' AND j.resource_type = 'source_page'
            AND j.state = 'failed' AND j.last_error_code = 'codex_timeout'
            AND r.status IN ('queued', 'processing', 'completed')
            AND p.page_number < r.next_page_number AND p.image_storage_path IS NOT NULL
            AND rockingest_automation_allowed()
            AND rockingest_cycle_allowed(p.ingestion_run_id)
            AND NOT EXISTS (
              SELECT 1 FROM codex_jobs newer
              WHERE newer.workload = j.workload AND newer.resource_type = j.resource_type
                AND newer.resource_id = j.resource_id
                AND (newer.created_at, newer.id) > (j.created_at, j.id)
            )
        )
        INSERT INTO codex_jobs(workload, resource_type, resource_id, input_json,
          available_at, last_error_code)
        SELECT 'runtime_review', 'source_page', resource_id,
          input_json || jsonb_build_object('retryOfJobId', id,
            'automaticTimeoutRetry', retry_count + 1),
          GREATEST(now(), finished_at + (60 * (1 << retry_count)) * interval '1 second'),
          'codex_timeout'
        FROM latest_timeout WHERE retry_count < 3
        ORDER BY finished_at, id LIMIT 20
        ON CONFLICT(workload, resource_type, resource_id)
          WHERE state IN ('queued', 'running', 'rate_limited') DO NOTHING
        RETURNING id, resource_id, available_at,
          input_json->>'retryOfJobId' AS previous_job_id
        """
    ).fetchall()
    for row in rows:
        _insert_event(
            conn,
            workload="runtime_review",
            job_id=str(row["id"]),
            run_id=str(row["resource_id"]),
            event_type="next_retry",
            status="waiting",
            error_code="codex_timeout",
            next_retry_at=row["available_at"],
            details={"automatic": True, "retryOfJobId": str(row["previous_job_id"])},
        )
    return len(rows)


def enqueue_automatic_run_failure_retries(conn: Any) -> int:
    """Give the latest failed page one fresh, source-bound model attempt.

    This also recovers existing generic failures after a model-output repair is
    released. A second generic failure is terminal until its cause is fixed.
    """
    rows = conn.execute(
        """
        WITH latest_failure AS (
          SELECT j.id, j.resource_id, j.input_json, j.finished_at
          FROM codex_jobs j
          JOIN source_pages p ON p.id = j.resource_id
          JOIN ingestion_runs r ON r.id = p.ingestion_run_id
          WHERE j.workload = 'runtime_review' AND j.resource_type = 'source_page'
            AND j.state = 'failed' AND j.last_error_code = 'codex_run_failed'
            AND NOT (j.input_json ? 'automaticRunFailureRetry')
            AND r.status IN ('queued', 'processing', 'completed')
            AND p.page_number < r.next_page_number AND p.image_storage_path IS NOT NULL
            AND rockingest_automation_allowed()
            AND rockingest_cycle_allowed(p.ingestion_run_id)
            AND NOT EXISTS (
              SELECT 1 FROM codex_jobs newer
              WHERE newer.workload = j.workload AND newer.resource_type = j.resource_type
                AND newer.resource_id = j.resource_id
                AND (newer.created_at, newer.id) > (j.created_at, j.id)
            )
        )
        INSERT INTO codex_jobs(workload, resource_type, resource_id, input_json,
          available_at, last_error_code)
        SELECT 'runtime_review', 'source_page', resource_id,
          input_json || jsonb_build_object('retryOfJobId', id,
            'automaticRunFailureRetry', 1),
          GREATEST(now(), finished_at + interval '5 minutes'),
          'codex_run_failed'
        FROM latest_failure ORDER BY finished_at, id LIMIT 10
        ON CONFLICT(workload, resource_type, resource_id)
          WHERE state IN ('queued', 'running', 'rate_limited') DO NOTHING
        RETURNING id, resource_id, available_at,
          input_json->>'retryOfJobId' AS previous_job_id
        """
    ).fetchall()
    for row in rows:
        _insert_event(
            conn,
            workload="runtime_review",
            job_id=str(row["id"]),
            run_id=str(row["resource_id"]),
            event_type="next_retry",
            status="waiting",
            error_code="codex_run_failed",
            next_retry_at=row["available_at"],
            details={"automatic": True, "retryOfJobId": str(row["previous_job_id"])},
        )
    return len(rows)


def claim_job(database_url: str, workload: CodexWorkload) -> CodexJob | None:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        with conn.transaction():
            row = conn.execute(
                f"""
                SELECT id, workload, resource_type, resource_id, attempt_count, input_json
                FROM codex_jobs
                WHERE workload = %s
                  AND state = 'queued'
                  AND available_at <= now()
                  AND {ADJUDICATION_GATE_SQL}
                ORDER BY available_at ASC, created_at ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                [workload],
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE codex_jobs
                SET state = 'running',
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
                details={"resourceType": str(row["resource_type"])},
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


def succeed_job(database_url: str, job: CodexJob, *, details: Mapping[str, Any] | None = None) -> None:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            updated = conn.execute(
                """
                UPDATE codex_jobs
                SET state = 'succeeded', finished_at = now(), updated_at = now()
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


def fail_job(database_url: str, job: CodexJob, error: BaseException) -> str:
    import psycopg

    code = sanitized_error_code(error)
    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE codex_jobs
                SET state = 'failed', finished_at = now(), last_error_code = %s, updated_at = now()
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
                SET state = 'rate_limited',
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
                SET state = 'queued',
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


def requeue_interrupted_jobs(database_url: str, workload: CodexWorkload) -> int:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            rows = conn.execute(
                """
                UPDATE codex_jobs
                SET state = 'queued',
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
