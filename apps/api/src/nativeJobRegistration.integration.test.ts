import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {WorkflowClaim,transition,workflowOutput,workflowPool,type WorkflowTask} from './workflow.js';
import {advanceWorkflowOnce} from './workflowCoordinator.js';

const url=process.env.WORKFLOW_CAPTURE_TEST_DATABASE_URL;
test('retried native inserts preserve one job and recover historical duplicate obligations', {skip:!url},async t=>{
  assert.equal(url,'postgresql://climbing@127.0.0.1/rockingest_workflow_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const pool=workflowPool(new pg.Pool({connectionString:url!.replace('climbing@','climbing_runtime@')}));
  const owned:string[]=[];
  t.after(async()=>{
    for(const runId of owned)await transition(pool,'supersede',{runId,reason:'isolated_fixture_finished'});
    await pool.end();
  });
  async function fixture(){
    const document=randomUUID(),page=randomUUID(),hash=document.replaceAll('-','').repeat(2);
    await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'Native registration fixture.pdf','application/pdf',$2,'/qa/registration.pdf')`,[document,hash]);
    const run=(await pool.query('INSERT INTO ingestion_runs(source_document_id,page_count) VALUES($1,1) RETURNING *',[document])).rows[0];
    owned.push(run.workflow_run_id);
    await pool.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
      VALUES($1,$2,$3,1,'Immutable climbing evidence')`,[page,document,run.id]);
    const requestId='native-registration-'+randomUUID(),previous=process.env.TOPOMARE_WORK_REQUEST_ID;
    process.env.TOPOMARE_WORK_REQUEST_ID=requestId;
    let extraction:WorkflowClaim|null;
    try{extraction=await WorkflowClaim.acquire(pool,'rockingest-ingestion',run.service_class,'source.extract',run.workflow_task_id);}
    finally{if(previous===undefined)delete process.env.TOPOMARE_WORK_REQUEST_ID;else process.env.TOPOMARE_WORK_REQUEST_ID=previous;}
    assert.ok(extraction);
    assert.equal((await pool.query('SELECT host_request_id FROM workflow_attempts WHERE token=$1',[extraction.token])).rows[0].host_request_id,requestId);
    try{await extraction.checkpoint(pool,'page:1',{sourcePageId:page});
      await extraction.defer(pool,'fixture_next_page');}finally{await extraction.release();}
    return {document,page,hash,run};
  }
  async function historicalDuplicate(taskId:string,patch:Record<string,unknown>={}){
    const original=(await pool.query('SELECT * FROM workflow_tasks WHERE id=$1',[taskId])).rows[0];
    return transition<WorkflowTask>(pool,'enqueue',{runId:original.run_id,key:'historical-duplicate:'+randomUUID(),
      kind:original.kind,executor:original.executor,serviceClass:original.service_class,
      input:{...original.input,jobId:randomUUID(),...patch},dependencies:[]});
  }
  async function runnable(id:string){return (await pool.query('SELECT 1 FROM workflow_runnable WHERE id=$1',[id])).rowCount!==0;}
  async function proof(id:string){return (await pool.query('SELECT * FROM workflow_duplicate_native_tasks WHERE task_id=$1',[id])).rows;}
  await t.test('concurrent presentation retries create one task; historical duplicates require the committed artifact',async()=>{
    const {document,page,hash,run}=await fixture();
    const clocks=(await pool.query('SELECT accepted_at,started_at FROM workflow_runs WHERE id=$1',[run.workflow_run_id])).rows[0];
    const insert=`INSERT INTO source_page_presentation_jobs(source_page_id,source_sha256,recipe_version)
      VALUES($1,$2,'review-page-presentation-v1') ON CONFLICT(source_page_id,source_sha256,recipe_version) DO NOTHING RETURNING *`;
    const attempts=await Promise.all(Array.from({length:8},()=>pool.query(insert,[page,hash])));
    assert.equal(attempts.reduce((n,result)=>n+result.rowCount!,0),1);
    const job=attempts.flatMap(result=>result.rows)[0];
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM workflow_tasks WHERE run_id=$1 AND kind='page.present'",[run.workflow_run_id])).rows[0].n,1);
    await assert.rejects(pool.query(insert.replace(' ON CONFLICT(source_page_id,source_sha256,recipe_version) DO NOTHING',''),[page,hash]),/duplicate key/u);
    const duplicate=await historicalDuplicate(job.workflow_task_id);
    const mismatch=await historicalDuplicate(job.workflow_task_id,{sourceSha256:'f'.repeat(64)});
    assert.equal(await runnable(duplicate.id),false,'unfinished canonical work cannot discharge another obligation');
    assert.equal((await proof(duplicate.id))[0].result_sha256,null);
    assert.deepEqual(await proof(mismatch.id),[],'different source bytes cannot reuse this artifact');
    const claim=await WorkflowClaim.acquire(pool,'rockingest-evidence','background','page.present',job.workflow_task_id);
    assert.ok(claim);
    try{await workflowOutput(pool,claim,async client=>{
      const artifact=(await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
        VALUES($1,$2,'review-page-presentation-v1','registration-fixture',$3) RETURNING id`,
        [run.id,page,{jobId:job.id,sourceSha256:hash}])).rows[0];
      await client.query("UPDATE source_page_presentation_jobs SET state='succeeded',artifact_id=$2,completed_at=now() WHERE id=$1",[job.id,artifact.id]);
      await claim.finish(client,{artifactId:artifact.id,sourcePageId:page});
    });}finally{await claim.release();}
    assert.equal(await runnable(duplicate.id),true);
    await advanceWorkflowOnce(pool,1);
    const receipt=(await pool.query("SELECT evidence FROM workflow_results WHERE task_id=$1 AND result_key='$complete'",[duplicate.id])).rows[0];
    assert.equal(receipt.evidence.duplicateOfTaskId,job.workflow_task_id);
    assert.match(receipt.evidence.originalResultSha256,/^[a-f0-9]{64}$/u);
    assert.equal((await pool.query('SELECT state FROM workflow_tasks WHERE id=$1',[mismatch.id])).rows[0].state,'ready');
    assert.deepEqual((await pool.query('SELECT accepted_at,started_at FROM workflow_runs WHERE id=$1',[run.workflow_run_id])).rows[0],clocks);
    assert.equal((await pool.query('SELECT sha256 FROM source_documents WHERE id=$1',[document])).rows[0].sha256,hash);
    await transition(pool,'supersede',{runId:run.workflow_run_id,reason:'isolated_fixture_finished'});owned.splice(owned.indexOf(run.workflow_run_id),1);
  });
  await t.test('review retries ignore diagnostic reasons only and cannot reuse stale page evidence',async()=>{
    const {document,page,run}=await fixture();
    const insert=`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
      VALUES('runtime_review','source_page',$1,$2) ON CONFLICT(workload,resource_type,resource_id)
      WHERE state IN('queued','running','rate_limited') DO NOTHING RETURNING *`;
    const request={includeImage:true,ingestionRunId:run.id,sourceDocumentId:document,reasons:['required review']};
    const attempts=await Promise.all(Array.from({length:8},()=>pool.query(insert,[page,request])));
    assert.equal(attempts.reduce((n,result)=>n+result.rowCount!,0),1);
    const job=attempts.flatMap(result=>result.rows)[0];
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM workflow_tasks WHERE run_id=$1 AND kind='codex.runtime_review'",[run.workflow_run_id])).rows[0].n,1);
    const duplicate=await historicalDuplicate(job.workflow_task_id,{request:{...request,reasons:['another diagnostic']}});
    const mismatch=await historicalDuplicate(job.workflow_task_id,{request:{...request,includeImage:false}});
    assert.equal(await runnable(duplicate.id),false);
    assert.deepEqual(await proof(mismatch.id),[]);
    const claim=await WorkflowClaim.acquire(pool,'rockingest-runtime-review','background','codex.runtime_review',job.workflow_task_id);
    assert.ok(claim);
    try{await workflowOutput(pool,claim,async client=>{
      const review=randomUUID();
      await client.query(`UPDATE codex_jobs SET state='running',started_at=now(),input_json=input_json||jsonb_build_object(
        'reviewInputSha256',rockingest_review_input_sha256(resource_id)) WHERE id=$1`,[job.id]);
      await client.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,
        provider,prompt_version,deterministic_parser_version,status,summary_json)
        VALUES($1,$2,$3,$4,'codex-local','review-fixture','fixture-v1','pending','{"passRecommendation":"fail"}')`,[review,run.id,document,page]);
      await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
        VALUES($1,$2,'llm_runtime_review','codex-local',$3)`,[run.id,page,{reviewId:review,result:{passRecommendation:'fail'}}]);
      await client.query(`INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,
        ingestion_run_id,source_page_id,parser_version,validator_version,input_sha256,context_sha256,result_sha256)
        SELECT $1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,'fixture-v1','ai-extraction-review-v2',rockingest_review_input_sha256($5),$6,
          encode(sha256(convert_to((payload->'result')::text,'UTF8')),'hex')
        FROM extraction_artifacts WHERE payload->>'reviewId'=($2::uuid)::text`,[job.id,review,document,run.id,page,'b'.repeat(64)]);
      await client.query("UPDATE codex_jobs SET state='succeeded',finished_at=now() WHERE id=$1",[job.id]);
      assert.equal((await client.query('SELECT result_sha256 FROM workflow_duplicate_native_tasks WHERE task_id=$1',[duplicate.id])).rows[0].result_sha256,null,
        'a domain receipt without the durable completion is insufficient');
      await claim.finish(client,{reviewId:review,sourcePageId:page});
    });}finally{await claim.release();}
    assert.equal(await runnable(duplicate.id),true);
    const stale=await historicalDuplicate(job.workflow_task_id);
    await advanceWorkflowOnce(pool,1);
    assert.equal((await pool.query('SELECT state FROM workflow_tasks WHERE id=$1',[duplicate.id])).rows[0].state,'completed');
    await pool.query(`INSERT INTO candidate_entities(ingestion_run_id,source_document_id,source_page_id,entity_type,raw_payload)
      VALUES($1,$2,$3,'area','{"entityType":"area","name":{"value":"Changed evidence"}}')`,[run.id,document,page]);
    assert.equal(await runnable(stale.id),false,'changed candidate evidence requires a fresh review');
    assert.equal((await proof(stale.id))[0].result_sha256,null);
    assert.equal((await pool.query('SELECT count(*)::int AS n FROM fact_decisions WHERE source_document_id=$1',[document])).rows[0].n,0);
  });
});
