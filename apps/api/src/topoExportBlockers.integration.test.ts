import assert from 'node:assert/strict';
import { randomUUID,createHash } from 'node:crypto';
import { mkdtemp,readFile,writeFile,unlink,rm } from 'node:fs/promises';
import path from 'node:path';
import { after,test } from 'node:test';
import Fastify from 'fastify';
import { pool } from './db.js';
import { config } from './config.js';
import { currentTopoSource,enqueueTopoRecords,materializeTopoJob } from './topoRecordStore.js';
import { registerDocumentWorkflowRoutes } from './routes/documentWorkflow.js';
import { registerWorkspaceFacadeHooks,workspaceFacadeRewriteUrl } from './workspaceFacade.js';

const enabled=process.env.TOPO_QA_EXPORT_DB_TEST_REQUIRED==='1';
if(enabled) {
  assert.equal(new URL(config.DATABASE_URL).pathname,'/rockingest_topo_export_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  assert.equal(config.TOPO_RECORD_PIPELINE_ENABLED,'true');
}
after(async()=>{await pool.end();});

test('native HTTP exports reject every unresolved source, model, citation, image and review gate',
  {skip:!enabled},async()=>{
  const directory=await mkdtemp(path.join(config.STORAGE_DIR,'topo-export-blockers-'));
  const sourcePath=path.join(directory,'synthetic-source.pdf'),imagePath=path.join(directory,'synthetic-page.png');
  const sourceBytes=await readFile(process.env.TOPO_QA_PDF_FIXTURE!);
  const imageBytes=await readFile(process.env.TOPO_QA_IMAGE_FIXTURE!);
  await writeFile(sourcePath,sourceBytes);await writeFile(imagePath,imageBytes);
  const documentId=randomUUID(),runId=randomUUID(),pageId=randomUUID(),actorId=randomUUID();
  const sourceSha=createHash('sha256').update(sourceBytes).digest('hex');
  await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
    VALUES($1,'Synthetic export blocker fixture.pdf','application/pdf',$2,$3,'processed')`,[documentId,sourceSha,sourcePath]);
  await pool.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count)
    VALUES($1,$2,'completed',1)`,[runId,documentId]);
  await pool.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path)
    VALUES($1,$2,$3,1,$4)`,[pageId,documentId,runId,imagePath]);
  const context={host:'review.test',origin:'https://review.test',expectedOrigin:'https://review.test',
    cookie:'__Host-topomare-session=fixture; __Host-topomare-csrf=fixture',csrf:'fixture',browserAuthorizationPresent:false};
  const projection=async()=>({topomareUserId:actorId});
  const authorization={context:()=>context,async requireSession(){return{authenticated:true as const,
    user:{id:actorId,displayName:'Synthetic export gate reviewer'}};},requireViewAuthorization:projection,
    requireReviewAuthorization:projection,requireOperationAuthorization:projection,
    requireSubmissionAuthorization:projection,requireConfigurationAuthorization:projection};
  const app=Fastify({rewriteUrl:workspaceFacadeRewriteUrl});
  await registerWorkspaceFacadeHooks(app,{platform:authorization as never,database:pool});
  await registerDocumentWorkflowRoutes(app,{} as never,{} as never,authorization as never);
  const exportPath=`/api/workspace/v1/documents/${documentId}/topo-export`;
  const reports:Array<{gate:string,status:number}>=[];
  async function blocked(gate:string,expected:string) {
    const response=await app.inject({method:'GET',url:exportPath,headers:{host:context.host,cookie:context.cookie}});
    assert.equal(response.statusCode,409,`${gate}: ${response.body}`);
    assert.equal(response.json().code,'topo_export_blocked');
    assert.ok(response.json().blockers.some((value:string)=>value.includes(expected)),`${gate}: ${response.body}`);
    reports.push({gate,status:response.statusCode});
  }
  async function revision(issueCode?:string,options:{independent?:boolean,stale?:boolean}={}) {
    const current=await currentTopoSource(pool,documentId);
    const issues=issueCode?[{code:issueCode,message:`Synthetic unresolved ${issueCode}`,blocking:true,pageId}]:[];
    await pool.query(`INSERT INTO topo_record_revisions(source_document_id,ingestion_run_id,
      source_sha256,run_sha256,source_evidence_sha256,inventory_sha256,records_sha256,
      source_units,records,verification_receipt,independent_receipt,image_assessments)
      VALUES($1,$2,$3,$4,$5,$6,$6,'[]','[]',$7::jsonb,$8::jsonb,'[]')`,
      [documentId,runId,sourceSha,current.runEvidenceSha256,
       options.stale?'0'.repeat(64):current.sourceEvidenceSha256,'a'.repeat(64),
       JSON.stringify({ready:!issues.length,issues}),
       options.independent===false?null:JSON.stringify({issues:[]})]);
  }
  try {
    await blocked('missing_ai_review','AI Extraction Review is incomplete');
    const historical=await app.inject({method:'GET',url:`${exportPath}/${randomUUID()}`,headers:{host:context.host,cookie:context.cookie}});
    assert.equal(historical.statusCode,409);assert.equal(historical.json().code,'topo_export_blocked');
    reports.push({gate:'historical_export_missing_ai_review',status:historical.statusCode});
    await blocked('missing_inventory','Source inventory and records have not been built');
    await revision(undefined,{independent:false});
    await blocked('missing_independent_passes','Independent source census');
    for(const code of ['model_field_mismatch','source_census_route_kind','invalid_field_citation',
      'image_assessment_unresolved','image_label_uncited','image_census_disagreement',
      'unsupported_record','page_needs_correction','page_visual_check_required']) {
      await revision(code);await blocked(code,`Synthetic unresolved ${code}`);
    }
    await revision(undefined,{stale:true});
    await blocked('stale_source_revision','Source evidence changed');
    await revision();
    await blocked('unapproved_review','Human export approval is required');
    await pool.query(`UPDATE ingestion_runs SET status='processing' WHERE id=$1`,[runId]);
    await blocked('partial_capture','Source capture or ingestion run is incomplete');
    await pool.query(`UPDATE ingestion_runs SET status='completed',page_count=2 WHERE id=$1`,[runId]);
    await blocked('missing_page','Captured 1 of 2 expected pages');
    await pool.query(`UPDATE ingestion_runs SET page_count=1 WHERE id=$1`,[runId]);
    await unlink(imagePath);
    await blocked('unreadable_image','unreadable');
    await writeFile(imagePath,imageBytes);
    const current=await currentTopoSource(pool,documentId),jobId=randomUUID();
    await pool.query(`INSERT INTO topo_record_jobs(id,source_document_id,ingestion_run_id,source_sha256,
      source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages,state,error_code,next_retry_at)
      VALUES($1,$2,$3,$4,$5,$6,$7,'{}',1,'queued','subscription_rate_limited',now()+interval '75 seconds')`,
      [jobId,documentId,runId,sourceSha,current.sourceEvidenceSha256,current.runEvidenceSha256,'a'.repeat(64)]);
    await blocked('rate_limited','Topo extraction is queued');
    await pool.query(`UPDATE topo_record_jobs SET state='running',lease_expires_at=now()-interval '1 second' WHERE id=$1`,[jobId]);
    await blocked('interrupted_lease','Topo extraction is running');
    await pool.query(`UPDATE topo_record_jobs SET state='failed',error_code='malformed_topo_pass',lease_expires_at=NULL WHERE id=$1`,[jobId]);
    await blocked('malformed_model_output','Topo extraction failed: malformed_topo_pass');
    // PostgreSQL retains microseconds that JavaScript Date cannot represent.
    // A current job must not compare newer than itself after a driver round-trip.
    const queued=await enqueueTopoRecords(pool,documentId);
    const exact=(await pool.query(`UPDATE topo_record_jobs SET
      created_at=date_trunc('second',now()+interval '1 day')+interval '123456 microseconds'
      WHERE id=$1 RETURNING *`,[queued.id])).rows[0]!;
    assert.equal(await materializeTopoJob(pool,exact),null,'Missing independent passes register automatic recovery');
    assert.equal((await pool.query('SELECT id FROM topo_record_revisions WHERE topo_job_id=$1',[queued.id])).rowCount,0,
      'Incomplete automatic verification cannot publish a final revision');
    const recovery=(await pool.query('SELECT state,input_json,workflow_task_id FROM topo_record_jobs WHERE id=$1',[queued.id])).rows[0]!;
    assert.equal(recovery.state,'queued');assert.ok(recovery.input_json.retryPlan.length>0);
    assert.ok(recovery.input_json.verificationIssues.length>0);
    assert.notEqual((await pool.query('SELECT state FROM workflow_tasks WHERE id=$1',[recovery.workflow_task_id])).rows[0].state,'completed');
    await blocked('missing_independent_passes_recovery','Topo extraction is queued');
    await pool.query(`INSERT INTO topo_record_jobs(source_document_id,ingestion_run_id,source_sha256,
      source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages,created_at)
      SELECT source_document_id,ingestion_run_id,source_sha256,source_evidence_sha256,run_sha256,
        inventory_sha256,input_json,total_pages,created_at+interval '1 microsecond' FROM topo_record_jobs WHERE id=$1`,[queued.id]);
    await assert.rejects(materializeTopoJob(pool,exact),error=>
      (error as {code?:string}).code==='stale_topo_job','a genuine successor, even one microsecond later, supersedes the old job');
    console.log(JSON.stringify({schemaVersion:'rockingest.topo-export-blockers-qa.v1',synthetic:true,
      database:'rockingest_topo_export_test',gates:reports,approvalsWritten:0}));
  }finally{await app.close();await rm(directory,{recursive:true,force:true});}
});
