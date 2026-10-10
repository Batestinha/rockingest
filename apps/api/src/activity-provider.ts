import type { Pool } from "pg";
import type { ActivityQuery } from "./activity-contract.js";
import { readSqlActivity } from "./activity-sql.js";

// Historical records retain their native metadata. Workflow-bound work below
// uses the same task authority as dispatch and the source queue.
const RAW_ACTIVITY_SQL = `
 WITH gates AS MATERIALIZED (
   SELECT task,rockingest_task_readiness(task) AS gate
   FROM (SELECT DISTINCT CASE WHEN workload='parser_patch' THEN 'parser_repair' ELSE workload END AS task
     FROM codex_jobs WHERE workflow_task_id IS NULL AND state IN('queued','running','rate_limited')) tasks
 ), models AS (
   SELECT j.*,gate.gate,
     j.state='running' AND (coalesce(call.state='running' AND call.lease_expires_at>now(),false)
       OR (call.id IS NULL AND j.started_at>now()-interval '30 seconds')) AS active,
     d.id AS document_id,d.original_filename
   FROM codex_jobs j
   LEFT JOIN gates gate ON gate.task=CASE WHEN j.workload='parser_patch' THEN 'parser_repair' ELSE j.workload END
   LEFT JOIN LATERAL (SELECT id,state,lease_expires_at FROM agent_calls
     WHERE job_id=j.id AND created_at>=j.started_at ORDER BY created_at DESC,id DESC LIMIT 1) call ON j.state='running'
   LEFT JOIN source_pages page ON j.resource_type='source_page' AND page.id=j.resource_id
   LEFT JOIN ingestion_runs r ON r.id=coalesce(CASE WHEN j.resource_type='ingestion_run' THEN j.resource_id END,page.ingestion_run_id)
   LEFT JOIN source_documents d ON d.id=r.source_document_id
 )
 SELECT 'ingestion' AS kind,'guide-processing' AS activity,to_jsonb(r)||jsonb_build_object(
   'source_kind',d.source_kind,'title',d.original_filename,'updated_at',coalesce(r.checkpoint_at,r.completed_at,r.started_at,r.created_at),
   'heartbeat_at',r.checkpoint_at,'runtime_progress',CASE WHEN r.page_count>0 THEN jsonb_build_object(
     'completedSteps',greatest(0,least(r.page_count,r.next_page_number-1)),'totalSteps',r.page_count,'unit','pages') END,
   'path','/?view=document&document='||d.id) AS j
 FROM ingestion_runs r JOIN source_documents d ON d.id=r.source_document_id
 UNION ALL SELECT 'capture','web-captures',to_jsonb(c)||jsonb_build_object(
   'title',s.display_name,'path','/?view=source&source='||s.id)
 FROM web_source_checks c JOIN web_sources s ON s.id=c.web_source_id
 UNION ALL SELECT 'preparation','guide-processing',to_jsonb(j)||jsonb_build_object(
   'title',c.filename,'actor_user_id',c.owner_user_id,'path',CASE WHEN c.source_document_id IS NULL THEN '/' ELSE '/?view=document&document='||c.source_document_id END)
 FROM capture_preparation_jobs j JOIN source_captures c ON c.id=j.capture_id
 UNION ALL SELECT 'model',CASE WHEN j.workload='parser_patch' THEN 'automation' ELSE 'content-review' END,
   to_jsonb(j)||jsonb_build_object(
     'state',CASE WHEN j.active THEN 'running' WHEN j.state IN('queued','running','rate_limited') THEN
       CASE WHEN (SELECT state='suspended' FROM source_automation_controls WHERE singleton) THEN 'paused'
         WHEN j.gate->>'reason'='agent_account_cooldown' THEN 'retrying'
         WHEN j.gate->>'reason'='connection_check_required' THEN 'queued'
         WHEN NOT coalesce((j.gate->>'ready')::boolean,false) THEN 'blocked' ELSE 'queued' END ELSE j.state END,
     'next_retry_at',coalesce((j.gate->>'retryAt')::timestamptz,j.next_retry_at),
     'last_error_code',CASE WHEN j.active THEN NULL WHEN j.state IN('queued','running','rate_limited') THEN
       CASE WHEN NOT coalesce((j.gate->>'ready')::boolean,false) THEN coalesce(j.gate->>'reason','agent_assignment_unavailable') END ELSE j.last_error_code END,
     'title',replace(j.workload,'_',' ')||' · '||coalesce(j.original_filename,left(j.resource_id::text,8)),
     'path',CASE WHEN j.document_id IS NULL THEN '/' ELSE '/?view=document&document='||j.document_id END)
 FROM models j
 UNION ALL SELECT 'ocr','guide-processing',to_jsonb(j)||jsonb_build_object(
   'title','OCR review · '||left(j.adjudication_id::text,8),'path','/') FROM ocr_retry_jobs j
 UNION ALL SELECT 'topo','content-review',to_jsonb(j)||jsonb_build_object(
   'title',d.original_filename,'runtime_progress',jsonb_build_object('stage','topo_records',
     'completedSteps',j.completed_pages,'totalSteps',j.total_pages,'unit','pages'),
   'path','/?view=document&document='||d.id)
 FROM topo_record_jobs j JOIN source_documents d ON d.id=j.source_document_id
 UNION ALL SELECT 'evidence','guide-processing',to_jsonb(j)||jsonb_build_object(
   'actor_user_id',j.requested_by_user_id,'title','Evidence processing · '||left(j.id::text,8),'path','/') FROM evidence_computation_jobs j
 UNION ALL SELECT 'automation','automation',to_jsonb(j)||jsonb_build_object(
   'state',CASE WHEN j.status='merged' THEN 'succeeded' WHEN j.status='pr_opened' THEN 'paused' WHEN j.status IN('fixtures_generated','patch_required','patched','verified','auto_merge_queued','rollback_queued','promotion_queued') THEN 'queued' WHEN j.status IN('promotion_verifying','promotion_committing') THEN 'running' ELSE j.status END,
   'title','Parser improvement · '||left(j.cluster_id::text,8),'path','/?view=settings') FROM auto_patch_runs j
 UNION ALL SELECT 'connection','connection-check',to_jsonb(t)||jsonb_build_object(
   'title','AI connection check · '||c.name,'path','/?view=settings') FROM agent_connection_tests t JOIN agent_connections c ON c.id=t.connection_id
 UNION ALL SELECT 'presentation','guide-processing',to_jsonb(j)||jsonb_build_object('title',d.original_filename||' · page '||p.page_number,'path','/?view=document&document='||d.id) FROM source_page_presentation_jobs j JOIN source_pages p ON p.id=j.source_page_id JOIN source_documents d ON d.id=p.source_document_id
 UNION ALL SELECT 'qr-capture','web-captures',to_jsonb(j)||jsonb_build_object('title','QR capture · '||left(j.id::text,8),'path','/') FROM qr_capture_requests j`;

