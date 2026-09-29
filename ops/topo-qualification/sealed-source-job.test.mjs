import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createHash} from 'node:crypto';
import {runSealedSourceJob,sealedSources} from './sealed-source-job.mjs';

function fixture({environment='production',existing=false}={}) {
  const expected=sealedSources[environment],statements=[];
  const id=n=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`;
  const digest=n=>n.toString(16).padStart(64,'0');
  const sourcePath='/var/lib/rockingest/evidence/sealed-cabo.zip',mediaType='application/zip';
  const evidenceHash=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex');
  const pages=Array.from({length:121},(_,i)=>({id:id(i+1),pageNumber:i+1,
    sourceSha256:expected.sourceSha256,imageSha256:digest(i+1),rawSha256:digest(i+200),
    sourceUrl:`https://example.invalid/page-${i+1}`,sourceStoragePath:sourcePath,sourceMediaType:mediaType,
    imageStoragePath:`/var/lib/rockingest/evidence/page-${i+1}.png`,
    rawStoragePath:`/var/lib/rockingest/evidence/page-${i+1}.html`,rawArchiveStoragePath:null,
    text:`Printed page ${i+1}`,layoutText:`Printed page ${i+1}`,
    artifact:{source:{kind:'web_snapshot'},mode:'http_ssr_dom'},
    units:Array.from({length:i<15?8:7},()=>({kind:'route_row',pageId:id(i+1)})),
    imageRegions:Array.from({length:i<8?16:17},(_,index)=>({regionKey:String(index),
      sha256:digest(index+1000),archiveStoragePath:`blobs/${index}`}))}));
  for(const page of pages)page.artifact.imageRegions=structuredClone(page.imageRegions);
  const source={...expected,id:expected.documentId,sha256:expected.sourceSha256,source_kind:'web_snapshot',
    storage_path:sourcePath,media_type:mediaType,
    source_status:'processed',run_id:expected.runId,run_status:'completed',next_page_number:122,
    page_count:121,cycle_allowed:true};
  const current={source,run:{id:expected.runId},captureComplete:true,sourceReadable:true,
    expectedPageCount:121,pages,imageSha256ByPage:Object.fromEntries(pages.map(p=>[p.id,p.imageSha256])),
    sourceEvidenceSha256:digest(900),runEvidenceSha256:digest(901)};
  const validJob={id:id(900),state:'queued',source_document_id:expected.documentId,
    ingestion_run_id:expected.runId,source_sha256:expected.sourceSha256,
    source_evidence_sha256:current.sourceEvidenceSha256,run_sha256:current.runEvidenceSha256,
    inventory_sha256:evidenceHash(pages.flatMap(p=>p.units)),total_pages:121,input_json:{pages}};
  let job=existing?structuredClone(validJob):undefined,pending=false,released=false;
  const counters={nativeSourceChecks:0,nativeEnqueues:0,locks:0};
  const client={async query(sql,values) {
    statements.push({sql,values});
    if(sql.startsWith('SELECT d.id'))return {rows:[source]};
    if(sql.includes('FROM topo_record_jobs'))return {rows:job?[job]:[]};
    if(sql==='COMMIT')pending=false;
    if(sql==='ROLLBACK'&&pending){job=undefined;pending=false;}
    return {rows:[]};
  },release(){released=true;}};
  const deps={pool:{async connect(){return client;}},
    async currentTopoSource(){counters.nativeSourceChecks++;return current;},
    enumerateTopoUnits:pages=>pages.flatMap(p=>p.units),evidenceHash,
    async lockDocument(){counters.locks++;},
    async enqueueTopoRecords(_client,documentId){
      assert.equal(documentId,expected.documentId);counters.nativeEnqueues++;
      job=structuredClone(validJob);pending=true;return {id:job.id};
    }};
  return {deps,current,source,validJob,counters,statements,client,
    get job(){return job;},set job(value){job=value;},get released(){return released;}};
}

