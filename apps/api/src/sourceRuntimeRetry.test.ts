import assert from 'node:assert/strict';
import test from 'node:test';
import {enqueueSourceRuntimeRetry,reviewFailureMessage,sourceRuntimeJobs} from './sourceRuntimeRetry.js';
import type {EvidenceClient} from './evidenceReviewStore.js';

const input={documentId:'document',cycleId:'cycle',pageId:'page',jobId:'failed-job'};
function fixture({ready=true,state='failed',jobId=input.jobId,concurrent=false}={}) {
  const calls:Array<{sql:string;values:unknown[]}> = [];
  const prior={id:jobId,state,input_json:{ingestionRunId:'old-cycle',sourceDocumentId:'old-document',includeImage:true,
    automaticTimeoutRetry:2,automaticRunFailureRetry:1}};
  const client={query:async(sql:string,values:unknown[]=[])=>{
    calls.push({sql,values});
    if(sql.includes('FROM source_pages'))return {rows:ready?[{id:input.pageId}]:[],rowCount:ready?1:0};
    if(sql.includes('SELECT id,state,input_json'))return {rows:[prior],rowCount:1};
    if(sql.includes('INSERT INTO codex_jobs'))return {rows:concurrent?[]:[{id:'new-job'}],rowCount:concurrent?0:1};
    throw new Error('Unexpected query');
  }} as EvidenceClient;
  return {client,calls,prior};
}
test('retry preserves its failed attempt and enqueues only the native page workload',async()=>{
  const {client,calls,prior}=fixture();const before=structuredClone(prior);
  assert.deepEqual(await enqueueSourceRuntimeRetry(client,input),
    {jobId:'new-job',previousJobId:'failed-job',pageId:'page',state:'queued'});
  assert.deepEqual(prior,before);
  const insert=calls.find(call=>call.sql.includes('INSERT INTO'))!;
  assert.match(insert.sql,/VALUES\('runtime_review','source_page'/u);
  assert.deepEqual(JSON.parse(String(insert.values[1])),
    {includeImage:true,ingestionRunId:input.cycleId,sourceDocumentId:input.documentId,retryOfJobId:'failed-job'});
  assert.ok(!calls.some(call=>/UPDATE|DELETE/u.test(call.sql.replace('FOR UPDATE',''))));
  assert.deepEqual(calls[0]?.values,[input.pageId,input.documentId,input.cycleId]);
});
test('a page rejected by the native checkpoint and automation authority creates no job',async()=>{
  const {client,calls}=fixture({ready:false});
  await assert.rejects(enqueueSourceRuntimeRetry(client,input),{code:'runtime_retry_unavailable'});
  assert.equal(calls.length,1);
});
for(const state of ['queued','running','rate_limited','succeeded'])test(`a ${state} current review cannot be retried`,async()=>{
  const {client,calls}=fixture({state});
  await assert.rejects(enqueueSourceRuntimeRetry(client,input),{code:'stale_runtime_review'});
  assert.equal(calls.length,2);
});
test('a newer attempt makes the old failed identifier stale',async()=>{
  const {client,calls}=fixture({jobId:'newer-failed-job'});
  await assert.rejects(enqueueSourceRuntimeRetry(client,input),{code:'stale_runtime_review'});
  assert.equal(calls.length,2);
});
test('a competing live review returns a stale conflict without changing its attempt',async()=>{
  const {client,prior}=fixture({concurrent:true});const before=structuredClone(prior);
  await assert.rejects(enqueueSourceRuntimeRetry(client,input),{code:'stale_runtime_review'});
  assert.deepEqual(prior,before);
});
test('runtime projection never queries without an actual source page',async()=>{
  const client={query:async()=>{throw new Error('Unexpected query');}} as EvidenceClient;
  assert.deepEqual(await sourceRuntimeJobs(client,[]),[]);
});
test('an automatic timeout retry is visible as queued',async()=>{
  const client={query:async()=>({rows:[{jobId:'retry-job',pageId:'page',state:'queued',
    errorCode:'codex_timeout',checkpointReady:true,automaticRetry:true,automaticRetryPending:false}],rowCount:1})} as EvidenceClient;
  assert.deepEqual(await sourceRuntimeJobs(client,['page']),[{jobId:'retry-job',pageId:'page',
    state:'queued',errorCode:'codex_timeout',checkpointReady:true,automaticRetry:true,automaticRetryPending:false}]);
});
test('a failed timeout awaiting the worker is projected as automatic recovery',async()=>{
  const client={query:async()=>({rows:[{jobId:'failed-job',pageId:'page',state:'failed',
    errorCode:'codex_timeout',checkpointReady:true,automaticRetry:false,automaticRetryPending:true}],rowCount:1})} as EvidenceClient;
  assert.deepEqual(await sourceRuntimeJobs(client,['page']),[{jobId:'failed-job',pageId:'page',
    state:'failed',errorCode:'codex_timeout',checkpointReady:true,automaticRetry:false,automaticRetryPending:true}]);
});
test('a generic page failure awaiting one worker retry is projected as automatic recovery',async()=>{
  const client={query:async()=>({rows:[{jobId:'failed-job',pageId:'page',state:'failed',
    errorCode:'codex_run_failed',checkpointReady:true,automaticRetry:false,automaticRetryPending:true}],rowCount:1})} as EvidenceClient;
  assert.deepEqual(await sourceRuntimeJobs(client,['page']),[{jobId:'failed-job',pageId:'page',
    state:'failed',errorCode:'codex_run_failed',checkpointReady:true,automaticRetry:false,automaticRetryPending:true}]);
});
test('review failure wording distinguishes pending recovery from terminal failures',()=>{
  assert.equal(reviewFailureMessage(0,0),null);
  assert.match(reviewFailureMessage(1,1)!,/recovering automatically/u);
  assert.match(reviewFailureMessage(2,1)!,/await a maintainer fix/u);
  assert.match(reviewFailureMessage(1,0)!,/maintainer fix is required/u);
});