const NATIVE_ACTIVITY_SQL = `SELECT kind,activity,j||jsonb_strip_nulls(jsonb_build_object('executor',CASE kind WHEN 'ingestion' THEN CASE WHEN j->>'source_kind'='web_snapshot' THEN 'rockingest-web-extraction' ELSE 'rockingest-ingestion' END WHEN 'preparation' THEN 'rockingest-preparation' WHEN 'capture' THEN 'rockingest-capture' WHEN 'qr-capture' THEN 'rockingest-capture' WHEN 'model' THEN CASE WHEN j->>'workload'='runtime_review' THEN 'rockingest-runtime-review' WHEN j->>'workload' IN('candidate_review','targeted_repair') THEN 'rockingest-candidate-review' WHEN j->>'workload'='parser_patch' THEN 'rockingest-automation' END WHEN 'ocr' THEN 'rockingest-ingestion' WHEN 'topo' THEN 'rockingest-topo-records' WHEN 'evidence' THEN 'rockingest-evidence' WHEN 'automation' THEN 'rockingest-automation' WHEN 'connection' THEN 'rockingest-connection-check' END)) AS j FROM (${RAW_ACTIVITY_SQL}) native_tasks`;


// Keep stable native task IDs and links, but never infer current ownership from
// a legacy status, timestamp or model call. Coordinator obligations also belong
// in the activity feed even when they have no legacy queue row.
export const ROCKINGEST_ACTIVITY_SQL = `WITH native_tasks AS MATERIALIZED (${NATIVE_ACTIVITY_SQL}),
  authority AS MATERIALIZED (
    SELECT task.*,rockingest_workflow_claim_live(task.claim_token,task.lease_expires_at) AS live_owner
    FROM workflow_task_progress task
  ), projected AS MATERIALIZED (
    SELECT task.*,jsonb_build_object(
      'state',CASE WHEN task.state='completed' THEN 'succeeded'
        WHEN task.run_state='superseded' THEN 'superseded'
        WHEN task.blocked_reason IN('automation_paused','web_monitor_paused') THEN 'paused'
        WHEN task.state='running' THEN CASE WHEN task.live_owner THEN 'running' ELSE 'waiting' END
        WHEN task.state IN('external','defective') OR task.blocked_reason IN('agent_auth_unavailable','agent_assignment_unavailable') THEN 'blocked'
        WHEN task.state='retrying' OR task.blocked_reason='agent_account_cooldown' THEN 'retrying' ELSE 'waiting' END,
      'executor',task.executor,'service_class',task.service_class,'phase',task.stage,
      'created_at',task.created_at,'updated_at',coalesce(task.last_progress_at,task.completed_at,task.last_dispatched_at,task.created_at),
      'started_at',task.last_dispatched_at,'completed_at',task.completed_at,'finished_at',task.completed_at,
      'heartbeat_at',task.heartbeat_at,'lease_expires_at',task.lease_expires_at,
      'available_at',task.available_at,'next_retry_at',CASE WHEN task.state IN('retrying','external','defective') THEN task.available_at ELSE task.provider_retry_at END,
      'retry_after',NULL,'attempts',task.attempt,'failure_code',NULL,'last_error_code',NULL,
      'error_code',CASE WHEN task.state='completed' OR (task.state='running' AND task.live_owner) THEN NULL
        WHEN task.state='running' THEN 'executor_interrupted' ELSE task.blocked_reason END) AS projection
    FROM authority task
  )
  SELECT native.kind,native.activity,native.j||coalesce(task.projection,'{}'::jsonb) AS j
    FROM native_tasks native LEFT JOIN projected task ON task.id=(native.j->>'workflow_task_id')::uuid
  UNION ALL
  SELECT 'workflow',CASE WHEN task.executor='rockingest-capture' THEN 'web-captures'
    WHEN task.executor='rockingest-automation' THEN 'automation'
    WHEN task.executor IN('rockingest-candidate-review','rockingest-runtime-review') THEN 'content-review' ELSE 'guide-processing' END,
    task.projection||jsonb_build_object('id',task.id,'title',task.stage||' · '||coalesce(document.original_filename,capture.filename,left(run.subject_id::text,8)),
      'path',CASE WHEN document.id IS NOT NULL THEN '/?view=document&document='||document.id
        WHEN run.subject_kind='web_source' THEN '/?view=source&source='||run.subject_id ELSE '/' END)
    FROM projected task JOIN workflow_runs run ON run.id=task.run_id
    LEFT JOIN source_documents document ON document.id=(task.input->>'sourceDocumentId')::uuid
    LEFT JOIN source_captures capture ON run.subject_kind='capture' AND capture.id=run.subject_id
    WHERE NOT EXISTS(SELECT 1 FROM native_tasks native WHERE native.j->>'workflow_task_id'=task.id::text)`;

export const readRockingestActivity = (pool: Pool, query: ActivityQuery) =>
  readSqlActivity(pool, "climbing-ingest", ROCKINGEST_ACTIVITY_SQL, query);
