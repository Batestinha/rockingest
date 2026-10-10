import assert from 'node:assert/strict';
import {createHash,randomUUID} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import pg from 'pg';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {sourceProgress} from './sourceProgress.js';
import {transition} from './workflow.js';
import {completeResolvedOcrRetry} from './workflowCoordinator.js';

const url=process.env.SOURCE_PROGRESS_TEST_DATABASE_URL;
async function receiptTime(db:pg.Client,taskId:string,key:string){
  const result=(await db.query('SELECT created_at FROM workflow_results WHERE task_id=$1 AND result_key=$2',[taskId,key])).rows[0];
  return result.created_at.toISOString() as string;
}
async function own(db:pg.Client,taskId:string){
  const task=(await db.query('SELECT executor,service_class FROM workflow_tasks WHERE id=$1',[taskId])).rows[0];
  const token=randomUUID();
  await db.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
  await transition(db,'reconcile');
  assert.ok(await transition(db,'claim',{executor:task.executor,serviceClass:task.service_class,taskId,token,leaseSeconds:60}));
  const record=async(action:string,evidence:Record<string,unknown>,key?:string)=>{
    const saved=await transition(db,action,{taskId,token,key,evidence,
      sha256:createHash('sha256').update(JSON.stringify(evidence)).digest('hex'),successors:[]});
    return new Date((saved as unknown as {last_progress_at:string}).last_progress_at).toISOString();
  };
  return {token,checkpoint:(key:string,evidence:Record<string,unknown>)=>record('checkpoint',evidence,key),
    finish:(evidence:Record<string,unknown>)=>record('finish',evidence)};
}

test('PDF validation retains the page total from the same immutable preparation receipt', {skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const db=new pg.Client({connectionString:url});await db.connect();await db.query('BEGIN');
  try{
    const capture=randomUUID(),hash=capture.replaceAll('-','').repeat(2),recipe='progress-count-fixture';
    await db.query(`INSERT INTO source_captures(id,filename,media_type,input_sha256,size_bytes,received_path,state)
      VALUES($1,'Preparation handoff.pdf','application/pdf',$2,100,$3,'preparing')`,[capture,hash,'/isolated/'+capture]);
    const job=(await db.query(`INSERT INTO capture_preparation_jobs(capture_id,attempt,state,phase,recipe_version,checkpoint)
      VALUES($1,1,'running','cleaning_existing_ocr',$2,'{"completedPages":8,"totalPages":8}') RETURNING id`,[capture,recipe])).rows[0].id;
    const workspace={sourceId:capture,documentId:null,runId:null,processing:true,activity:'Preparing source',subjects:[]} as unknown as FactWorkspace;
    const read=()=>sourceProgress(db,workspace,'file');
    assert.deepEqual((await read()).extraction,{completed:0,total:8});
    async function receipt(inputSha256=hash,recipeVersion=recipe,state='completed',totalPages=8){
      await db.query(`INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
        VALUES('capture',$1,'cleaning_existing_ocr',$2,$3)`,[capture,state,
      JSON.stringify({inputSha256,recipeVersion,completedPages:8,totalPages})]);
    }
    await receipt();
    await db.query(`UPDATE capture_preparation_jobs SET phase='validation',checkpoint='{}' WHERE id=$1`,[job]);
    // Later, unrelated or failed evidence must not replace this capture's known total.
    await receipt('f'.repeat(64),recipe,'completed',99);
    await receipt(hash,'another-recipe','completed',99);
    await receipt(hash,recipe,'failed',99);
    const validating=await read();
    assert.equal(validating.capture.pages,8);
    assert.equal(validating.capture.totalPages,null,'Validation has not finished preparation');
    assert.deepEqual(validating.extraction,{completed:0,total:8});
    assert.equal(validating.remaining.find(row=>row.stage==='Pages to extract')?.count,8);
    assert.equal(validating.automatedComplete,false);
    await db.query(`UPDATE capture_preparation_jobs SET recipe_version='unobserved-recipe' WHERE id=$1`,[job]);
    assert.equal((await read()).extraction.total,null,'An unobserved recipe must not invent its page count');
  }finally{await db.query('ROLLBACK');await db.end();}
});