test('machine command uses native enqueue and commits one source-bound job without human attribution',async()=>{
  const f=fixture(),receipt=await runSealedSourceJob(f.deps,{action:'enqueue'});
  assert.equal(receipt.modelJobsQueued,1);assert.equal(receipt.existingJobReused,false);
  assert.equal(receipt.machinePrincipal,'machine:sealed-topo-qualification');
  for(const field of ['reviewWrites','approvalsCreated','catalogProposalWrites'])assert.equal(receipt[field],0);
  assert.equal(receipt.productionAcceptance,false);assert.equal('platformUserId' in receipt,false);
  assert.deepEqual(f.counters,{nativeSourceChecks:0,nativeEnqueues:1,locks:1});
  assert.equal(f.statements.at(-1).sql,'COMMIT');assert.equal(f.released,true);
  assert.ok(f.statements.every(({sql})=>!/^\s*(INSERT|UPDATE|DELETE)/iu.test(sql)));
});

test('incomplete, changed, inactive and replaced source evidence never reaches native enqueue',async()=>{
  const variants=[['source_status','processing'],['run_status','processing'],['page_count',120],
    ['next_page_number',121],['cycle_allowed',false],['sha256','a'.repeat(64)],
    ['run_id','11111111-1111-4111-8111-111111111111'],['source_kind','zip']];
  for(const [field,value] of variants) {
    const f=fixture();f.source[field]=value;
    await assert.rejects(runSealedSourceJob(f.deps,{action:'enqueue'}));
    assert.equal(f.counters.nativeEnqueues,0);assert.equal(f.counters.nativeSourceChecks,0);
    assert.equal(f.statements.at(-1).sql,'ROLLBACK');assert.equal(f.released,true);
  }
});

test('existing active and succeeded jobs are verified and reused, preserving approvals',async()=>{
  for(const state of ['queued','running','passes_complete','finalizing','succeeded']) {
    const f=fixture({existing:true});f.job.state=state;
    const before=structuredClone(f.job),receipt=await runSealedSourceJob(f.deps,{action:'enqueue'});
    assert.equal(receipt.existingJobReused,true);assert.equal(receipt.modelJobsQueued,0);
    assert.equal(f.counters.nativeEnqueues,0);assert.equal(f.counters.nativeSourceChecks,1);
    assert.deepEqual(f.job,before);
  }
});

test('failed, stale and misbound existing jobs fail instead of restarting model work',async()=>{
  const variants=[['state','failed'],['source_sha256','b'.repeat(64)],
    ['ingestion_run_id','11111111-1111-4111-8111-111111111111'],
    ['source_evidence_sha256','b'.repeat(64)],['run_sha256','b'.repeat(64)],['total_pages',120]];
  for(const [field,value] of variants) {
    const f=fixture({existing:true});f.job[field]=value;
    await assert.rejects(runSealedSourceJob(f.deps,{action:'enqueue'}));
    assert.equal(f.counters.nativeEnqueues,0);assert.equal(f.statements.at(-1).sql,'ROLLBACK');
  }
});

test('read-only QA checks use native source hashing and cannot queue a job',async()=>{
  const f=fixture({environment:'qa',existing:true});f.job.state='succeeded';
  const before=structuredClone(f.job),receipt=await runSealedSourceJob(f.deps,{environment:'qa'});
  assert.equal(receipt.modelJobsQueued,0);assert.deepEqual(f.job,before);
  assert.equal(f.statements[0].sql,'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY');
  assert.equal(f.counters.locks,0);assert.equal(f.counters.nativeEnqueues,0);
  await assert.rejects(runSealedSourceJob(f.deps,{environment:'qa',action:'enqueue'}),{code:'qa_read_only'});
});

