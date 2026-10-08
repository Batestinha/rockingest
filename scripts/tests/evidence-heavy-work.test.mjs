import assert from 'node:assert/strict';
import test from 'node:test';
import {pendingHeavyWork} from '../../ops/production/pending-heavy-work.mjs';

function database(select, seen=[]){return {query:async(sql)=>{
  seen.push(sql);assert.doesNotMatch(sql,/\b(INSERT|UPDATE|DELETE)\b/u);
  return {rows:[sql.includes('AS readiness')?{readiness:{ready:true}}:
    {queued:select(sql)?1:0,active:0,blocked:0,oldest:null,retry_at:null}]};
}};}

test('decoded QR jobs wake capture without monitored sources',async()=>{
  const result=await pendingHeavyWork(database(sql=>sql.includes('FROM qr_capture_requests')));
  assert.equal(result['rockingest-capture'].background.queued,1);
  assert.equal(result['rockingest-ingestion'].background.queued,0);
});

for(const table of ['ocr_retry_jobs','evidence_computation_jobs'])test(`${table} wakes its evidence stage`,async()=>{
  const result=await pendingHeavyWork(database(sql=>sql.includes(`FROM ${table} WHERE`)));
  assert.equal(result['rockingest-evidence'][table==='ocr_retry_jobs'?'foreground':'background'].queued,1);
  assert.equal(result['rockingest-ingestion'].foreground.queued,0);
  assert.equal(result['rockingest-preparation'].foreground.queued,0);
});

test('terminal evidence work does not create a runnable hint',async()=>{
  const seen=[];const result=await pendingHeavyWork(database(()=>false,seen));
  assert.equal(result['rockingest-evidence'].foreground.queued,0);
  assert.equal(result['rockingest-evidence'].background.queued,0);
  for(const table of ['ocr_retry_jobs','evidence_computation_jobs']){
    const query=seen.find(sql=>sql.includes(`FROM ${table} WHERE`));
    assert.match(query,/state IN\('queued','running'\)/u);
  }
});

test('pending file preparation cannot masquerade as web extraction',async()=>{
  const result=await pendingHeavyWork(database(sql=>sql.includes('FROM capture_preparation_jobs')));
  assert.equal(result['rockingest-preparation'].foreground.queued,1);
  assert.equal(result['rockingest-web-extraction'].foreground.queued,0);
  assert.equal(result['rockingest-ingestion'].foreground.queued,0);
});
