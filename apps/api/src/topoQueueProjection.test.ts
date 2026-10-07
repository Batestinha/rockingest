import assert from 'node:assert/strict';
import test from 'node:test';
import {projectTopoSummary,sourceTopoProjection} from './topoQueueProjection.js';
import {pageRecordsSha256} from './topoRecords.js';

const revision=()=>({id:'revision',ingestion_run_id:'run',source_sha256:'source',topo_job_id:'job',
  source_evidence_sha256:'evidence',source_units:[],records:[],verification_receipt:{ready:false,
    counts:{routeRows:76},issues:[{code:'visual_verification_required'}]},approval_id:null});
const job=(state='succeeded')=>({id:'job',state,completed_pages:5,total_pages:5,error_code:null});
test('queue distinguishes model work, review, genuine discrepancies, failure and immutable approval',()=>{
  assert.equal(projectTopoSummary(null,null,'run','source'),null);
  for(const state of ['queued','running','passes_complete','finalizing'])
    assert.equal(projectTopoSummary(job(state),revision(),'run','source')?.state,'processing');
  assert.equal(projectTopoSummary(job(),revision(),'run','source')?.state,'review');
  const discrepant={...revision(),verification_receipt:{ready:false,issues:[{code:'census_record_difference'}]}};
  assert.equal(projectTopoSummary(job(),discrepant,'run','source')?.state,'needs_attention');
  assert.equal(projectTopoSummary(job('failed'),revision(),'run','source')?.state,'failed');
  const approved={...revision(),approval_id:'approval',verification_receipt:{ready:true,issues:[]}};
  assert.equal(projectTopoSummary(job(),approved,'run','source')?.state,'completed');
  assert.equal(projectTopoSummary(job(),approved,'run','source')?.reviewStatus,'approved');
  for(const [run,source] of [['new-run','source'],['run','changed-source']]) {
    const summary=projectTopoSummary(job(),approved,run!,source!);
    assert.equal(summary?.state,'needs_attention');assert.equal(summary?.reviewStatus,'pending');
  }
  const newer=projectTopoSummary({...job('running'),id:'new-job'},approved,'run','source');
  assert.equal(newer?.revisionCurrent,false);assert.equal(newer?.reviewStatus,'pending');
  assert.equal(newer?.state,'processing');
});
test('page review binds retained facts to their source units and current visual checks to exact record content',async()=>{
  const units=[{key:'u',pageId:'p1',pageNumber:1,kind:'place_heading' as const,rawText:'Baía',locator:{pageNumber:1}}];
  const records=[{key:'r',sourceUnitKey:'u',kind:'area' as const,fields:{name:'Baía'},citations:{},extraction:'deterministic' as const}];
  const rev={...revision(),source_units:units,records};
  const digest=pageRecordsSha256(units,records,'p1');
  const checks=[{source_page_id:'p1',source_evidence_sha256:'changed-evidence',page_records_sha256:digest,decision:'verified'},
    {source_page_id:'p1',source_evidence_sha256:'evidence',page_records_sha256:'old-records',decision:'verified'},
    {source_page_id:'p1',source_evidence_sha256:'evidence',page_records_sha256:digest,decision:'verified',reviewer_user_id:'human'}];
  const client={query:async(sql:string)=>({rows:sql.includes('FROM topo_record_jobs')?[job()]:
    sql.includes('FROM topo_record_revisions')?[rev]:sql.includes('SELECT sha256')?[{sha256:'source'}]:
    sql.includes('rockingest_review_completion')?[{value:{complete:true,reviewed:1,expected:1,pages:1}}]:
    sql.includes('FROM llm_runtime_review_findings')||sql.includes('FROM document_issue_resolutions')?[]:checks})};
  const projected=await sourceTopoProjection(client as any,'document','run');
  assert.deepEqual(projected?.records,records);assert.equal(projected?.pageCheck('p1')?.reviewer_user_id,'human');
  assert.equal(projected?.pageCheck('p2'),null);
  const stale=await sourceTopoProjection(client as any,'document','new-run');
  assert.equal(stale?.pageCheck('p1'),null);
});