test('native enqueue failures and malformed new inputs roll back the candidate job',async()=>{
  const failed=fixture();failed.deps.enqueueTopoRecords=async()=>{throw Object.assign(new Error('Unreadable bytes'),{code:'topo_image_unreadable'});};
  await assert.rejects(runSealedSourceJob(failed.deps,{action:'enqueue'}),{code:'topo_image_unreadable'});
  assert.equal(failed.statements.at(-1).sql,'ROLLBACK');
  for(const change of [job=>job.input_json.pages.pop(),job=>job.input_json.pages[0].sourceSha256='a'.repeat(64),
    job=>job.input_json.pages[0].rawSha256=null,job=>job.input_json.pages[0].units.pop(),
    job=>job.input_json.pages[0].imageRegions.pop()]) {
    const f=fixture();change(f.validJob);
    await assert.rejects(runSealedSourceJob(f.deps,{action:'enqueue'}));
    assert.equal(f.job,undefined);assert.equal(f.statements.at(-1).sql,'ROLLBACK');
  }
});

test('missing source bytes, image bindings, OCR adjudication and census changes block reuse',async()=>{
  for(const change of [f=>f.current.sourceReadable=false,f=>f.current.captureComplete=false,
    f=>f.current.pages[0].pageNumber=2,f=>delete f.current.imageSha256ByPage[f.current.pages[0].id],
    f=>f.current.pages[0].artifact.ocrRegionSet={},f=>f.current.pages[0].units.pop()]) {
    const f=fixture({existing:true});change(f);
    await assert.rejects(runSealedSourceJob(f.deps,{action:'enqueue'}));
    assert.equal(f.counters.nativeEnqueues,0);assert.equal(f.statements.at(-1).sql,'ROLLBACK');
  }
});

test('unsupported environment and action are rejected before accessing any database',async()=>{
  const f=fixture();
  for(const options of [{environment:'frozen'},{action:'approve'},{action:'resolve-image'}])
    await assert.rejects(runSealedSourceJob(f.deps,options),{code:'invalid_operation'});
  assert.deepEqual(f.statements,[]);
});

test('tampered retained page, row and original-image bindings block reuse',async()=>{
  for(const change of [job=>job.input_json.pages[0].id=job.input_json.pages[1].id,
    job=>job.input_json.pages[0].imageSha256='c'.repeat(64),
    job=>job.input_json.pages[0].rawSha256='c'.repeat(64),
    job=>job.input_json.pages[0].units[0].rawText='changed printed row',
    job=>job.input_json.pages[0].imageRegions[0].sha256='c'.repeat(64),
    job=>job.input_json.pages[0].imageRegions[0].archiveStoragePath='another blob',
    job=>job.inventory_sha256='c'.repeat(64)]) {
    const f=fixture({existing:true});change(f.job);
    await assert.rejects(runSealedSourceJob(f.deps,{action:'enqueue'}));
    assert.equal(f.counters.nativeEnqueues,0);assert.equal(f.statements.at(-1).sql,'ROLLBACK');
  }
});

test('retained layout, storage paths and original-image metadata must match native source context',async()=>{
  const changes=[page=>page.sourceUrl='https://example.invalid/other',
    page=>page.sourceStoragePath='/var/lib/rockingest/evidence/other.zip',
    page=>page.sourceMediaType='application/pdf',page=>page.imageStoragePath='/other.png',
    page=>page.rawStoragePath='/other.html',page=>page.rawArchiveStoragePath='another blob',
    page=>page.layoutText='Different printed layout',
    page=>page.imageRegions[0].boundingBox={x:1,y:2,width:3,height:4},
    page=>page.imageRegions[0].mediaType='image/png',
    page=>page.imageRegions[0].sourceUrl='https://example.invalid/other-image'];
  for(const change of changes) {
    const f=fixture({existing:true});change(f.job.input_json.pages[0]);
    await assert.rejects(runSealedSourceJob(f.deps,{action:'enqueue'}));
    assert.equal(f.counters.nativeEnqueues,0);assert.equal(f.statements.at(-1).sql,'ROLLBACK');
  }
});
