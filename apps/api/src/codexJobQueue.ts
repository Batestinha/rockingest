import type { Pool, PoolClient } from "pg";

export type CodexWorkload = "runtime_review" | "candidate_review" | "targeted_repair" | "parser_patch";

export interface CodexJob {
  id: string;
  workload: CodexWorkload;
  resourceType: string;
  resourceId: string;
  attemptCount: number;
  input: Record<string, unknown>;
}

type Queryable = Pick<Pool | PoolClient, "query">;

// Keep the Python page-review consumer and native queue helpers fair between
// sources. Immutable start receipts retain dispatch history after interruption.
const REVIEW_DISPATCH_CTE_SQL = `WITH review_dispatch AS MATERIALIZED (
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
)`;
const REVIEW_DISPATCH_ORDER_SQL = `CASE WHEN workload='runtime_review' AND resource_type='source_page' THEN
  (SELECT last_started FROM review_dispatch WHERE ingestion_run_id=(
    SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id))
  END ASC NULLS FIRST,
  CASE WHEN workload='runtime_review' AND resource_type='source_page' THEN
    CASE WHEN ((attempt_count>0 OR input_json ? 'retryOfJobId') AND input_json->>'reviewContinuation' IS DISTINCT FROM 'true') = NOT COALESCE(
      (SELECT last_recovery FROM review_dispatch WHERE ingestion_run_id=(
        SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id)),false)
      THEN 0 ELSE 1 END ELSE 0 END,
  COALESCE((SELECT first_queued_at FROM review_arrivals WHERE resource_id=codex_jobs.resource_id),available_at),
  available_at ASC,created_at ASC,id ASC`;

// Both claim and peek use the database authority so a failed review or pending
// targeted re-OCR cannot release candidate work prematurely.
export const CODEX_ADJUDICATION_GATE_SQL = `(
  rockingest_automation_allowed()
  AND (workload NOT IN('runtime_review','candidate_review','targeted_repair','parser_patch') OR
    (rockingest_task_readiness(CASE WHEN workload='parser_patch' THEN 'parser_repair' ELSE workload END)->>'ready')::boolean)
  AND (workload<>'parser_patch' OR EXISTS(SELECT 1 FROM parser_gap_clusters c
    WHERE c.id=codex_jobs.resource_id AND c.fixture_readiness='ready'))
  AND (resource_type NOT IN ('ingestion_run','candidate','source_page','source_page_decision','fact_feedback')
    OR rockingest_cycle_allowed(CASE
      WHEN resource_type='ingestion_run' THEN resource_id
      WHEN resource_type='candidate' THEN (SELECT c.ingestion_run_id FROM candidate_entities c WHERE c.id=codex_jobs.resource_id)
      WHEN resource_type='source_page' THEN (SELECT p.ingestion_run_id FROM source_pages p WHERE p.id=codex_jobs.resource_id)
      WHEN resource_type='fact_feedback' THEN (SELECT ingestion_run_id FROM fact_feedback_batches WHERE id=codex_jobs.resource_id)
      WHEN resource_type='source_page_decision' THEN (SELECT d.cycle_id FROM source_page_decisions d WHERE d.id=codex_jobs.resource_id)
      ELSE NULL END))
  AND (
  workload NOT IN ('candidate_review','targeted_repair')
  OR (resource_type = 'training_campaign'
    AND EXISTS (SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id)
    AND NOT EXISTS (SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id
      AND NOT rockingest_page_adjudications_complete(td.latest_ingestion_run_id)))
  OR rockingest_page_adjudications_complete(CASE
    WHEN resource_type = 'ingestion_run' THEN resource_id
    WHEN resource_type = 'candidate' THEN (SELECT c.ingestion_run_id FROM candidate_entities c WHERE c.id=codex_jobs.resource_id)
    WHEN resource_type = 'fact_feedback' THEN (SELECT ingestion_run_id FROM fact_feedback_batches WHERE id=codex_jobs.resource_id)
    WHEN resource_type = 'source_page_decision' THEN (SELECT d.cycle_id FROM source_page_decisions d WHERE d.id=codex_jobs.resource_id)
    ELSE NULL END)
)
)`;

const REPAIR_TASKS = new Set([
  "classify_page_regions", "extract_route_candidates", "extract_access_and_hazards",
  "extract_approach_and_parking", "match_topo_labels", "diagnose_refusal", "repair_fact_feedback"
]);

export function codexRepairTask(job: CodexJob): string | null {
  if (job.workload !== "targeted_repair") return null;
  const task = job.input.task;
  if (typeof task !== "string" || !REPAIR_TASKS.has(task)) throw new Error("Targeted repair requires an allowlisted input_json task.");
  return task;
}

