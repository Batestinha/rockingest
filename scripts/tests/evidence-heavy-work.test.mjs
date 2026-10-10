import assert from 'node:assert/strict';
import test from 'node:test';
import {pendingHeavyWork} from '../../ops/production/pending-heavy-work.mjs';

function database(executor,serviceClass='background',seen=[]){return {query:async(sql)=>{
  seen.push(sql);assert.doesNotMatch(sql,/\b(INSERT|UPDATE|DELETE)\b/u);
  if(sql==='SELECT * FROM workflow_pending')return {rows:executor?[{executor,service_class:serviceClass,
    queued:1,active:0,blocked:0,oldest_queued_at:null,blocked_reason:null,retry_at:null}]:[]};
  return {rows:[sql.includes('AS readiness')?{readiness:{ready:true}}:
    {queued:0,active:0,blocked:0,oldest:null,retry_at:null}]};
}};}

test('linked capture work wakes its executor without monitored sources',async()=>{
  const result=await pendingHeavyWork(database('rockingest-capture'));
  assert.equal(result['rockingest-capture'].background.queued,1);
  assert.equal(result['rockingest-ingestion'].background.queued,0);
});
test('evidence work uses its native executor and explicit service class',async()=>{
  const result=await pendingHeavyWork(database('rockingest-evidence'));
  assert.equal(result['rockingest-evidence'].background.queued,1);
  assert.equal(result['rockingest-ingestion'].foreground.queued,0);
  assert.equal(result['rockingest-preparation'].foreground.queued,0);
});
test('absence of unfinished workflow tasks does not create domain-derived hints',async()=>{
  const seen=[];const result=await pendingHeavyWork(database(null,'background',seen));
  assert.equal(result['rockingest-evidence'].foreground.queued,0);
  assert.equal(result['rockingest-evidence'].background.queued,0);
  assert.ok(seen.includes('SELECT * FROM workflow_pending'));
  for(const table of ['ocr_retry_jobs','evidence_computation_jobs','capture_preparation_jobs','qr_capture_requests'])
    assert.ok(!seen.some(sql=>sql.includes(table)),`${table} must use the shared authority`);
});
test('file preparation cannot masquerade as extraction',async()=>{
  const result=await pendingHeavyWork(database('rockingest-preparation','foreground'));
  assert.equal(result['rockingest-preparation'].foreground.queued,1);
  assert.equal(result['rockingest-web-extraction'].foreground.queued,0);
  assert.equal(result['rockingest-ingestion'].foreground.queued,0);
});
