import test from 'node:test';
import assert from 'node:assert/strict';
import {workflowStageIssues,type StageTask} from './workflowStageHealth.js';
const now=Date.parse('2026-10-11T12:00:00Z');
const at=(seconds:number)=>new Date(now-seconds*1000).toISOString();
const task=(overrides:Partial<StageTask>={}):StageTask=>({run_id:'source-a',stage:'Page checks',state:'ready',
  runnable:true,blocked_reason:null,eligible_at:at(1800),last_progress_at:null,available_at:at(1800),...overrides});
test('durable workflows expose a stage with runnable work but no output',()=>{
  assert.equal(workflowStageIssues([task()],{now})[0]?.code,'durable_progress_stalled');
  assert.equal(workflowStageIssues([task({state:'running',runnable:false})],{now}).length,1);
});
test('a real partial checkpoint advances its stage before a whole page completes',()=>{
  assert.deepEqual(workflowStageIssues([task({last_progress_at:at(120)})],{now}),[]);
  assert.deepEqual(workflowStageIssues([task(),task({state:'completed',runnable:false,last_progress_at:at(120)})],{now}),[]);
});
test('other sources and other stages cannot conceal an unfinished stage',()=>{
  const rows=[task(),task({run_id:'child',state:'completed',last_progress_at:at(1)}),
    task({stage:'Evidence presentation',state:'completed',last_progress_at:at(1)})];
  assert.equal(workflowStageIssues(rows,{now}).length,1);
});
test('prerequisites and external waits are not misreported as broken execution',()=>{
  for(const blocked_reason of ['prerequisites_pending','automation_paused','agent_auth_unavailable','agent_account_cooldown'])
    assert.deepEqual(workflowStageIssues([task({runnable:false,blocked_reason})],{now}),[]);
  assert.deepEqual(workflowStageIssues([task({state:'retrying',runnable:false,available_at:at(-60)})],{now}),[]);
  assert.equal(workflowStageIssues([task(),task({runnable:false,blocked_reason:'agent_auth_unavailable'})],{now}).length,1);
});
test('newly eligible work does not inherit the age of a previously drained stage',()=>{
  assert.deepEqual(workflowStageIssues([task({eligible_at:at(30)}),task({state:'completed',last_progress_at:at(7200)})],{now}),[]);
});
test('only measured capacity intervals are deducted and overlapping intervals count once',()=>{
  const rows=[task({eligible_at:at(1000)})];
  const window:[number,number]=[now-1000_000,now-800_000];
  assert.deepEqual(workflowStageIssues(rows,{now,capacityWindows:{'Page checks':[window,window]}}),[]);
  assert.equal(workflowStageIssues(rows,{now,capacityWindows:{'Other stage':[window]}}).length,1);
  assert.equal(workflowStageIssues([task({eligible_at:at(1200)})],{now,capacityWindows:{'Page checks':[window,window]}}).length,1);
});
test('resume deducts recorded pauses without resetting previously accumulated active time',()=>{
  assert.deepEqual(workflowStageIssues([task()],{now,paused:true}),[]);
  assert.deepEqual(workflowStageIssues([task()],{now,pauseWindows:[[now-1700_000,now-30_000]]}),[]);
  assert.equal(workflowStageIssues([task()],{now,pauseWindows:[[now-40_000,now-30_000]]}).length,1,
    'a ten-second pause cannot erase an existing half-hour stall');
});
