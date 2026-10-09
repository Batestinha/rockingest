import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {sourceProgress} from './sourceProgress.js';

const url=process.env.SOURCE_PROGRESS_TEST_DATABASE_URL;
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
  }finally{await db.query('ROLLBACK');await db.end();}
});
