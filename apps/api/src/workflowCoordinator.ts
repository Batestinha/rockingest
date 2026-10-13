import type {Pool,PoolClient} from 'pg';
import {WorkflowClaim,peekWorkflow,transition,workflowOutput} from './workflow.js';
import {automaticTopoIssues} from './topoRecords.js';
import {config} from './config.js';
import {advanceSourceCopy} from './sourceCopyTransfer.js';

export async function completeResolvedOcrRetry(client:Pick<PoolClient,'query'>,
  claim:Pick<WorkflowClaim,'finish'|'defer'>&{task:{id:string}}):Promise<boolean>{
  const proof=(await client.query('SELECT job_id,adjudication_id FROM workflow_resolved_ocr_retries WHERE task_id=$1',[claim.task.id])).rows[0];
  if(!proof){await claim.defer(client,'ocr_resolution_changed');return false;}
  await client.query(`UPDATE quality_attempts attempt SET state='cancelled',completed_at=now()
    FROM ocr_retry_jobs job WHERE job.id=$1 AND attempt.id=job.quality_attempt_id AND attempt.state='testing'`,[proof.job_id]);
  await claim.finish(client,{jobId:proof.job_id,resolvedByAdjudication:proof.adjudication_id});
  return true;
}

/** Validate page evidence once, after all registered page work has finished. */
async function closePage(client:PoolClient,claim:WorkflowClaim):Promise<void>{
  const pageId=String(claim.task.input.sourcePageId);
  const page=(await client.query<{id:string;ingestion_run_id:string;source_document_id:string;reviewed:boolean;adjudicated:boolean;presented:boolean}>(`
    SELECT p.id,p.ingestion_run_id,p.source_document_id,rockingest_page_review_complete(p.id) AS reviewed,
      NOT EXISTS(SELECT 1 FROM extraction_artifacts a,
        LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(a.payload->'regions')='array' THEN a.payload->'regions' ELSE '[]' END) region
        WHERE a.source_page_id=p.id AND a.ingestion_run_id=p.ingestion_run_id AND a.artifact_type='ocr_region_set_v2'
          AND NOT EXISTS(SELECT 1 FROM ocr_adjudications o WHERE o.source_page_id=p.id AND o.ingestion_run_id=p.ingestion_run_id
            AND o.region_id=region->>'regionId' AND o.action<>'retry_with_recipe'
            AND o.sequence=(SELECT max(last.sequence) FROM ocr_adjudications last WHERE last.source_page_id=p.id
              AND last.ingestion_run_id=p.ingestion_run_id AND last.region_id=o.region_id))) AS adjudicated,
      EXISTS(SELECT 1 FROM source_page_presentation_jobs j JOIN workflow_tasks task ON task.id=j.workflow_task_id
        JOIN workflow_results receipt ON receipt.task_id=task.id AND receipt.result_key='$complete'
        JOIN extraction_artifacts artifact ON artifact.id=j.artifact_id AND artifact.source_page_id=p.id
        WHERE j.source_page_id=p.id AND j.state='succeeded' AND task.state='completed'
          AND receipt.evidence->>'artifactId'=artifact.id::text) AS presented
    FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id
    WHERE p.id=$1 AND r.workflow_run_id=$2`,[pageId,claim.task.run_id])).rows[0];
  if(!page||!page.presented)throw new Error('page_presentation_receipt_missing');
  if(!page.reviewed||!page.adjudicated){
    // A changed OCR result requires fresh native verification. This bounded
    // repair cannot approve facts, rewrite evidence, or bypass provider routing.
    const result=await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
      VALUES('runtime_review','source_page',$1,$2)
      ON CONFLICT(workload,resource_type,resource_id) WHERE state IN('queued','running','rate_limited') DO NOTHING RETURNING id`,
      [page.id,{ingestionRunId:page.ingestion_run_id,sourceDocumentId:page.source_document_id,
        postAdjudicationReview:page.adjudicated,includeImage:true,workflowRepair:'page_completion_audit'}]);
    if(!result.rowCount)throw new Error('page_review_obligation_conflict');
    await claim.defer(client,'page_evidence_requires_verification');return;
  }
  const receipts=(await client.query(`SELECT receipt.id,receipt.input_sha256,receipt.result_sha256
    FROM runtime_review_completion_receipts receipt JOIN codex_jobs j ON j.id=receipt.job_id
    WHERE receipt.source_page_id=$1 AND j.state='succeeded' ORDER BY j.created_at DESC,j.id DESC LIMIT 1`,[page.id])).rows;
  await claim.finish(client,{sourcePageId:page.id,reviewReceipts:receipts,presentationVerified:true});
}

async function closeSource(client:PoolClient,claim:WorkflowClaim):Promise<void>{
  const documents=(await client.query(`SELECT r.id,r.source_document_id,r.page_count,r.status,
    count(p.id)::integer AS pages,min(p.page_number) AS first_page,max(p.page_number) AS last_page,
    count(p.id) FILTER(WHERE EXISTS(SELECT 1 FROM workflow_tasks t JOIN workflow_results receipt
      ON receipt.task_id=t.id AND receipt.result_key='$complete'
      WHERE t.run_id=r.workflow_run_id AND t.kind='page.finalize' AND t.state='completed'
        AND t.input->>'sourcePageId'=p.id::text))::integer AS ready_pages
    FROM ingestion_runs r LEFT JOIN source_pages p ON p.ingestion_run_id=r.id
    WHERE r.workflow_run_id=$1 GROUP BY r.id`,[claim.task.run_id])).rows;
  for(const document of documents){
    if(document.status!=='completed'||document.page_count<1||document.pages!==document.page_count
      ||document.first_page!==1||document.last_page!==document.page_count||document.ready_pages!==document.page_count){
      throw new Error('source_page_coverage_incomplete');
    }
    if(config.ROCKDB_SOURCE_COPY_ORIGIN&&!(await client.query(`SELECT 1 FROM source_copy_receipts receipt
      JOIN source_documents source ON source.id=receipt.source_document_id AND source.sha256=receipt.prepared_sha256
      WHERE source.id=$1`,[document.source_document_id])).rowCount){
      await transition(client,'enqueue',{runId:claim.task.run_id,key:'copy:'+document.source_document_id,
        kind:'source.copy',executor:'rockingest-coordinator',serviceClass:'background',
        input:{sourceDocumentId:document.source_document_id}});
      await claim.defer(client,'prepared_source_transfer_required');return;
    }
    const topo=(await client.query(`SELECT revision.id,revision.verification_receipt,
      EXISTS(SELECT 1 FROM topo_workflow_phases phase JOIN workflow_tasks task ON task.id=phase.finalize_task_id
        JOIN workflow_results receipt ON receipt.task_id=task.id AND receipt.result_key='$complete'
        WHERE phase.job_id=job.id AND task.state='completed'
          AND receipt.evidence->>'revisionId'=revision.id::text) AS audited
      FROM topo_record_jobs job JOIN topo_record_revisions revision ON revision.id=job.revision_id
      WHERE job.ingestion_run_id=$1 AND job.state='succeeded'
        AND NOT EXISTS(SELECT 1 FROM topo_record_jobs newer WHERE newer.ingestion_run_id=job.ingestion_run_id
          AND (newer.created_at,newer.id)>(job.created_at,job.id))`,[document.id])).rows[0];
    if(!topo?.audited||automaticTopoIssues(topo.verification_receipt).length)
      throw new Error('source_topo_verification_incomplete');
  }
  const tasks=(await client.query('SELECT id,kind FROM workflow_tasks WHERE run_id=$1 AND id<>$2 ORDER BY id',
    [claim.task.run_id,claim.task.id])).rows;
  if(!tasks.length)throw new Error('source_has_no_processing_evidence');
  await claim.finish(client,{documents:documents.map(row=>({sourceDocumentId:row.source_document_id,
    ingestionRunId:row.id,pages:row.page_count})),completedTasks:tasks,humanReviewExcluded:true});
}

export async function advanceWorkflowOnce(pool:Pool,limit=16):Promise<number>{
  let advanced=0;
  await pool.query('SELECT rockingest_register_due_web_work()');
  await transition(pool,'reconcile');
  for(let index=0;index<Math.min(32,Math.max(1,limit));index++){
    const duplicate=(await pool.query(`SELECT task.* FROM workflow_duplicate_native_tasks duplicate
      JOIN workflow_tasks task ON task.id=duplicate.task_id JOIN workflow_runnable ready ON ready.id=task.id
      WHERE duplicate.result_sha256 IS NOT NULL ORDER BY task.created_at,task.id LIMIT 1`)).rows[0];
    // Closing an obsolete OCR request needs only a retained final adjudication,
    // not another heavyweight allocation or another provider call.
    const resolved=(await pool.query(`SELECT task.* FROM workflow_resolved_ocr_retries resolved
      JOIN workflow_tasks task ON task.id=resolved.task_id JOIN workflow_runnable ready ON ready.id=task.id
      ORDER BY task.created_at,task.id LIMIT 1`)).rows[0];
    const next=duplicate??resolved??await peekWorkflow(pool,'rockingest-coordinator');if(!next)break;
    const claim=await WorkflowClaim.acquire(pool,next.executor,'background',next.kind,next.id);
    if(!claim)continue;
    try{
      if(next.kind==='source.copy')await advanceSourceCopy(pool,claim);
      else await workflowOutput(pool,claim,async client=>{
        await client.query("SET LOCAL statement_timeout='5s'");
        if(duplicate){
          const proof=(await client.query(`SELECT original_task_id,result_sha256,native_evidence
            FROM workflow_duplicate_native_tasks WHERE task_id=$1 AND result_sha256 IS NOT NULL`,[next.id])).rows[0];
          if(!proof)throw new Error('duplicate_native_receipt_missing');
          await claim.finish(client,{...proof.native_evidence,duplicateOfTaskId:proof.original_task_id,
            originalResultSha256:proof.result_sha256});
        }
        else if(next.kind==='page.ocr_retry'){
          await completeResolvedOcrRetry(client,claim);
        }
        else if(next.kind==='page.finalize')await closePage(client,claim);
        else if(next.kind==='source.finalize')await closeSource(client,claim);
        else throw new Error('unknown_coordinator_work');
      });
      advanced++;
    }catch(error){
      const reason=error instanceof Error&&/^[a-z_]+$/u.test(error.message)?error.message:'workflow_output_audit_failed';
      await workflowOutput(pool,claim,client=>claim.defer(client,reason,'defective','defective',60));
    }finally{await claim.release();}
  }
  return advanced;
}

/** Notifications reduce latency; bounded polling recovers a missed notification. */
export async function startWorkflowCoordinator(pool:Pool,onError:(error:unknown)=>void):Promise<()=>Promise<void>>{
  let stopped=false;
  let listener:PoolClient|undefined;
  let inFlight:Promise<void>|undefined;
  const discard=(client:PoolClient)=>{
    if(listener!==client)return;
    listener=undefined;client.release(true);
  };
  const listen=async()=>{
    if(stopped||listener)return;
    const client=await pool.connect();
    if(stopped){client.release(true);return;}
    listener=client;
    client.on('notification',()=>{void run();});
    client.on('error',error=>{discard(client);onError(error);});
    try{await client.query('LISTEN rockingest_workflow_ready');}
    catch(error){discard(client);throw error;}
  };
  const run=():Promise<void>=>{
    if(stopped)return Promise.resolve();
    if(inFlight)return inFlight;
    inFlight=(async()=>{
      // Notifications are an optimization. A lost listener must neither stop
      // bounded polling nor leak a client on each reconnect attempt.
      try{await advanceWorkflowOnce(pool);}catch(error){onError(error);}
      try{await listen();}catch(error){onError(error);}
    })().finally(()=>{inFlight=undefined;});
    return inFlight;
  };
  try{await listen();}catch(error){onError(error);}
  const timer=setInterval(()=>{void run();},5_000);timer.unref();void run();
  return async()=>{
    stopped=true;clearInterval(timer);await inFlight;
    if(listener)discard(listener);
  };
}
