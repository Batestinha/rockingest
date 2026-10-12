import assert from 'node:assert/strict';
import test from 'node:test';
import {candidateCallBudget,candidateFailureAction,candidateWorkerOutcome,remainingCandidateBudget,runCandidateQuantum} from './candidateReviewQuantum.js';

test('fast candidate reviews and repairs share the original allocation deadline',async()=>{
  const deadlines:number[]=[],pending=['reviewed_candidates','matched_topo_labels','reviewed_candidates','matched_topo_labels'];
  let now=1000;
  const result=await runCandidateQuantum(async deadline=>{
    deadlines.push(deadline);now+=2000;return {action:pending.shift()??'idle'};
  },690,()=>now);
  assert.deepEqual(result,{action:'review_jobs_completed',completedJobs:4});
  assert.equal(candidateWorkerOutcome(result),'completed');
  assert.equal(new Set(deadlines).size,1);assert.equal(deadlines[0],691000);
});

test('a continuing review backlog yields after 32 jobs',async()=>{
  let calls=0;
  const result=await runCandidateQuantum(async()=>{calls++;return {action:'reviewed_candidates'};},690,()=>0);
  assert.equal(calls,32);assert.deepEqual(result,{action:'review_quantum_checkpoint',completedJobs:32,more:true});
});

test('a slow provider call keeps its original budget then yields',async()=>{
  let now=0,calls=0;
  const result=await runCandidateQuantum(async deadline=>{
    calls++;assert.equal(deadline,690000);now=180000;return {action:'reviewed_candidates'};
  },690,()=>now);
  assert.equal(calls,1);assert.equal(result.more,true);
});

test('no fresh job is claimed without enough of the original budget',async()=>{
  let now=0,calls=0;
  await runCandidateQuantum(async()=>{calls++;now+=16000;return {action:'matched_topo_labels'};},30,()=>now);
  assert.equal(calls,1);
  assert.equal(candidateCallBudget(900,780),690);
  assert.equal(candidateCallBudget(900,120),30);
  assert.equal(candidateCallBudget(120,780),120);
  assert.equal(remainingCandidateBudget(690000,200000),490,'Evidence staging consumes the same deadline');
  assert.throws(()=>remainingCandidateBudget(690000,690000),/candidate_quantum_exhausted/);
});

test('successful jobs cannot hide a later provider deferral or worker failure',async()=>{
  for(const last of [{action:'failed',errorCode:'codex_run_failed'},
    {action:'rate_limited',nextRetryAt:'2026-10-10T04:00:00Z'},
    {action:'review_quantum_checkpoint',more:true}]){
    let calls=0;
    const result=await runCandidateQuantum(async()=>++calls===1?{action:'reviewed_candidates'}:last,690,()=>0);
    assert.deepEqual(result,{...last,completedJobs:1});assert.equal(calls,2);
    assert.equal(candidateWorkerOutcome(result),last.action==='failed'?'failed':'progressed');
  }
});

test('staging that exhausts the first call budget is a deferral, not durable progress',async()=>{
  const result=await runCandidateQuantum(async()=>({action:'review_quantum_checkpoint',more:true}),690,()=>0);
  assert.equal(candidateWorkerOutcome(result),'deferred');assert.equal(result.completedJobs,0);
});

test('pressure, lease and authentication waits preserve both prior progress and the wait details',async()=>{
  for(const action of ['paused','lease_busy','auth_degraded']){
    const wait={action,errorCode:'host_or_provider_wait',nextRetryAt:'2026-10-12T04:00:00Z'};
    let calls=0;
    const result=await runCandidateQuantum(async()=>++calls===1?{action:'reviewed_candidates'}:wait,690,()=>0);
    assert.deepEqual(result,{...wait,completedJobs:1});assert.equal(calls,2);
    assert.equal(candidateWorkerOutcome(result),'progressed');
    assert.equal(candidateWorkerOutcome({...wait,completedJobs:0}),'deferred');
  }
});

test('a failed job remains failed even with a retry date and prior successful reviews',()=>{
  assert.equal(candidateWorkerOutcome({action:'failed',completedJobs:3,nextRetryAt:'2026-10-12T04:00:00Z'}),'failed');
});

test('native provider deferrals remain waits across the candidate batch and host receipt',async()=>{
  const retry='2026-10-12T04:00:00Z';
  for(const code of ['agent_auth_invalid','agent_provider_unavailable','agent_account_cooldown','subscription_rate_limited']){
    const deferred={action:candidateFailureAction(code,retry),errorCode:code,nextRetryAt:retry};
    assert.equal(candidateWorkerOutcome({...deferred,completedJobs:0}),'deferred');
    let calls=0;
    const result=await runCandidateQuantum(async()=>++calls===1?{action:'reviewed_candidates'}:deferred,690,()=>0);
    assert.equal(calls,2);assert.deepEqual(result,{...deferred,completedJobs:1});
    assert.equal(candidateWorkerOutcome(result),'progressed');
  }
  assert.equal(candidateWorkerOutcome({action:candidateFailureAction('codex_run_failed',null),completedJobs:1}),'failed');
});
