from __future__ import annotations

from . import workflow

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal, Mapping
from uuid import UUID

CodexWorkload = Literal["runtime_review", "candidate_review", "targeted_repair", "parser_patch"]
EXECUTORS = {'runtime_review':'rockingest-runtime-review','candidate_review':'rockingest-candidate-review',
             'targeted_repair':'rockingest-candidate-review','parser_patch':'rockingest-automation'}

@dataclass(frozen=True)
class CodexJob:
    id: str
    workload: CodexWorkload
    resource_type: str
    resource_id: str
    attempt_count: int
    input_payload: dict[str, Any]
    workflow_claim: Any = None
    workflow_context: Any = None
    workflow_binding: Any = None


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
    typed_delay=getattr(error,'retry_after_seconds',None)
    if type(typed_delay) is int and typed_delay>0:
        return max(5,min(86_400,typed_delay))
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

    with workflow.connection(database_url) as conn:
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

    with workflow.connection(database_url) as conn:
        with conn.transaction():
            _insert_event(
                conn,
                workload=workload,
                event_type="host_pressure_pause",
                status="paused",
                error_code="host_pressure",
            )


def next_job_id(database_url: str, workload: CodexWorkload, *, source_document_id: str | None = None) -> str | None:
    if source_document_id is not None:
        if workload!='runtime_review': raise ValueError('Source selection applies only to native page review')
        source_document_id=str(UUID(source_document_id))
    task=workflow.peek(workflow.Database(database_url),EXECUTORS[workload],'background',
        kind='codex.'+workload,source_document_id=source_document_id)
    return task['input']['jobId'] if task else None


def enqueue_automatic_review_recovery(conn: Any, *, timeout_only: bool | None = None) -> int:
    # Recovery is a transition on the same durable task. Historical failed jobs
    # must be explicitly cut over; a new queue row cannot erase their failure.
    return workflow.transition(conn,'reconcile')['released']


def enqueue_automatic_timeout_retries(conn: Any) -> int:
    return enqueue_automatic_review_recovery(conn)


def enqueue_automatic_run_failure_retries(conn: Any) -> int:
    return enqueue_automatic_review_recovery(conn)


def review_input_sha256(database_url: str, page_id: str, *, job_id: str | None = None) -> str:
    import psycopg
    with workflow.connection(database_url) as conn:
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
    with workflow.connection(database_url) as conn:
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
    with workflow.connection(database_url) as conn:
        row=conn.execute("""UPDATE codex_jobs SET input_json=input_json-'reviewModelCallInFlight',updated_at=now()
            WHERE id=%s AND state='running' RETURNING id""",[job_id]).fetchone()
        if row is None:
            raise RuntimeError("Review model response lost its running job")


def claim_job(database_url: str, workload: CodexWorkload, *, source_document_id: str | None = None) -> CodexJob | None:
    from psycopg.rows import dict_row
    db=workflow.Database(database_url)
    task=workflow.peek(db,EXECUTORS[workload],'background',kind='codex.'+workload,
        source_document_id=str(UUID(source_document_id)) if source_document_id else None)
    if not task: return None
    context=workflow.claim(db,EXECUTORS[workload],'background',task_id=task['id'],lease_seconds=900)
    owned=context.__enter__()
    if owned is None:
        context.__exit__(None,None,None)
        return None
    try:
        with db.connect() as conn:
            owned.require(conn)
            row=conn.execute("""UPDATE codex_jobs SET state='running',input_json=(input_json-'reviewContinuation')||
                CASE WHEN workload='runtime_review' THEN jsonb_build_object('reviewModelCalls',0,
                  'reviewBudgetPolicy','bounded-allocation-v1','reviewBudgetAllocation',attempt_count+1) ELSE '{}'::jsonb END,
                attempt_count=attempt_count+1,started_at=now(),finished_at=NULL,next_retry_at=NULL,
                last_error_code=NULL,updated_at=now() WHERE id=%s AND workflow_task_id=%s RETURNING *""",
                [task['input']['jobId'],task['id']]).fetchone()
            if row is None: raise RuntimeError('Workflow review job is missing')
            _insert_event(conn,workload=workload,job_id=str(row['id']),run_id=str(row['resource_id']),
                event_type='start',status='running',details={'resourceType':row['resource_type'],'workflowTaskId':task['id']})
        binding=workflow.bind_claim(owned)
        return CodexJob(id=str(row['id']),workload=workload,resource_type=row['resource_type'],
            resource_id=str(row['resource_id']),attempt_count=row['attempt_count'],input_payload=row['input_json'],
            workflow_claim=owned,workflow_context=context,workflow_binding=binding)
    except BaseException:
        context.__exit__(None,None,None)
        raise