test('durable page and image work advances only its own source; native cursors and heartbeats cannot manufacture completion',
  {skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  const db=new pg.Client({connectionString:url});await db.connect();await db.query('BEGIN');
  try{
    async function fixture(){
      const document=randomUUID();
      await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
        VALUES($1,'Checkpointed climbing source.pdf','application/pdf',$2,$3)`,
        [document,document.replaceAll('-','').repeat(2),'/isolated/'+document]);
      const run=(await db.query(`INSERT INTO ingestion_runs(source_document_id,page_count,next_page_number)
        VALUES($1,3,2) RETURNING *`,[document])).rows[0];
      const pages=[];
      for(let number=1;number<=2;number++)pages.push((await db.query(`INSERT INTO source_pages(source_document_id,ingestion_run_id,page_number)
        VALUES($1,$2,$3) RETURNING id`,[document,run.id,number])).rows[0].id);
      const claim=await own(db,run.workflow_task_id);
      const savedAt=await claim.checkpoint('page:1',{pageId:pages[0],fixture:'complete first page'});
      const workspace={sourceId:document,documentId:document,runId:run.id,subjects:[]} as unknown as FactWorkspace;
      return {document,run,pages,claim,savedAt,workspace};
    }
    const current=await fixture(),other=await fixture();
    const read=()=>sourceProgress(db,current.workspace,'file');
    const before=await read();
    assert.deepEqual(before.extraction,{completed:1,total:3});
    assert.equal(before.lastProgressAt,current.savedAt,'another source cannot refresh this source');
    await db.query('UPDATE ingestion_runs SET checkpoint_at=now(),next_page_number=3 WHERE id=$1',[current.run.id]);
    await transition(db,'heartbeat',{taskId:current.run.workflow_task_id,token:current.claim.token,leaseSeconds:60});
    assert.deepEqual((await read()).extraction,{completed:1,total:3},'a native cursor is not a completed page receipt');
    assert.equal((await read()).lastProgressAt,current.savedAt,'a heartbeat is not progress');
    await db.query('UPDATE ingestion_runs SET next_page_number=2 WHERE id=$1',[current.run.id]);
    const asset=randomUUID();
    await db.query(`INSERT INTO source_assets(id,source_document_id,source_page_id,asset_type,media_type,storage_path)
      VALUES($1,$2,$3,'captured_image','image/png',$4)`,[asset,current.document,current.pages[1],'/isolated/'+asset]);
    const evidence=(await db.query(`INSERT INTO source_asset_evidence(source_asset_id,ingestion_run_id,source_document_id,source_page_id,
      sha256,original_sha256,byte_size,width,height,orientation_degrees,source_to_crop,source_locator,created_at)
      VALUES($1,$2,$3,$4,$5,$5,100,10,10,0,'[1,0,0,1,0,0]','{}',clock_timestamp()) RETURNING created_at`,
      [asset,current.run.id,current.document,current.pages[1],asset.replaceAll('-','').repeat(2)])).rows[0];
    const partial=await read();
    assert.deepEqual(partial.extraction,{completed:1,total:3});
    assert.deepEqual(partial.sourceImages,{saved:1,currentPage:2,savedOnCurrentPage:1,lastSavedAt:evidence.created_at.toISOString()});
    assert.equal(partial.lastProgressAt,evidence.created_at.toISOString());
    const stageAt=await current.claim.checkpoint('work:pdf_layout:page2',{pageId:current.pages[1],stage:'pdf_layout'});
    const staged=await read();
    assert.deepEqual(staged.extraction,{completed:1,total:3},'a saved model stage is not a finished page');
    assert.deepEqual(staged.stageProgress?.find(stage=>stage.stage==='Extraction checkpoints'),
      {stage:'Extraction checkpoints',pageNumber:null,completedUnits:2,totalUnits:null,
        updatedAt:await receiptTime(db,current.run.workflow_task_id,'work:pdf_layout:page2')});
    await other.claim.checkpoint('unrelated-progress',{retained:true});
    assert.equal((await read()).lastProgressAt,stageAt);
    await current.claim.checkpoint('page:2',{pageId:current.pages[1],fixture:'complete second page'});
    await db.query('UPDATE ingestion_runs SET next_page_number=3 WHERE id=$1',[current.run.id]);
    const advanced=await read();
    assert.deepEqual(advanced.extraction,{completed:2,total:3});
    assert.equal(advanced.sourceImages?.currentPage,null);
    assert.equal(advanced.remaining.find(stage=>stage.stage==='Pages to extract')?.count,1);
    assert.equal(advanced.automatedComplete,false);
  }finally{await db.query('ROLLBACK');await db.end();}
});

test('a failed OCR retry stays visible until a later final adjudication resolves the exact crop', {skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const db=new pg.Client({connectionString:url});await db.connect();await db.query('BEGIN');
  try{
    const document=randomUUID(),run=randomUUID(),page=randomUUID(),workspaceId=randomUUID(),crop='e'.repeat(64);
    await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'OCR retry regression.png','image/png',$2,$3)`,[document,document.replaceAll('-','').repeat(2),'/isolated/'+document]);
    await db.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number)
      VALUES($1,$2,'completed',1,2)`,[run,document]);
    await db.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number)
      VALUES($1,$2,$3,1)`,[page,document,run]);
    const extraction=(await db.query('SELECT workflow_task_id FROM ingestion_runs WHERE id=$1',[run])).rows[0];
    await (await own(db,extraction.workflow_task_id)).checkpoint('page:1',{pageId:page,fixture:'retained source page'});
    await db.query('INSERT INTO workspace_documents(id) VALUES($1)',[workspaceId]);
    const generation=(await db.query(`INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_source_document_id)
      VALUES($1,1,'provisional',$2) RETURNING id`,[workspaceId,document])).rows[0].id;
    const attempt=(await db.query(`INSERT INTO quality_attempts(generation_id,source_page_id,region_id,ordinal,effective_fingerprint,effective_input,state)
      VALUES($1,$2,'retained-region',1,$3,'{}','testing') RETURNING id`,[generation,page,crop])).rows[0].id;
    async function adjudicate(sequence:number,action:string,digest=crop){
      const review=(await db.query(`INSERT INTO llm_runtime_reviews(ingestion_run_id,source_document_id,source_page_id,provider,prompt_version,status)
        VALUES($1,$2,$3,'codex','fixture','reviewed') RETURNING id`,[run,document,page])).rows[0].id;
      return (await db.query(`INSERT INTO ocr_adjudications(ingestion_run_id,source_document_id,source_page_id,region_id,runtime_review_id,sequence,action,crop_sha256,payload)
        VALUES($1,$2,$3,'retained-region',$4,$5,$6,$7,'{}') RETURNING id`,[run,document,page,review,sequence,action,digest])).rows[0].id;
    }
    const initial=await adjudicate(1,'retry_with_recipe');
    const failed=(await db.query(`INSERT INTO ocr_retry_jobs(adjudication_id,quality_attempt_id,state,error_code,completed_at)
      VALUES($1,$2,'failed','evidence_computation_invalid',now()) RETURNING id,workflow_task_id`,[initial,attempt])).rows[0];
    const workspace={sourceId:document,documentId:document,runId:run,processing:true,activity:'Reviewing source',subjects:[]} as unknown as FactWorkspace;
    const remains=async()=> (await sourceProgress(db,workspace,'file')).remaining.some(row=>row.stage==='Text recovery');
    assert.equal(await remains(),true);
    await adjudicate(2,'retry_with_recipe');assert.equal(await remains(),true,'Another attempt is still work');
    await adjudicate(3,'retain','f'.repeat(64));assert.equal(await remains(),true,'A different crop cannot resolve the failure');
    assert.equal((await db.query('SELECT 1 FROM workflow_resolved_ocr_retries WHERE job_id=$1',[failed.id])).rowCount,0);
    const resolution=await adjudicate(4,'retain');
    assert.equal(await remains(),true,'The obligation remains visible until the fenced completion commits');
    const claim=await own(db,failed.workflow_task_id);
    assert.equal(await completeResolvedOcrRetry(db,{task:{id:failed.workflow_task_id},
      finish:async(_client,evidence)=>{await claim.finish(evidence);},
      defer:async()=>{throw new Error('The exact final crop should resolve this request');}}),true);
    assert.equal(await remains(),false);
    assert.equal((await db.query("SELECT evidence->>'resolvedByAdjudication' AS id FROM workflow_results WHERE task_id=$1 AND result_key='$complete'",[failed.workflow_task_id])).rows[0].id,resolution);
    const progress=await sourceProgress(db,workspace,'file');
    assert.equal(progress.issues.some(issue=>issue.stage==='Text recovery'),false);
    assert.equal(progress.automatedComplete,false,'Resolving OCR does not waive other automated obligations');
    assert.equal((await db.query('SELECT state FROM ocr_retry_jobs WHERE id=$1',[failed.id])).rows[0].state,'failed',
      'The historical failure remains immutable');
    assert.equal((await db.query('SELECT state FROM quality_attempts WHERE id=$1',[attempt])).rows[0].state,'cancelled',
      'The superseded quality attempt must not remain in progress');
    const later=await adjudicate(5,'retry_with_recipe');
    const nextAttempt=(await db.query(`INSERT INTO quality_attempts(generation_id,source_page_id,region_id,ordinal,effective_fingerprint,effective_input,state)
      VALUES($1,$2,'retained-region',2,$3,'{}','testing') RETURNING id`,[generation,page,'d'.repeat(64)])).rows[0].id;
    await db.query('INSERT INTO ocr_retry_jobs(adjudication_id,quality_attempt_id) VALUES($1,$2)',[later,nextAttempt]);
    assert.equal(await remains(),true,'A later retry registers a fresh obligation');
  }finally{await db.query('ROLLBACK');await db.end();}
});

