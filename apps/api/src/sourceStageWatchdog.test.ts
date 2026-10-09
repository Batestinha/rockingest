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

test('native evidence regression: measured CPU and IO waits do not become a wall-clock stall',()=>{
  const start=Date.parse('2026-10-09T18:43:52Z');
  const row={extracted_pages:5,presented_pages:3,verified_pages:5,
    presentation_progress_at:new Date(start).toISOString(),
    capacity_windows:{'Evidence presentation':[[start+300_000,start+362_189],
      [start+650_000,start+796_700]]}};
  assert.deepEqual(stalledStages(row,false,[],start+902_181),[],
    '902 wall seconds contain only 693 eligible seconds');
  assert.equal(stalledStages(row,false,[],start+1_200_000)[0]?.code,'durable_progress_stalled',
    'Finite capacity waits do not reset the clock or excuse later starvation');
  assert.equal(stalledStages({...row,capacity_windows:{}},false,[],start+902_181)[0]?.code,'durable_progress_stalled');
  const otherStage={...row,expected_pages:6,extraction_progress_at:new Date(start).toISOString()};
  assert.deepEqual(stalledStages(otherStage,false,[],start+902_181).map(issue=>issue.stage),['Extraction']);
});

test('overlapping capacity intervals are clipped to this stage and counted once',()=>{
  const start=Date.parse('2026-10-09T18:43:52Z');
  const row={extracted_pages:5,presented_pages:3,verified_pages:5,presentation_progress_at:new Date(start).toISOString(),
    capacity_windows:{'Evidence presentation':[[start-120_000,start+60_000],[start,start+120_000]]}};
  assert.equal(stalledStages(row,false,[],start+1_030_000)[0]?.code,'durable_progress_stalled',
    'Only 120 seconds, not 240, can be excluded');
});

test('newly available work does not inherit a stall from a previously drained stage',()=>{
  const now=Date.parse('2026-10-09T19:00:00Z'),old=new Date(now-3_600_000).toISOString(),
    recent=new Date(now-10_000).toISOString();
  const row={extracted_pages:5,verified_pages:3,presented_pages:3,
    verification_progress_at:old,presentation_progress_at:old,
    verification_eligible_at:recent,presentation_eligible_at:recent};
  assert.deepEqual(stalledStages(row,false,[],now),[]);
  assert.deepEqual(stalledStages({...row,verification_eligible_at:old,presentation_eligible_at:old},false,[],now)
    .map(issue=>issue.stage),['Fact checks','Evidence presentation']);
});