export function codexErrorCode(error: unknown): string {
  const message = (error instanceof Error ? error.message : String(error)).toLowerCase();
  if (/^agent_[a-z_]+$|^subscription_rate_limited$/u.test(message)) return message;
  if ([
    "not logged in", "login required", "authentication", "unauthorized", "forbidden",
    "invalid_grant", "account challenge", "account changed", "auth cache",
    "refresh_token", "access_token", "id_token"
  ].some((marker) => message.includes(marker))) return "codex_auth_unavailable";
  if (["429", "rate limit", "rate_limit", "too many requests", "usage limit", "temporarily limited"]
    .some((marker) => message.includes(marker))) return "subscription_rate_limited";
  if (message.includes("timed out") || message.includes("timeout")) return "codex_timeout";
  if (message.includes("host pressure") || message.includes("safe mode")) return "host_pressure";
  if (message.includes("output") && (message.includes("large") || message.includes("limit"))) {
    return "codex_output_limit";
  }
  return "codex_run_failed";
}

export function codexRetryDelaySeconds(error: unknown, attemptCount: number): number {
  const message = error instanceof Error ? error.message : String(error);
  const explicit = /retry(?:-|\s+)after[:=\s]+([0-9]{1,6})/iu.exec(message);
  if (explicit?.[1]) return Math.min(86_400, Math.max(5, Number(explicit[1])));
  return Math.min(3_600, Math.max(15, 15 * (2 ** Math.min(Math.max(attemptCount - 1, 0), 8))));
}

async function event(input: {
  database: Queryable;
  eventType: string;
  status: string;
  workload?: CodexWorkload;
  jobId?: string;
  runId?: string;
  errorCode?: string;
  nextRetryAt?: Date;
  details?: Record<string, unknown>;
}): Promise<void> {
  await input.database.query(
    `
      INSERT INTO codex_runtime_events (
        workload, job_id, run_id, event_type, status, error_code,
        next_retry_at, details_json
      ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
    `,
    [
      input.workload ?? null,
      input.jobId ?? null,
      input.runId ?? null,
      input.eventType,
      input.status,
      input.errorCode ?? null,
      input.nextRetryAt ?? null,
      input.details ?? {}
    ]
  );
}

export async function recordCodexReadiness(
  database: Queryable,
  ready: boolean,
  errorCode = "codex_auth_unavailable"
): Promise<void> {
  const desiredType = ready ? "readiness" : "auth_failure";
  const desiredStatus = ready ? "ready" : "degraded";
  const desiredError = ready ? null : errorCode;
  const latest = await database.query<{ eventType: string; status: string; errorCode: string | null }>(
    `
      SELECT event_type AS "eventType", status, error_code AS "errorCode"
      FROM codex_runtime_events
      WHERE workload IS NULL AND event_type IN ('readiness', 'auth_failure')
      ORDER BY occurred_at DESC, id DESC
      LIMIT 1
    `
  );
  if (
    latest.rows[0]?.eventType === desiredType
    && latest.rows[0]?.status === desiredStatus
    && latest.rows[0]?.errorCode === desiredError
  ) return;
  await event({
    database,
    eventType: desiredType,
    status: desiredStatus,
    ...(ready ? {} : { errorCode })
  });
}

export async function recordCodexHostPressurePause(database: Queryable, workload: CodexWorkload): Promise<void> {
  await event({ database, workload, eventType: "host_pressure_pause", status: "paused", errorCode: "host_pressure" });
}

export async function nextCodexJobId(database: Queryable, workload: CodexWorkload): Promise<string | null> {
  await database.query(`UPDATE codex_jobs j SET state='queued',attempt_count=0,available_at=now(),next_retry_at=NULL,updated_at=now()
    WHERE workload=$1 AND workload IN('candidate_review','targeted_repair','acceptance_criteria') AND state='failed'
      AND finished_at<=now()-interval '24 hours' AND rockingest_automation_allowed()
      AND NOT EXISTS(SELECT 1 FROM codex_jobs active WHERE active.workload=j.workload
        AND active.resource_type=j.resource_type AND active.resource_id=j.resource_id AND active.id<>j.id
        AND (active.state IN('queued','running','rate_limited') OR (active.created_at,active.id)>(j.created_at,j.id)))`,[workload]);
  await database.query(
    `
      UPDATE codex_jobs SET state = 'queued', next_retry_at = NULL, updated_at = now()
      WHERE workload = $1 AND state = 'rate_limited' AND next_retry_at <= now()
    `,
    [workload]
  );
  const result = await database.query<{ id: string }>(
    `
      ${REVIEW_DISPATCH_CTE_SQL}
      SELECT id::text
      FROM codex_jobs
      WHERE workload = $1 AND state = 'queued' AND available_at <= now()
        AND ${CODEX_ADJUDICATION_GATE_SQL}
      ORDER BY ${REVIEW_DISPATCH_ORDER_SQL}
      LIMIT 1
    `,
    [workload]
  );
  return result.rows[0]?.id ?? null;
}

