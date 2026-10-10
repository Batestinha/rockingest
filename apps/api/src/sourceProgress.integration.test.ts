import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {sourceProgress} from './sourceProgress.js';

const url=process.env.SOURCE_PROGRESS_TEST_DATABASE_URL;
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

test('durable image checkpoints advance progress without completing the current page; heartbeats and other runs do not',
  {skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const db=new pg.Client({connectionString:url});await db.connect();await db.query('BEGIN');
  try{
    const old=new Date(Date.now()-3600000).toISOString(),fresh=new Date().toISOString();
    async function fixture(assetTime:string,pageTimes=[old,old]){
      const document=randomUUID(),run=randomUUID(),pages=[randomUUID(),randomUUID()];
      await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,created_at)
        VALUES($1,'Checkpointed source.zip','application/zip',$2,$3,$4)`,
      [document,document.replaceAll('-','').repeat(2),'/isolated/'+document,old]);
      await db.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number,checkpoint_at,created_at)
        VALUES($1,$2,'queued',3,2,now(),$3)`,[run,document,old]);
      for(const [index,page] of pages.entries()){
        await db.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,created_at)
          VALUES($1,$2,$3,$4,$5)`,[page,document,run,index+1,pageTimes[index]]);
        const asset=randomUUID();
        await db.query(`INSERT INTO source_assets(id,source_document_id,source_page_id,asset_type,media_type,storage_path)
          VALUES($1,$2,$3,'captured_image','image/png',$4)`,[asset,document,page,'/isolated/'+asset]);
        await db.query(`INSERT INTO source_asset_evidence(source_asset_id,ingestion_run_id,source_document_id,source_page_id,
          sha256,original_sha256,byte_size,width,height,orientation_degrees,source_to_crop,source_locator,created_at)
          VALUES($1,$2,$3,$4,$5,$5,100,10,10,0,'[1,0,0,1,0,0]','{}',$6)`,
        [asset,run,document,page,asset.replaceAll('-','').repeat(2),index===0?old:assetTime]);
      }
      const workspace={sourceId:document,documentId:document,runId:run,processing:true,activity:'Queued for processing',
        subjects:[]} as unknown as FactWorkspace;
      return {document,run,pages,workspace};
    }
    const freshSource=await fixture(fresh),stalledSource=await fixture(old);
    const current=await sourceProgress(db,freshSource.workspace,'file');
    assert.deepEqual(current.extraction,{completed:1,total:3},'The saved but unfinished second page is not extracted');
    assert.deepEqual(current.sourceImages,{saved:2,currentPage:2,savedOnCurrentPage:1,lastSavedAt:fresh});
    assert.equal(current.lastProgressAt,fresh);
    assert.equal(current.issues.some(issue=>issue.stage==='Extraction'),false);
    assert.equal(current.remaining.find(row=>row.stage==='Pages to extract')?.count,2);
    assert.equal(current.automatedComplete,false);
    const stale=await sourceProgress(db,stalledSource.workspace,'file');
    assert.equal(stale.lastProgressAt,old,'A recent checkpoint heartbeat and another source\'s saved images do not advance this source');
    assert.ok(stale.issues.some(issue=>issue.stage==='Extraction'&&issue.code==='durable_progress_stalled'));
    await db.query(`INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence,created_at)
      VALUES('ingestion',$1,'pdf_layout:test','verified',$2,$3)`,[stalledSource.run,
      JSON.stringify({schemaVersion:'rockingest.work-receipt.v1',stage:'pdf_layout',result:{pageNumber:2}}),fresh]);
    const savedStage=await sourceProgress(db,stalledSource.workspace,'file');
    assert.deepEqual(savedStage.extraction,{completed:1,total:3});
    assert.deepEqual(savedStage.stageProgress,[{stage:'PDF processing stages',pageNumber:2,completedUnits:1,totalUnits:3,updatedAt:fresh}]);
    assert.equal(savedStage.issues.some(issue=>issue.stage==='Extraction'),false,
      'a durable model stage is progress even before a full page is extracted');
    assert.equal(savedStage.automatedComplete,false);
    await db.query('UPDATE ingestion_runs SET next_page_number=3 WHERE id=$1',[freshSource.run]);
    const advanced=await sourceProgress(db,freshSource.workspace,'file');
    assert.deepEqual(advanced.extraction,{completed:2,total:3});
    assert.equal(advanced.sourceImages?.currentPage,null);
    assert.equal(advanced.sourceImages?.savedOnCurrentPage,0);
    assert.equal(advanced.lastProgressAt,fresh,'Advancing a cursor alone does not manufacture newer durable work');
    const newlyPending=await fixture(fresh,[old,fresh]);
    const sha=newlyPending.document.replaceAll('-','').repeat(2);
    const job=(await db.query(`INSERT INTO source_page_presentation_jobs(source_page_id,source_sha256,recipe_version,created_at)
      VALUES($1,$2,'review-page-presentation-v1',$3) RETURNING id`,[newlyPending.pages[0],sha,old])).rows[0].id;
    const artifact=(await db.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload,created_at)
      VALUES($1,$2,'review-page-presentation-v1','page-presentation',$3,$4) RETURNING id`,[newlyPending.run,newlyPending.pages[0],
      JSON.stringify({sourceSha256:sha,jobId:job}),old])).rows[0].id;
    await db.query(`UPDATE source_page_presentation_jobs SET state='succeeded',artifact_id=$2,completed_at=$3 WHERE id=$1`,[job,artifact,old]);
    await db.query('UPDATE ingestion_runs SET next_page_number=3 WHERE id=$1',[newlyPending.run]);
    const newWork=await sourceProgress(db,newlyPending.workspace,'file');
    assert.deepEqual(newWork.presentation,{completed:1,total:3});
    assert.equal(newWork.issues.some(issue=>issue.stage==='Evidence presentation'),false,
      'A new unpresented page must not inherit the old timestamp of a previously drained presentation queue');
    const imagesJustFinished=await fixture(fresh);
    await db.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload,created_at)
      VALUES($1,$2,'source_asset_set_v1','lossless-source-crop','{}',$3)`,[imagesJustFinished.run,imagesJustFinished.pages[0],fresh]);
    const newlyReviewable=await sourceProgress(db,imagesJustFinished.workspace,'file');
    assert.equal(newlyReviewable.issues.some(issue=>issue.stage==='Fact checks'),false,
      'A page saved across several extraction quanta becomes reviewable after its complete asset set is retained');
    await db.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload,created_at)
      VALUES($1,$2,'source_asset_set_v1','lossless-source-crop','{}',$3),($1,$2,'source_asset_set_v1','lossless-source-crop','{}',$4)`,
    [stalledSource.run,stalledSource.pages[0],old,fresh]);
    assert.ok((await sourceProgress(db,stalledSource.workspace,'file')).issues.some(issue=>issue.stage==='Fact checks'),
      'Replaying a completed asset set cannot reset an already-eligible review clock');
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
      VALUES($1,$2,'failed','evidence_computation_invalid',now()) RETURNING id`,[initial,attempt])).rows[0].id;
    const workspace={sourceId:document,documentId:document,runId:run,processing:true,activity:'Reviewing source',subjects:[]} as unknown as FactWorkspace;
    const remains=async()=> (await sourceProgress(db,workspace,'file')).remaining.some(row=>row.stage==='Text recovery');
    assert.equal(await remains(),true);
    await adjudicate(2,'retry_with_recipe');assert.equal(await remains(),true,'Another attempt is still work');
    await adjudicate(3,'retain','f'.repeat(64));assert.equal(await remains(),true,'A different crop cannot resolve the failure');
    await adjudicate(4,'retain');assert.equal(await remains(),false);
    const progress=await sourceProgress(db,workspace,'file');
    assert.equal(progress.issues.some(issue=>issue.stage==='Text recovery'),false);
    assert.equal(progress.automatedComplete,false,'Resolving OCR does not waive other automated obligations');
    assert.equal((await db.query('SELECT state FROM ocr_retry_jobs WHERE id=$1',[failed])).rows[0].state,'failed',
      'The historical failure remains immutable');
    await adjudicate(5,'retry_with_recipe');assert.equal(await remains(),true,'A later retry reopens the obligation');
  }finally{await db.query('ROLLBACK');await db.end();}
});

test('source verification exposes immutable passes from the current job without claiming completion', {skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const db=new pg.Client({connectionString:url});await db.connect();await db.query('BEGIN');
  try{
    const old=new Date(Date.now()-3600000).toISOString(),fresh=new Date().toISOString();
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
      const job=(await db.query(`INSERT INTO topo_record_jobs(source_document_id,ingestion_run_id,
        source_sha256,source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages,created_at)
        VALUES($1,$2,$3,$3,$3,$3,'{}',2,$4) RETURNING id`,[document,run,hash,old])).rows[0].id;
      const workspace={sourceId:document,documentId:document,runId:run,processing:true,
        activity:'Verifying source',subjects:[]} as unknown as FactWorkspace;
      return {page,job,workspace,hash};
    }
    const current=await fixture(),other=await fixture();
    async function pass(source:typeof current,kind:string,at:string){
      const call=randomUUID();
      await db.query(`INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,
        state,input_sha256,finished_at,lease_expires_at)
        VALUES($1,$2,'gpt-5.6-sol',$3,$4,1,'succeeded',$5,now(),now()+interval '15 minutes')`,
      [call,connection,kind==='extraction'?'topo_extraction':'topo_verification',source.job,source.hash]);
      await db.query('INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES($1,$2)',[call,source.hash]);
      await db.query(`INSERT INTO topo_model_passes(job_id,source_page_id,pass_kind,source_evidence_sha256,
        source_sha256,run_sha256,inventory_sha256,image_sha256,model,reasoning_effort,prompt_sha256,
        output_json,output_sha256,created_at,agent_call_id,agent_output_sha256)
        VALUES($1,$2,$3,$4,$4,$4,$4,$4,'gpt-5.6-sol','high',$4,'{}',$4,$5,$6,$4)`,
      [source.job,source.page,kind,source.hash,at,call]);
    }
    const read=()=>sourceProgress(db,current.workspace,'file');
    assert.deepEqual((await read()).stageProgress,[{stage:'Source verification passes',pageNumber:null,
      completedUnits:0,totalUnits:4,updatedAt:null}]);
    await pass(current,'extraction',old);
    await db.query('UPDATE topo_record_jobs SET updated_at=now(),attempt_count=1 WHERE id=$1',[current.job]);
    await pass(other,'extraction',fresh);
    const partial=await read();
    assert.deepEqual(partial.stageProgress,[{stage:'Source verification passes',pageNumber:null,
      completedUnits:1,totalUnits:4,updatedAt:old}],'Heartbeats and another source do not advance these passes');
    assert.equal(partial.automatedComplete,false);
    assert.ok(partial.remaining.some(row=>row.stage==='Source verification'));
    await pass(current,'source_census',fresh);
    assert.deepEqual((await read()).stageProgress,[{stage:'Source verification passes',pageNumber:null,
      completedUnits:2,totalUnits:4,updatedAt:fresh}]);
    await db.query('UPDATE topo_record_jobs SET discrepancy_retry_count=1 WHERE id=$1',[current.job]);
    assert.equal((await read()).stageProgress?.[0]?.totalUnits,null,'Additional discrepancy passes have a variable count');
  }finally{await db.query('ROLLBACK');await db.end();}
});
