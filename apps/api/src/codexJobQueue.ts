import type { Pool, PoolClient } from "pg";
import {WorkflowClaim,peekWorkflow,workflowOutput,transition} from "./workflow.js";

export type CodexWorkload = "runtime_review" | "candidate_review" | "targeted_repair" | "parser_patch";

export interface CodexJob {
  id: string;
  workload: CodexWorkload;
  resourceType: string;
  resourceId: string;
  attemptCount: number;
  input: Record<string, unknown>;
  workflow?: WorkflowClaim;
}

type Queryable = Pick<Pool | PoolClient, "query">;

const EXECUTORS:Record<CodexWorkload,string>={runtime_review:'rockingest-runtime-review',
  candidate_review:'rockingest-candidate-review',targeted_repair:'rockingest-candidate-review',parser_patch:'rockingest-automation'};
function owned(job:CodexJob):WorkflowClaim {
  if(!job.workflow)throw new Error('Native job requires a durable workflow claim');
  return job.workflow;
}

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

export async function nextCodexJobId(database:Queryable,workload:CodexWorkload):Promise<string|null>{
  const task=await peekWorkflow(database,EXECUTORS[workload],'background','codex.'+workload);
  return typeof task?.input.jobId==='string'?task.input.jobId:null;
}

export async function nextCandidateAutomationJob(database:Queryable):Promise<{id:string;workload:'candidate_review'|'targeted_repair'}|null>{
  const task=await peekWorkflow(database,'rockingest-candidate-review');
  if(!task)return null;
  const workload=task.kind.slice('codex.'.length);
  if(workload!=='candidate_review'&&workload!=='targeted_repair')return null;
  return {id:String(task.input.jobId),workload};
}

export async function checkpointCandidateReviewJob(database:Pool,job:CodexJob):Promise<void>{
  await workflowOutput(database,owned(job),async client=>{
    const result=await client.query(`UPDATE codex_jobs SET state='queued',started_at=NULL,
      input_json=input_json||'{"reviewContinuation":true}'::jsonb,available_at=now(),updated_at=now()
      WHERE id=$1 AND state='running' RETURNING id`,[job.id]);
    if(result.rows.length!==1)throw new Error('Candidate continuation lost its domain binding');
    await owned(job).defer(client,'quantum_complete');
  });
}

export async function claimCodexJob(database:Pool,workload:CodexWorkload):Promise<CodexJob|null>{
  await peekWorkflow(database,EXECUTORS[workload],'background','codex.'+workload);
  const claim=await WorkflowClaim.acquire(database,EXECUTORS[workload],'background','codex.'+workload);
  if(!claim)return null;
  try{
    return await workflowOutput(database,claim,async client=>{
      const row=(await client.query<{id:string;workload:CodexWorkload;resourceType:string;resourceId:string;attemptCount:number;input:Record<string,unknown>}>(`
        UPDATE codex_jobs SET state='running',input_json=input_json-'reviewContinuation',attempt_count=attempt_count+1,
          started_at=now(),finished_at=NULL,next_retry_at=NULL,last_error_code=NULL,updated_at=now()
        WHERE id=$1 AND workflow_task_id=$2 RETURNING id::text,workload,resource_type AS "resourceType",
          resource_id::text AS "resourceId",attempt_count AS "attemptCount",input_json AS input`,[claim.task.input.jobId,claim.task.id])).rows[0];
      if(!row)throw new Error('Review task lost its domain binding');
      await event({database:client,workload,jobId:row.id,runId:row.resourceId,eventType:'start',status:'running',
        details:{resourceType:row.resourceType,workflowTaskId:claim.task.id}});
      return {...row,workflow:claim};
    });
  }catch(error){await claim.release();throw error;}
}

export async function succeedCodexJob(
  database: Pool,
  job: CodexJob,
  details: Record<string, unknown> = {},
  continuation: Record<string, unknown> | null = null
): Promise<void> {
  await workflowOutput(database,owned(job),async client=>{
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
    await owned(job).finish(client,{jobId:job.id,details,continuation});
  });
}

export async function failCodexJob(database: Pool, job: CodexJob, error: unknown): Promise<string> {
  const errorCode = codexErrorCode(error);
  await workflowOutput(database,owned(job),async client=>{
    await client.query(
      `UPDATE codex_jobs SET state = 'queued', started_at = NULL, finished_at = NULL,
         next_retry_at = NULL, last_error_code = $2, updated_at = now()
       WHERE id = $1 AND state = 'running'`,
      [job.id, errorCode]
    );
    await event({
      database: client, workload: job.workload, jobId: job.id, runId: job.resourceId,
      eventType: errorCode === "codex_auth_unavailable" ? "auth_failure" : "failure",
      status: errorCode === "codex_auth_unavailable" ? "degraded" : "failed", errorCode
    });
    await owned(job).defer(client,errorCode,'defective','defective',300);
  });
  return errorCode;
}

export async function rateLimitCodexJob(database: Pool, job: CodexJob, error: unknown): Promise<Date> {
  const retryAt = new Date(Date.now() + codexRetryDelaySeconds(error, job.attemptCount) * 1000);
  await workflowOutput(database,owned(job),async client=>{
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
    await owned(job).defer(client,'subscription_rate_limited','retrying','working',codexRetryDelaySeconds(error,job.attemptCount));
  });
  return retryAt;
}

export async function deferCodexJobForAuth(
  database: Pool,
  job: CodexJob,
  error: unknown
): Promise<Date> {
  const retryAt = new Date(Date.now() + codexRetryDelaySeconds(error, job.attemptCount) * 1000);
  await workflowOutput(database,owned(job),async client=>{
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
    await owned(job).defer(client,'codex_auth_unavailable','external','external',codexRetryDelaySeconds(error,job.attemptCount));
  });
  return retryAt;
}

export async function requeueInterruptedCodexJobs(database:Pool,_workload:CodexWorkload):Promise<number>{
  return (await transition<{released:number}>(database,'reconcile')).released;
}