test('source verification exposes immutable passes from the current job without claiming completion', {skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const db=new pg.Client({connectionString:url});await db.connect();await db.query('BEGIN');
  try{
    const old=new Date(Date.now()-3600000).toISOString(),fresh=new Date().toISOString();
    await db.query(await readFile(new URL('../../../tests/e2e/workflow-provider.sql',import.meta.url),'utf8'));
    const connection=randomUUID();
    await db.query(`INSERT INTO agent_connections(id,name,provider,access_type)
      VALUES($1,'Disposable source progress provider','openai','api')`,[connection]);
    async function fixture(){
      const document=randomUUID(),run=randomUUID(),page=randomUUID();
      const hash=document.replaceAll('-','').repeat(2);
      await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
        VALUES($1,'Verification progress.pdf','application/pdf',$2,$3)`,[document,hash,'/isolated/'+document]);
      await db.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number)
        VALUES($1,$2,'completed',2,3)`,[run,document]);
      await db.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number)
        VALUES($1,$2,$3,1)`,[page,document,run]);
      const extraction=(await db.query('SELECT workflow_task_id FROM ingestion_runs WHERE id=$1',[run])).rows[0];
      await (await own(db,extraction.workflow_task_id)).finish({fixture:'isolated upstream evidence boundary'});
      const job=(await db.query(`INSERT INTO topo_record_jobs(source_document_id,ingestion_run_id,
        source_sha256,source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages,created_at)
        VALUES($1,$2,$3,$3,$3,$3,'{}',2,$4) RETURNING id,workflow_task_id`,[document,run,hash,old])).rows[0];
      const claim=await own(db,job.workflow_task_id);
      const workspace={sourceId:document,documentId:document,runId:run,processing:true,
        activity:'Verifying source',subjects:[]} as unknown as FactWorkspace;
      return {page,job:job.id,taskId:job.workflow_task_id,claim,workspace,hash};
    }
    const current=await fixture(),other=await fixture();
    async function pass(source:typeof current,kind:string,at:string){
      const call=randomUUID();
      await db.query(`INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,
        state,input_sha256,finished_at,lease_expires_at)
        VALUES($1,$2,'gpt-5.6-sol',$3,$4,1,'succeeded',$5,now(),now()+interval '15 minutes')`,
      [call,connection,kind==='extraction'?'topo_extraction':'topo_verification',source.job,source.hash]);
      await db.query('INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES($1,$2)',[call,source.hash]);
      const saved=(await db.query(`INSERT INTO topo_model_passes(job_id,source_page_id,pass_kind,source_evidence_sha256,
        source_sha256,run_sha256,inventory_sha256,image_sha256,model,reasoning_effort,prompt_sha256,
        output_json,output_sha256,created_at,agent_call_id,agent_output_sha256)
        VALUES($1,$2,$3,$4,$4,$4,$4,$4,'gpt-5.6-sol','high',$4,'{}',$4,$5,$6,$4) RETURNING id`,
      [source.job,source.page,kind,source.hash,at,call])).rows[0];
      await source.claim.checkpoint('pass:'+saved.id,{passId:saved.id,kind});
      return receiptTime(db,source.taskId,'pass:'+saved.id);
    }
    const read=()=>sourceProgress(db,current.workspace,'file');
    const stage=async()=> (await read()).stageProgress?.find(value=>value.stage==='Source verification passes');
    assert.equal((await stage())?.completedUnits??0,0);
    const savedAt=await pass(current,'extraction',old);
    await db.query('UPDATE topo_record_jobs SET updated_at=now(),attempt_count=1 WHERE id=$1',[current.job]);
    await pass(other,'extraction',fresh);
    const partial=await read();
    assert.deepEqual(await stage(),{stage:'Source verification passes',pageNumber:null,
      completedUnits:1,totalUnits:null,updatedAt:savedAt},'Heartbeats and another source do not advance these passes');
    assert.equal(partial.automatedComplete,false);
    assert.ok(partial.remaining.some(row=>row.stage==='Source verification'));
    const censusAt=await pass(current,'source_census',fresh);
    assert.deepEqual(await stage(),{stage:'Source verification passes',pageNumber:null,
      completedUnits:2,totalUnits:null,updatedAt:censusAt});
    await db.query('UPDATE topo_record_jobs SET discrepancy_retry_count=1 WHERE id=$1',[current.job]);
    assert.equal((await stage())?.completedUnits,2,'Updating an operational counter cannot add or erase an immutable pass');
    assert.equal((await stage())?.totalUnits,null,'Additional discrepancy passes have a variable count');
  }finally{await db.query('ROLLBACK');await db.end();}
});
