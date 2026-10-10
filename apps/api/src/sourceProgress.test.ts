import assert from 'node:assert/strict';
import test from 'node:test';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {projectSourceProgress,progressIssue} from './sourceProgress.js';
import {projectSourceHostStatus} from './sourceHostStatus.js';

const workspace={documentId:'document',processing:true,activity:'Queued for processing',subjects:[{facts:[
  {decision:'pending',ready:true},{decision:'pending',ready:false},{decision:'corrected',ready:false},{decision:'approved',ready:true}
]}]} as FactWorkspace;
const state={paused:false,jobs:[]};
test('partial capture, extraction, page checks and human readiness have separate denominators',()=>{
  const p=projectSourceProgress(workspace,'web',{snapshot_id:'s',snapshot_status:'completed',snapshot_pages:121,
    check_status:'completed',run_status:'queued',expected_pages:121,extracted_pages:27,verified_pages:5,presented_pages:0},state,[]);
  assert.deepEqual(p.capture,{state:'complete',pages:121,totalPages:121,discoveredPages:121,bytesReceived:null});
  assert.deepEqual(p.extraction,{completed:27,total:121});
  assert.deepEqual(p.verification,{completed:5,total:121});
  assert.deepEqual(p.facts,{ready:1,awaitingVerification:2,reviewed:1});
  assert.equal(p.automatedComplete,false);
  assert.equal(p.remaining.find(r=>r.stage==='Pages to extract')?.count,94);
});
test('a failed linked PDF stays visibly failed while other work is queued; stale successful errors do not',()=>{
  const p=projectSourceProgress({...workspace,documentId:null},'file',{capture_state:'failed',preparation_state:'failed',
    preparation_error:'pdf_unsupported_text_layer',size_bytes:98_000_000},state,[]);
  assert.equal(p.capture.state,'failed');assert.equal(p.extraction.total,null);
  assert.equal(p.issues[0]?.kind,'defect');assert.equal(p.issues[0]?.code,'pdf_unsupported_text_layer');
  const recovered=projectSourceProgress(workspace,'file',{capture_state:'promoted',preparation_state:'succeeded',
    preparation_error:'pdf_unsupported_text_layer',prepared_pages:20},state,[]);
  assert.deepEqual(recovered.issues,[]);assert.equal(recovered.extraction.total,20);
});
test('unknown crawl scope never becomes an invented percentage',()=>{
  const p=projectSourceProgress({...workspace,documentId:null},'web',{check_status:'processing',captured_pages:12,queued_pages:18},state,[]);
  assert.equal(p.capture.pages,12);assert.equal(p.capture.totalPages,null);assert.equal(p.capture.discoveredPages,30);
  assert.equal(p.automatedComplete,false);
});
test('host worker failure stays visible during executor backoff before another request is queued',()=>{
  const retryAt='2026-10-09T11:37:50Z';
  const p=projectSourceProgress(workspace,'web',{admission:[{stage:'Provider connection check',
    job:'rockingest-connection-check',reason:'retry_backoff',retryAt,starved:false,
    queuedAt:'2026-10-09T11:31:36Z',capacity:null}]},state,[]);
  assert.equal(p.issues[0]?.kind,'defect');
  assert.equal(p.issues[0]?.code,'worker_execution_failed');
  assert.equal(p.issues[0]?.retryAt,retryAt);
  assert.equal(p.automatedComplete,false);
});
test('current provider blockers remain visible beside running or queued tasks, with cooldown retry time',()=>{
  const retryAt='2026-10-07T22:00:00.000Z';
  const p=projectSourceProgress(workspace,'file',{}, {paused:false,jobs:[{kind:'review',state:'running',reason:null},
    {kind:'review',state:'blocked',reason:'agent_auth_unavailable'},
    {kind:'topo',state:'blocked',reason:'agent_account_cooldown',retryAt}]},[]);
  assert.equal(p.issues[0]?.kind,'external');assert.equal(p.issues[1]?.kind,'wait');assert.equal(p.issues[1]?.retryAt,retryAt);
  assert.equal(progressIssue('processing_failed','Fact checks').kind,'defect');
  const recovering=projectSourceProgress(workspace,'file',{}, {paused:false,jobs:[
    {kind:'review',state:'waiting',reason:'retry_backoff',retryAt,lastFailureCode:'invalid_structured_output'}]},[]);
  assert.equal(recovering.issues[0]?.kind,'defect','an automatic retry must not hide the current processing failure');
  assert.equal(recovering.issues[0]?.retryAt,retryAt);
});
test('human decisions are excluded from completion but evidence display and technical failures are not',()=>{
  const ready={...workspace,processing:false,subjects:[{facts:[{decision:'pending',ready:true}]}]} as FactWorkspace;
  const done={run_status:'completed',expected_pages:20,extracted_pages:20,verified_pages:20,presented_pages:20,
    topo_state:'succeeded',topo_verified:true};
  assert.equal(projectSourceProgress(ready,'file',done,state,[]).automatedComplete,true);
  assert.equal(projectSourceProgress(ready,'file',{...done,presented_pages:19},state,[]).automatedComplete,false);
  assert.equal(projectSourceProgress(ready,'file',done,state,[{stage:'Linked evidence',state:'failed'}]).automatedComplete,false);
});
test('host scheduling reports only a fresh public observation',()=>{
  const now=Date.parse('2026-10-07T21:00:00Z');
  const row={schemaVersion:'topomare.workload-summary.v1',availability:'current',observedAt:new Date(now).toISOString(),state:'paused'};
  assert.equal(projectSourceHostStatus(row,now).state,'paused');
  assert.equal(projectSourceHostStatus(row,now+120001).state,'unknown');
  assert.equal(projectSourceHostStatus({...row,availability:'stale'},now).state,'unknown');
});

test('completed pages and unrelated review progress cannot conceal an overdue final job',()=>{
  const old=new Date(Date.now()-3600000).toISOString(),fresh=new Date().toISOString();
  const done={run_status:'completed',expected_pages:8,extracted_pages:8,verified_pages:8,presented_pages:8,
    topo_state:'succeeded',topo_verified:true,verification_progress_at:fresh,
    final_review_jobs:[{stage:'Fact checks',state:'queued',created_at:old}]};
  const state={paused:false,jobs:[{kind:'review' as const,state:'queued' as const,reason:null}]};
  const read=(row=done)=>projectSourceProgress(workspace,'file',row,state,[]);
  assert.ok(read().issues.some(issue=>issue.stage==='Fact checks'&&issue.code==='durable_progress_stalled'));
  assert.equal(read().automatedComplete,false);
  assert.equal(read().remaining.find(row=>row.stage==='Fact checks')?.count,1,'Do not double-count projected jobs');
  assert.equal(read({...done,final_review_jobs:[{stage:'Fact checks',state:'queued',created_at:fresh}]}).issues.length,0,
    'A newly eligible job gets its own deadline');
});
