import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {claimCodexJob,nextCandidateAutomationJob,checkpointCandidateReviewJob,succeedCodexJob} from './codexJobQueue.js';
import {sourceProgress} from './sourceProgress.js';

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
    async function source(receiptAt=old){
      const document=randomUUID(),run=randomUUID(),page=randomUUID(),job=randomUUID(),review=randomUUID();runs.push(run);
      await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,created_at)
        VALUES($1,'Final review regression.pdf','application/pdf',$2,'/isolated/final-review.pdf',$3)`,
      [document,document.replaceAll('-','').repeat(2),old]);
      await db.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number,completed_at)
        VALUES($1,$2,'completed',1,2,$3)`,[run,document,old]);
      await db.query('INSERT INTO source_cycles(id,source_document_id) VALUES($1,$2) ON CONFLICT DO NOTHING',[run,document]);
      await db.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content,created_at)
        VALUES($1,$2,$3,1,'1 Atlantic route 6a',$4)`,[page,document,run,old]);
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
        await succeedCodexJob(db,claimed);
        // A new process reads immutable dispatch receipts; no in-memory turn flag.
        await enqueue(claimed.resourceId,claimed.workload as 'candidate_review'|'targeted_repair',fresh);
      }
      assert.deepEqual(served,['candidate_review','targeted_repair','candidate_review','targeted_repair',
        'candidate_review','targeted_repair','candidate_review','targeted_repair']);
      assert.ok(repairs.every(id=>repairIds.includes(id)));
      await end();
    });
    await t.test('unattempted deadline exhaustion requeues without spending an attempt; provider gates still apply',async()=>{
      const a=await source();const id=await enqueue(a.run,'candidate_review');
      const next=await nextCandidateAutomationJob(db);assert.equal(next?.id,id);
      const job=await claimCodexJob(db,'candidate_review');assert.ok(job);
      await checkpointCandidateReviewJob(db,job);
      assert.deepEqual((await db.query('SELECT state,attempt_count FROM codex_jobs WHERE id=$1',[id])).rows[0],
        {state:'queued',attempt_count:0});
      const attempted=await claimCodexJob(db,'candidate_review');assert.ok(attempted);
      const call=randomUUID();
      await db.query(`INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,
        state,input_sha256,finished_at,lease_expires_at)
        VALUES($1,$2,'fixture-review','candidate_review',$3,1,'succeeded',$4,now(),now()+interval '1 minute')`,
      [call,account,id,'b'.repeat(64)]);
      await checkpointCandidateReviewJob(db,attempted);
      assert.deepEqual((await db.query(`SELECT state,attempt_count,input_json->>'reviewContinuation' AS continuation
        FROM codex_jobs WHERE id=$1`,[id])).rows[0],{state:'queued',attempt_count:1,continuation:'true'},
      'A multi-call repair keeps the earlier provider attempt when later staging exhausts its deadline');
      assert.equal((await db.query('SELECT state FROM agent_calls WHERE id=$1',[call])).rows[0].state,'succeeded');
      await db.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);
      assert.equal(await nextCandidateAutomationJob(db),null);
      await db.query('UPDATE agent_connections SET enabled=true WHERE id=$1',[account]);
      await db.query('UPDATE ingestion_runs SET page_count=2 WHERE id=$1',[a.run]);
      assert.equal(await nextCandidateAutomationJob(db),null,'Missing page evidence cannot be bypassed by batching');
      await end();
    });
    await t.test('current eligible final jobs remain visibly overdue after every page is checked',async()=>{
      const a=await source();await enqueue(a.run,'targeted_repair');await enqueue(a.run,'candidate_review',fresh);
      const p=await sourceProgress(db,a.workspace,'file');
      assert.deepEqual(p.verification,{completed:1,total:1});
      assert.ok(p.issues.some(i=>i.stage==='Fact checks'&&i.code==='durable_progress_stalled'));
      assert.equal(p.remaining.find(r=>r.stage==='Fact checks')?.count,2);
      const newlyReady=await source(fresh);await enqueue(newlyReady.run,'targeted_repair');
      assert.equal((await sourceProgress(db,newlyReady.workspace,'file')).issues.some(i=>i.stage==='Fact checks'),false,
        'Old arrival is not old eligibility while evidence was unavailable');
      await end();
    });
  }finally{
    await db.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY($1)",[runs]);
    await db.query('UPDATE processing_settings SET routing=$1 WHERE singleton',[original]);
    await db.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);await db.end();
  }
});