/** Both queues must receive service even while candidate reviews keep arriving. */
export async function nextCandidateAutomationJob(database:Queryable):Promise<{
  id:string;workload:'candidate_review'|'targeted_repair'
}|null> {
  const last=(await database.query<{workload:CodexWorkload}>(`SELECT workload FROM codex_runtime_events
    WHERE workload IN('candidate_review','targeted_repair') AND event_type='start'
    ORDER BY occurred_at DESC,id DESC LIMIT 1`)).rows[0]?.workload;
  const order:('candidate_review'|'targeted_repair')[]=last==='candidate_review'
    ?['targeted_repair','candidate_review']:['candidate_review','targeted_repair'];
  for(const workload of order){
    const id=await nextCodexJobId(database,workload);
    if(id)return {id,workload};
  }
  return null;
}

/** Continue after staging exhausts the allocation, retaining any earlier calls. */
export async function checkpointCandidateReviewJob(database:Queryable,job:CodexJob):Promise<void> {
  const result=await database.query(`UPDATE codex_jobs SET state='queued',started_at=NULL,
    attempt_count=CASE WHEN EXISTS(SELECT 1 FROM agent_calls c
      WHERE c.job_id=codex_jobs.id AND c.created_at>=codex_jobs.started_at)
      THEN attempt_count ELSE GREATEST(0,attempt_count-1) END,
    input_json=input_json||'{"reviewContinuation":true}'::jsonb,available_at=now(),updated_at=now()
    WHERE id=$1 AND state='running' AND workload IN('candidate_review','targeted_repair') RETURNING id`,[job.id]);
  if(result.rows.length!==1)throw new Error('Candidate-review checkpoint lost its running-state claim');
}

export async function claimCodexJob(database: Pool, workload: CodexWorkload): Promise<CodexJob | null> {
  const client = await database.connect();
  try {
    await client.query("BEGIN");
    const result = await client.query<{
      id: string;
      workload: CodexWorkload;
      resourceType: string;
      resourceId: string;
      attemptCount: number;
      input: unknown;
    }>(
      `
        ${REVIEW_DISPATCH_CTE_SQL}
        SELECT id::text, workload, resource_type AS "resourceType", resource_id::text AS "resourceId",
               attempt_count AS "attemptCount", input_json AS input
        FROM codex_jobs
        WHERE workload = $1 AND state = 'queued' AND available_at <= now()
          AND ${CODEX_ADJUDICATION_GATE_SQL}
        ORDER BY ${REVIEW_DISPATCH_ORDER_SQL}
        FOR UPDATE SKIP LOCKED
        LIMIT 1
      `,
      [workload]
    );
    const row = result.rows[0];
    if (!row) {
      await client.query("COMMIT");
      return null;
    }
    await client.query(
      `
        UPDATE codex_jobs
        SET state = 'running',input_json=input_json-'reviewContinuation', attempt_count = attempt_count + 1, started_at = now(),
            finished_at = NULL, next_retry_at = NULL, last_error_code = NULL, updated_at = now()
        WHERE id = $1
      `,
      [row.id]
    );
    await event({
      database: client,
      workload,
      jobId: row.id,
      runId: row.resourceId,
      eventType: "start",
      status: "running",
      details: { resourceType: row.resourceType, recovery: (Number(row.attemptCount)>0 ||
        Boolean(row.input && typeof row.input==='object' && 'retryOfJobId' in row.input)) &&
        !(row.input && typeof row.input==='object' && 'reviewContinuation' in row.input && row.input.reviewContinuation===true) }
    });
    await client.query("COMMIT");
    return {
      ...row,
      attemptCount: Number(row.attemptCount) + 1,
      input: row.input && typeof row.input === "object" && !Array.isArray(row.input)
        ? row.input as Record<string, unknown>
        : {}
    };
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

export async function succeedCodexJob(
  database: Pool,
  job: CodexJob,
  details: Record<string, unknown> = {},
  continuation: Record<string, unknown> | null = null
): Promise<void> {
  const client = await database.connect();
  await client.query("BEGIN");
  try {
    const result = await client.query(
      `UPDATE codex_jobs SET state = 'succeeded', finished_at = now(), updated_at = now()
       WHERE id = $1 AND state = 'running'`,
      [job.id]
    );
    if (result.rowCount !== 1) throw new Error("Codex job lost its running-state claim.");
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: "success", status: "succeeded", details
    });
    if (continuation) {
      if (job.workload !== "targeted_repair" || codexRepairTask(job) !== "match_topo_labels"
        || continuation.task !== "match_topo_labels"
        || typeof continuation.afterArtifactId !== "string"
        || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/iu.test(continuation.afterArtifactId)) {
        throw new Error("Invalid bounded topo-matching continuation.");
      }
      await client.query(
        "INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json) VALUES('targeted_repair',$1,$2,$3)",
        [job.resourceType, job.resourceId, continuation]
      );
    }
    await client.query("COMMIT");
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

export async function failCodexJob(database: Pool, job: CodexJob, error: unknown): Promise<string> {
  const errorCode = codexErrorCode(error);
  const client = await database.connect();
  await client.query("BEGIN");
  try {
    await client.query(
      `UPDATE codex_jobs SET state = 'failed', finished_at = now(), last_error_code = $2, updated_at = now()
       WHERE id = $1 AND state = 'running'`,
      [job.id, errorCode]
    );
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: errorCode === "codex_auth_unavailable" ? "auth_failure" : "failure",
      status: errorCode === "codex_auth_unavailable" ? "degraded" : "failed", errorCode
    });
    await client.query("COMMIT");
  } catch (transactionError) {
    await client.query("ROLLBACK");
    throw transactionError;
  } finally {
    client.release();
  }
  return errorCode;
}

