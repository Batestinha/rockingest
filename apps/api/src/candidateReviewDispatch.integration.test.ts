import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {claimCodexJob,nextCandidateAutomationJob,checkpointCandidateReviewJob,succeedCodexJob} from './codexJobQueue.js';
import {sourceProgress} from './sourceProgress.js';
import {WorkflowClaim} from './workflow.js';

const url=process.env.AI_EXTRACTION_REVIEW_TEST_DATABASE_URL;
test('native final-review dispatch, eligibility and visible overdue jobs',{skip:!url},async t=>{
  assert.equal(new URL(url!).pathname,'/rockingest_ai_review_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const db=new pg.Pool({connectionString:url}),account=randomUUID(),runs:string[]=[];
  const original=(await db.query('SELECT routing FROM processing_settings WHERE singleton')).rows[0].routing;
  const old=new Date(Date.now()-3600000).toISOString(),fresh=new Date().toISOString();
  try{
    const primary={provider:'compatible',accessType:'api',endpoint:'http://rockingest-local-model:8000/v1',
      model:'fixture-review',reasoningSettings:{},accountPreferences:[account]};
    await db.query(`INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
      VALUES($1,'Isolated final-review provider','compatible','api',$2,$3)`,[account,primary.endpoint,
      {verifiedConfigurations:[{model:primary.model,reasoningSettings:{},vision:true,
        nativeContract:'2026-10-06.1',verifiedAt:'2026-10-08T00:00:00Z'}]}]);
    const routing={version:3,preferredAccountId:null,tasks:Object.fromEntries(
      ['runtime_review','candidate_review','targeted_repair'].map(task=>[task,{primary,fallbacks:[]}]))};
    await db.query('UPDATE processing_settings SET routing=$1 WHERE singleton',[routing]);
    async function source(receiptAt=old,completeExtraction=true){
      const document=randomUUID(),run=randomUUID(),page=randomUUID(),job=randomUUID(),review=randomUUID();runs.push(run);
      await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,created_at)
        VALUES($1,'Final review regression.pdf','application/pdf',$2,'/isolated/final-review.pdf',$3)`,
      [document,document.replaceAll('-','').repeat(2),old]);
      await db.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number,completed_at)
        VALUES($1,$2,'completed',1,2,$3)`,[run,document,old]);
      await db.query('INSERT INTO source_cycles(id,source_document_id) VALUES($1,$2) ON CONFLICT DO NOTHING',[run,document]);
      await db.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content,created_at)
        VALUES($1,$2,$3,1,'1 Atlantic route 6a',$4)`,[page,document,run,old]);
      const binding=(await db.query('SELECT workflow_task_id FROM ingestion_runs WHERE id=$1',[run])).rows[0];
      const extraction=await WorkflowClaim.acquire(db,'rockingest-ingestion','foreground','source.extract',binding.workflow_task_id);assert.ok(extraction);
      try{
        await extraction.checkpoint(db,'page:1',{sourcePageId:page,fixture:'upstream extraction boundary'});
        if(completeExtraction)await extraction.finish(db,{pages:1,fixture:'upstream extraction boundary'});
        else await extraction.defer(db,'quantum_complete');
      }finally{await extraction.release();}
      await db.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at,created_at)
        VALUES($1,'runtime_review','source_page',$2,'running',jsonb_build_object('ingestionRunId',$3::text,
          'reviewInputSha256',rockingest_review_input_sha256($2)),$4,$4)`,[job,page,run,old]);
      await db.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,
        provider,prompt_version,deterministic_parser_version,status,summary_json,created_at)
        VALUES($1,$2,$3,$4,'codex-local','review-fixture','fixture-v1','pending','{}',$5)`,[review,run,document,page,receiptAt]);
      await db.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
        VALUES($1,$2,'llm_runtime_review','codex-local',jsonb_build_object('reviewId',$3::text,'result','{}'::jsonb))`,[run,page,review]);
      await db.query(`INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,
        ingestion_run_id,source_page_id,parser_version,validator_version,input_sha256,context_sha256,result_sha256,created_at)
        SELECT $1,$2,$3,$4,$5,'fixture-v1','ai-extraction-review-v2',rockingest_review_input_sha256($5),$6,
          encode(sha256(convert_to((payload->'result')::text,'UTF8')),'hex'),$7
        FROM extraction_artifacts WHERE payload->>'reviewId'=($2::uuid)::text`,[job,review,document,run,page,'b'.repeat(64),receiptAt]);
      await db.query("UPDATE codex_jobs SET state='succeeded',finished_at=$2 WHERE id=$1",[job,receiptAt]);
      const reviewTask=(await db.query('SELECT workflow_task_id FROM codex_jobs WHERE id=$1',[job])).rows[0].workflow_task_id;
      const reviewOwner=await WorkflowClaim.acquire(db,'rockingest-runtime-review','background','codex.runtime_review',reviewTask);assert.ok(reviewOwner);
      try{await reviewOwner.finish(db,{jobId:job,fixture:'upstream native review boundary'});}finally{await reviewOwner.release();}
      assert.equal((await db.query('SELECT rockingest_page_adjudications_complete($1) AS ready',[run])).rows[0].ready,true);
      return {run,document,workspace:{sourceId:document,documentId:document,runId:run,
        processing:true,activity:'Queued for processing',subjects:[]} as unknown as FactWorkspace};
    }
    async function enqueue(run:string,workload:'candidate_review'|'targeted_repair',at=old){
      return (await db.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json,created_at,available_at)
        VALUES($1,'ingestion_run',$2,$3,$4,$4) RETURNING id`,[workload,run,
        workload==='targeted_repair'?{task:'match_topo_labels'}:{},at])).rows[0].id as string;
    }
    const end=()=>db.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY($1)",[runs]);
    await t.test('eligible repairs alternate with a continuing review backlog across worker restarts',async()=>{
      const a=await source(),b=await source();
      await enqueue(a.run,'candidate_review');await enqueue(b.run,'candidate_review');
      const repairs=[await enqueue(a.run,'targeted_repair'),await enqueue(b.run,'targeted_repair')];
      const served:string[]=[],repairIds:string[]=[];
      for(let i=0;i<8;i++){
        const next=await nextCandidateAutomationJob(db);assert.ok(next);
        const claimed=await claimCodexJob(db,next.workload);assert.equal(claimed?.id,next.id);assert.ok(claimed);
        served.push(claimed.workload);if(claimed.workload==='targeted_repair')repairIds.push(claimed.id);
        try{await succeedCodexJob(db,claimed);}finally{await claimed.workflow!.release();}
        // A new process reads immutable dispatch receipts; no in-memory turn flag.
        await enqueue(claimed.resourceId,claimed.workload as 'candidate_review'|'targeted_repair',fresh);
      }
      assert.equal(served.filter(kind=>kind==='candidate_review').length,4);
      assert.equal(served.filter(kind=>kind==='targeted_repair').length,4);
      assert.ok(repairs.every(id=>repairIds.slice(0,2).includes(id)),'Both sources receive a repair turn despite a continuing review backlog');
      assert.ok(repairs.every(id=>repairIds.includes(id)));
      await end();
    });
    await t.test('bounded yields preserve immutable attempt history and provider and extraction gates still apply',async()=>{
      const a=await source();const id=await enqueue(a.run,'candidate_review');
      const next=await nextCandidateAutomationJob(db);assert.equal(next?.id,id);
      const job=await claimCodexJob(db,'candidate_review');assert.ok(job);
      try{await checkpointCandidateReviewJob(db,job);}finally{await job.workflow!.release();}
      assert.deepEqual((await db.query('SELECT state,attempt_count FROM codex_jobs WHERE id=$1',[id])).rows[0],
        {state:'queued',attempt_count:1});
      const attempted=await claimCodexJob(db,'candidate_review');assert.ok(attempted);
      const call=randomUUID();
      await db.query(`INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,
        state,input_sha256,finished_at,lease_expires_at)
        VALUES($1,$2,'fixture-review','candidate_review',$3,1,'succeeded',$4,now(),now()+interval '1 minute')`,
      [call,account,id,'b'.repeat(64)]);
      try{await checkpointCandidateReviewJob(db,attempted);}finally{await attempted.workflow!.release();}
      assert.deepEqual((await db.query(`SELECT state,attempt_count,input_json->>'reviewContinuation' AS continuation
        FROM codex_jobs WHERE id=$1`,[id])).rows[0],{state:'queued',attempt_count:2,continuation:'true'},
      'A multi-call repair keeps the earlier provider attempt when later staging exhausts its deadline');
      assert.equal((await db.query('SELECT state FROM agent_calls WHERE id=$1',[call])).rows[0].state,'succeeded');
      await db.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);
      assert.equal(await nextCandidateAutomationJob(db),null);
      await db.query('UPDATE agent_connections SET enabled=true WHERE id=$1',[account]);
      await end();
      const unfinished=await source(old,false);await enqueue(unfinished.run,'candidate_review');
      assert.equal(await nextCandidateAutomationJob(db),null,'An unfinished extraction cannot be bypassed by batching');
      await end();
    });
    await t.test('the UI exposes all final obligations and never treats a native review receipt as complete page evidence',async()=>{
      const a=await source();await enqueue(a.run,'targeted_repair');await enqueue(a.run,'candidate_review',fresh);
      const p=await sourceProgress(db,a.workspace,'file');
      assert.equal(p.automatedComplete,false);assert.ok(p.workflow);
      assert.equal(p.verification.completed,0,'Presentation and the page completion audit are still required');
      assert.equal(p.remaining.find(r=>r.stage==='Fact checks')?.count,1);
      assert.equal(p.remaining.find(r=>r.stage==='Source matching and repair')?.count,1);
      assert.ok(p.workflow.remainingTasks>=3);
      await db.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);
      const blocked=await sourceProgress(db,a.workspace,'file');
      assert.ok(blocked.issues.some(issue=>issue.stage==='Fact checks'&&issue.kind==='external'));
      assert.equal(blocked.automatedComplete,false);
      await end();
    });
  }finally{
    await db.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY($1)",[runs]);
    await db.query('UPDATE processing_settings SET routing=$1 WHERE singleton',[original]);
    await db.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);await db.end();
  }
});