def release_job(job: CodexJob) -> None:
    if job.workflow_binding is not None:
        workflow.unbind_claim(job.workflow_binding)
        object.__setattr__(job,'workflow_binding',None)
        job.workflow_context.__exit__(None,None,None)


def succeed_job(database_url: str, job: CodexJob, *, details: Mapping[str, Any] | None = None,
                review_receipt: Mapping[str, Any] | None = None, successor: Callable[[], Any] | None = None) -> None:
    import psycopg

    with workflow.output_transaction(database_url,job.workflow_claim) as conn:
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
            if successor:
                successor()
            job.workflow_claim.finish(conn,{'jobId':job.id,'reviewReceipt':dict(review_receipt or {}),'details':dict(details or {})})
    release_job(job)


def fail_job(database_url: str, job: CodexJob, error: BaseException, *,
             details: Mapping[str, Any] | None = None) -> str:
    import psycopg
    from psycopg.types.json import Jsonb
    from .review_recovery import failure_context

    code = sanitized_error_code(error)
    recovery = failure_context((details or {}).get('diagnostic'), job.input_payload.get('reviewRecovery')) \
        if job.workload == 'runtime_review' else None
    with workflow.output_transaction(database_url,job.workflow_claim) as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE codex_jobs
                SET input_json=(input_json-'reviewModelCallInFlight') || %s::jsonb,
                    state = 'queued', started_at = NULL, finished_at = NULL,
                    next_retry_at = NULL, last_error_code = %s, updated_at = now()
                WHERE id = %s AND state = 'running'
                """,
                [Jsonb({'reviewRecovery': recovery} if recovery else {}), code, job.id],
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
            job.workflow_claim.defer(conn,code,state='defective',classification='defective',retry_seconds=300)
    release_job(job)
    return code


def rate_limit_job(database_url: str, job: CodexJob, error: BaseException) -> datetime:
    import psycopg

    delay = retry_delay_seconds(error, job.attempt_count)
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    with workflow.output_transaction(database_url,job.workflow_claim) as conn:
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
            job.workflow_claim.defer(conn,'subscription_rate_limited',state='retrying',classification='working',retry_seconds=delay)
    release_job(job)
    return retry_at


def defer_job_for_auth(database_url: str, job: CodexJob, error: BaseException) -> datetime:
    """Keep claimed model work durable until the same subscription is ready."""

    import psycopg

    delay = retry_delay_seconds(error, job.attempt_count)
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    with workflow.output_transaction(database_url,job.workflow_claim) as conn:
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
            job.workflow_claim.defer(conn,'codex_auth_unavailable',state='external',classification='external',retry_seconds=delay)
    release_job(job)
    return retry_at



def defer_job_for_runtime(database_url: str, job: CodexJob, code: str, *, refund_model_call: bool = False) -> datetime:
    import psycopg
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=60)
    with workflow.output_transaction(database_url,job.workflow_claim) as conn:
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
            job.workflow_claim.defer(conn,code,state='retrying' if code=='host_pressure' else 'defective',
                classification='working' if code=='host_pressure' else 'defective',retry_seconds=60)
    release_job(job)
    return retry_at

def requeue_interrupted_jobs(database_url: str, workload: CodexWorkload) -> int:
    with workflow.connection(database_url) as conn:
        return workflow.transition(conn,'reconcile')['released']
