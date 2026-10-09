import assert from 'node:assert/strict';
import test from 'node:test';
import {stalledStages} from './sourceProgress.js';

test('Cabo regression: review activity cannot hide extraction stalled at 27 of 121 pages',()=>{
  const now=Date.parse('2026-10-07T22:35:11Z');
  const rows={expected_pages:121,extracted_pages:27,verified_pages:6,presented_pages:27,
    extraction_progress_at:'2026-10-07T18:40:08Z',verification_progress_at:'2026-10-07T22:34:00Z',
    last_progress_at:'2026-10-07T22:34:00Z'};
  const defects=stalledStages(rows,false,[],now);
  assert.deepEqual(defects.map(row=>row.stage),['Extraction']);
  assert.equal(defects[0]!.code,'durable_progress_stalled');
});
test('completion and explicit pause clear a stall, provider waits only exempt their own stage',()=>{
  const row={expected_pages:2,extracted_pages:1,verified_pages:0,presented_pages:1,
    extraction_progress_at:'2026-01-01T00:00:00Z',verification_eligible_at:'2026-01-01T00:00:00Z'};
  const issue={kind:'external' as const,stage:'Fact checks',code:'agent_assignment_unavailable',message:'No account',count:1,retryAt:null};
  assert.deepEqual(stalledStages(row,false,[issue]).map(row=>row.stage),['Extraction']);
  assert.deepEqual(stalledStages(row,true,[]),[]);
  assert.deepEqual(stalledStages({...row,resumed_at:new Date().toISOString()},false,[]),[]);
  const cooldown={...issue,kind:'wait' as const,retryAt:new Date(Date.now()+3600000).toISOString()};
  assert.deepEqual(stalledStages(row,false,[cooldown]).map(row=>row.stage),['Extraction']);
  assert.deepEqual(stalledStages({...row,extracted_pages:2,verified_pages:2,presented_pages:2},false,[]),[]);
});
test('capture, preparation, source verification, transfer and dependent jobs expose stalls',()=>{
  const at='2026-01-01T00:00:00Z',now=Date.parse(at)+3600000;
  assert.deepEqual(stalledStages({preparation_eligible_at:at,capture_eligible_at:at,
    topo_eligible_at:at,topo_state:'finalizing'},false,[],now).map(row=>row.stage),
    ['Preparation','Capture','Source verification','Finalization']);
  assert.deepEqual(stalledStages({copy_required:true,copy_eligible_at:at},false,[],now,
    [{stage:'Linked evidence',created_at:at}]).map(row=>row.stage),['Prepared source transfer','Linked evidence']);
});
test('source transfer waiting for extraction is not an eligible stalled stage',()=>{
  const at='2026-01-01T00:00:00Z',now=Date.parse(at)+3600000;
  assert.deepEqual(stalledStages({copy_required:true,extraction_eligible_at:at,copy_eligible_at:null},false,[],now),[]);
});
