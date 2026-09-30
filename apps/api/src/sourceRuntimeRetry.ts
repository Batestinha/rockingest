import {EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';

export interface SourceRuntimeJob {
  jobId:string;pageId:string;state:string;errorCode:string|null;checkpointReady:boolean;
  automaticRetry:boolean;automaticRetryPending:boolean;
}

export function reviewFailureMessage(failedReviews:number,automaticRetries:number):string|null {
  if(failedReviews<=0)return null;
  if(automaticRetries>=failedReviews)
    return 'AI Extraction Review is recovering automatically';
  if(automaticRetries>0)
    return 'AI Extraction Review is recovering some pages; other pages await a maintainer fix';
  return 'AI Extraction Review recovery is exhausted; a maintainer fix is required';
}

// Ingestion advances this checkpoint only after promoting the page's assets.
// Pages without crop/asset regions legitimately have no asset-set artifact.
const PAGE_READY=`r.status IN('queued','processing','completed') AND p.page_number<r.next_page_number
  AND rockingest_cycle_allowed(r.id) AND p.image_storage_path IS NOT NULL`;

export async function sourceRuntimeJobs(client:EvidenceClient,pageIds:string[]):Promise<SourceRuntimeJob[]> {
  if(!pageIds.length)return [];
  return (await client.query(`SELECT DISTINCT ON(j.resource_id) j.id AS "jobId",j.resource_id AS "pageId",
    CASE WHEN j.state='succeeded' AND NOT rockingest_page_review_complete(j.resource_id) THEN 'queued' ELSE j.state END AS state,j.last_error_code AS "errorCode",(${PAGE_READY}) AS "checkpointReady",
    (j.input_json ? 'automaticTimeoutRetry' OR j.input_json ? 'automaticRunFailureRetry' OR j.input_json ? 'reviewRecoveryPolicy') AS "automaticRetry",
    EXISTS(SELECT 1 FROM rockingest_review_recovery_candidates() recovery
      WHERE recovery.page_id=j.resource_id AND recovery.previous_job_id=j.id)
      AS "automaticRetryPending" FROM codex_jobs j
    JOIN source_pages p ON p.id=j.resource_id JOIN ingestion_runs r ON r.id=p.ingestion_run_id
    WHERE j.workload='runtime_review' AND j.resource_type='source_page' AND j.resource_id=ANY($1::uuid[])
    ORDER BY j.resource_id,j.created_at DESC,j.id DESC`,[pageIds])).rows.map(row=>({
      jobId:String(row.jobId),pageId:String(row.pageId),state:String(row.state),
      errorCode:row.errorCode==null?null:String(row.errorCode),checkpointReady:row.checkpointReady===true,
      automaticRetry:row.automaticRetry===true,automaticRetryPending:row.automaticRetryPending===true}));
}

export async function enqueueSourceRuntimeRetry(client:EvidenceClient,
  input:{documentId:string;cycleId:string;pageId:string;jobId:string}) {
  // The native run, checkpoint and automation authority remain decisive.
  const page=(await client.query(`SELECT p.id FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id
    WHERE p.id=$1 AND p.source_document_id=$2 AND r.id=$3
      AND ${PAGE_READY}`,
    [input.pageId,input.documentId,input.cycleId])).rows[0];
  if(!page)throw new EvidenceReviewError(409,'runtime_retry_unavailable','This source page is not ready for an automated review retry');
  const job=(await client.query(`SELECT id,state,input_json FROM codex_jobs
    WHERE workload='runtime_review' AND resource_type='source_page' AND resource_id=$1
    ORDER BY created_at DESC,id DESC LIMIT 1`,[input.pageId])).rows[0] as
    {id:string;state:string;input_json:Record<string,unknown>}|undefined;
  if(!job||job.id!==input.jobId||!['failed','cancelled'].includes(job.state))
    throw new EvidenceReviewError(409,'stale_runtime_review','Refresh this page before retrying its current failed review');
  const retryInput={...job.input_json};
  delete retryInput.automaticTimeoutRetry;
  delete retryInput.automaticRunFailureRetry;
  delete retryInput.automaticOutputRetry;
  delete retryInput.reviewRecoveryPolicy;
  // API authority is append-only for jobs. The enclosing source transaction
  // serializes human operations; the native unique index rejects a live race.
  const inserted=(await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
    VALUES('runtime_review','source_page',$1,$2::jsonb)
    ON CONFLICT(workload,resource_type,resource_id) WHERE state IN('queued','running','rate_limited') DO NOTHING
    RETURNING id`,
    [input.pageId,JSON.stringify({...retryInput,ingestionRunId:input.cycleId,
      sourceDocumentId:input.documentId,retryOfJobId:job.id})])).rows[0];
  if(!inserted)throw new EvidenceReviewError(409,'stale_runtime_review','A current automated review is already queued; refresh this page');
  return {jobId:String(inserted.id),previousJobId:String(job.id),pageId:input.pageId,state:'queued' as const};
}