export async function rateLimitCodexJob(database: Pool, job: CodexJob, error: unknown): Promise<Date> {
  const retryAt = new Date(Date.now() + codexRetryDelaySeconds(error, job.attemptCount) * 1000);
  const client = await database.connect();
  await client.query("BEGIN");
  try {
    await client.query(
      `
        UPDATE codex_jobs
        SET state = 'rate_limited', available_at = $2, next_retry_at = $2,
            started_at = NULL, finished_at = NULL, last_error_code = 'subscription_rate_limited',
            updated_at = now()
        WHERE id = $1 AND state = 'running'
      `,
      [job.id, retryAt]
    );
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: "rate_limited", status: "waiting", errorCode: "subscription_rate_limited",
      nextRetryAt: retryAt
    });
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: "next_retry", status: "waiting", nextRetryAt: retryAt
    });
    await client.query("COMMIT");
  } catch (transactionError) {
    await client.query("ROLLBACK");
    throw transactionError;
  } finally {
    client.release();
  }
  return retryAt;
}

export async function deferCodexJobForAuth(
  database: Pool,
  job: CodexJob,
  error: unknown
): Promise<Date> {
  const retryAt = new Date(Date.now() + codexRetryDelaySeconds(error, job.attemptCount) * 1000);
  const client = await database.connect();
  await client.query("BEGIN");
  try {
    const result = await client.query(
      `
        UPDATE codex_jobs
        SET state = 'queued', available_at = $2, started_at = NULL,
            finished_at = NULL, next_retry_at = NULL,
            last_error_code = 'codex_auth_unavailable', updated_at = now()
        WHERE id = $1 AND state = 'running'
      `,
      [job.id, retryAt]
    );
    if (result.rowCount !== 1) throw new Error("Codex job lost its running-state claim.");
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: "auth_failure", status: "degraded", errorCode: "codex_auth_unavailable"
    });
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: "next_retry", status: "waiting", nextRetryAt: retryAt
    });
    await client.query("COMMIT");
  } catch (transactionError) {
    await client.query("ROLLBACK");
    throw transactionError;
  } finally {
    client.release();
  }
  return retryAt;
}

export async function requeueInterruptedCodexJobs(database: Pool, workload: CodexWorkload): Promise<number> {
  const client = await database.connect();
  await client.query("BEGIN");
  try {
  const result = await client.query<{ id: string; resourceId: string }>(
    `
      UPDATE codex_jobs
      SET state = 'queued', available_at = now(), started_at = NULL, finished_at = NULL,
          next_retry_at = NULL, last_error_code = 'controller_restarted', updated_at = now()
      WHERE workload = $1 AND state = 'running'
      RETURNING id::text, resource_id::text AS "resourceId"
    `,
    [workload]
  );
  for (const row of result.rows) {
    await event({
      database: client, workload, jobId: row.id, runId: row.resourceId,
      eventType: "failure", status: "failed", errorCode: "controller_restarted"
    });
  }
  await client.query("COMMIT");
  return result.rowCount ?? 0;
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}
