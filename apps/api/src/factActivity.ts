import type {EvidenceClient} from './evidenceReviewStore.js';

export interface FactActivityJob {
  kind:'review'|'topo';
  state:'running'|'queued'|'waiting'|'blocked';
  reason:string|null;
  retryAt?:string|null;
  lastFailureCode?:string|null;
}
export interface FactActivityState {
  paused:boolean;
  jobs:FactActivityJob[];
}

// Select the latest attempt before filtering its state. An old failure remains
// audit history even when it was updated after its successful replacement.
// Provider errors on a job describe that attempt, not today's account readiness.
// Codex job rows have no lease of their own. After a bounded startup window,
// only a live native call establishes that a persisted running row is active.
export async function factActivityState(client:EvidenceClient,runId:string):Promise<FactActivityState> {
  const row=(await client.query(`WITH latest_reviews AS MATERIALIZED (
    SELECT DISTINCT ON(workload,resource_type,resource_id)
      id,workload,resource_type,resource_id,state,created_at,started_at,finished_at,available_at,next_retry_at,last_error_code FROM codex_jobs
    WHERE input_json->>'ingestionRunId'=$1::text
      OR (resource_type='ingestion_run' AND resource_id=$1::uuid)
      OR (resource_type='source_page' AND resource_id IN(SELECT id FROM source_pages WHERE ingestion_run_id=$1::uuid))
    ORDER BY workload,resource_type,resource_id,created_at DESC,id DESC
  ), recovery AS MATERIALIZED (
    SELECT r.previous_job_id,r.available_at FROM rockingest_review_recovery_candidates() r
    WHERE EXISTS(SELECT 1 FROM latest_reviews WHERE workload='runtime_review' AND state='failed')
      AND EXISTS(SELECT 1 FROM latest_reviews j WHERE j.id=r.previous_job_id AND j.state='failed')
  ), latest_topo AS MATERIALIZED (
    SELECT * FROM topo_record_jobs WHERE ingestion_run_id=$1::uuid ORDER BY created_at DESC,id DESC LIMIT 1
  ), jobs AS MATERIALIZED (
    SELECT 'review' AS kind,j.state='running' AND (
      COALESCE(call.state='running' AND call.lease_expires_at>now(),false)
      OR (call.id IS NULL AND j.started_at>now()-interval '30 seconds')) AS active,
      j.state='failed' AND r.previous_job_id IS NULL
        AND j.workload NOT IN('runtime_review','candidate_review','targeted_repair') AS terminal,
      CASE WHEN j.state='failed' THEN COALESCE(r.available_at,j.finished_at+interval '24 hours')
        ELSE GREATEST(j.available_at,j.next_retry_at) END AS retry_at,
      ARRAY[CASE WHEN j.workload='parser_patch' THEN 'parser_repair' ELSE j.workload END] AS tasks,
      CASE WHEN j.state='failed' THEN j.last_error_code END AS failure_code
    FROM latest_reviews j LEFT JOIN recovery r ON r.previous_job_id=j.id
    LEFT JOIN LATERAL(
      SELECT id,state,lease_expires_at FROM agent_calls WHERE job_id=j.id AND created_at>=j.started_at
      ORDER BY created_at DESC,id DESC LIMIT 1
    ) call ON j.state='running'
    WHERE j.state IN('queued','running','rate_limited','failed')
    UNION ALL
    SELECT 'topo',COALESCE(j.state='running' AND j.lease_expires_at>now(),false) OR j.state='finalizing',
      j.state='failed' AND COALESCE(j.error_code IN('stale_topo_job','stale_topo_inventory'),true),
      j.next_retry_at,CASE WHEN j.state IN('passes_complete','finalizing') THEN ARRAY[]::text[]
        ELSE ARRAY['topo_extraction','topo_verification'] END,CASE WHEN j.state='failed' THEN j.error_code END
    FROM latest_topo j WHERE j.state IN('queued','running','passes_complete','finalizing','failed')
  ), tasks AS MATERIALIZED (
    SELECT DISTINCT unnest(tasks) AS task FROM jobs WHERE NOT active AND NOT terminal
  ), readiness AS MATERIALIZED (
    SELECT task,rockingest_task_readiness(task) AS gate FROM tasks
  ), projected AS (
    SELECT j.kind,CASE WHEN j.active THEN 'running' WHEN j.terminal THEN 'blocked'
      WHEN blocked.reason IS NOT NULL THEN 'blocked'
      WHEN j.retry_at>now() THEN 'waiting' ELSE 'queued' END AS state,
      CASE WHEN j.active THEN NULL WHEN j.terminal THEN 'processing_failed'
        WHEN blocked.reason IS NOT NULL THEN blocked.reason
        WHEN j.retry_at>now() THEN 'retry_backoff' END AS reason,
      CASE WHEN j.active OR j.terminal THEN NULL WHEN blocked.reason IS NOT NULL THEN blocked.retry_at
        WHEN j.retry_at>now() THEN j.retry_at END AS "retryAt",j.failure_code AS "lastFailureCode"
    FROM jobs j LEFT JOIN LATERAL(
      SELECT COALESCE(gate->>'reason','agent_assignment_unavailable') AS reason,
        (gate->>'retryAt')::timestamptz AS retry_at FROM readiness
      WHERE task=ANY(j.tasks) AND NOT COALESCE((gate->>'ready')::boolean,false)
      ORDER BY task LIMIT 1
    ) blocked ON true
  ) SELECT COALESCE((SELECT state='suspended' FROM source_automation_controls WHERE singleton),false) AS paused,
    COALESCE((SELECT jsonb_agg(to_jsonb(p)) FROM projected p),'[]'::jsonb) AS jobs`,[runId])).rows[0];
  return {paused:row?.paused===true,jobs:((row?.jobs??[]) as FactActivityJob[]).map(({retryAt,lastFailureCode,...job})=>
    ({...job,...(retryAt?{retryAt}:{}),...(lastFailureCode?{lastFailureCode}:{})}))};
}

export function factActivity(state:FactActivityState,runStatus:string,processing:boolean):string {
  if(state.paused)return 'Background processing is paused';
  if(state.jobs.some(job=>job.state==='running'))return 'Reviewing facts and source coverage';
  if(runStatus==='processing')return 'Capturing and extracting facts';
  if(state.jobs.some(job=>job.state==='queued')||runStatus==='queued')return 'Queued for processing';
  if(state.jobs.some(job=>job.state==='waiting'))return 'Waiting for an automatic retry';
  const reasons=state.jobs.filter(job=>job.state==='blocked').map(job=>job.reason);
  if(reasons.includes('connection_check_required'))return 'Waiting for a provider connection check';
  if(reasons.includes('agent_account_cooldown'))return 'Waiting to retry the provider';
  if(reasons.some(reason=>reason==='agent_assignment_unavailable'||reason?.includes('auth')))
    return 'Waiting for a provider connection';
  if(reasons.length||runStatus==='failed')return 'Processing is blocked';
  return processing?'Waiting for verification':'No new facts await review';
}
