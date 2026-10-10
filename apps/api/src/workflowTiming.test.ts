import assert from 'node:assert/strict';
import test from 'node:test';
import {workflowTiming} from './workflowTiming.js';
const at=(seconds:number)=>new Date(Date.UTC(2026,9,10,0,0,seconds));
test('active time excludes the union of actual outages and pauses, retaining provider/resource waits',()=>{
  const run={accepted_at:at(-100),started_at:at(0),completed_at:null};
  assert.deepEqual(workflowTiming(run,[
    {event:'automation_paused',created_at:at(10)},{event:'suspended',created_at:at(15)},
    {event:'automation_resumed',created_at:at(20)},{event:'resumed',created_at:at(25)},
    {event:'downtime_started',created_at:at(30),evidence:{outageId:'deployment'}},
    {event:'downtime_ended',created_at:at(35),evidence:{outageId:'deployment'}},
    {event:'retrying',created_at:at(40)},{event:'provider_wait',created_at:at(50)},
    {event:'memory_capacity',created_at:at(60)}],at(100)),
    {originalRealSeconds:200,runRealSeconds:100,runActiveSeconds:80,excludedSeconds:20});
});
test('open downtime ends at completion, and fresh-run timing never resets original acceptance',()=>{
  assert.deepEqual(workflowTiming({accepted_at:at(-100),started_at:at(0),completed_at:at(100)},[
    {event:'automation_paused',created_at:at(0)},{event:'automation_resumed',created_at:at(10)},
    {event:'downtime_started',created_at:at(90),evidence:{outageId:'outage'}}],at(200)),
    {originalRealSeconds:200,runRealSeconds:100,runActiveSeconds:80,excludedSeconds:20});
});
