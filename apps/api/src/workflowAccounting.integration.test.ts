import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {sourceAdmission} from './sourceAdmission.js';
import {workflowStageIssues} from './workflowStageHealth.js';

const url=process.env.WORKFLOW_CAPTURE_TEST_DATABASE_URL;
test('measured resource waits survive rolling snapshots and reconnects without inventing gaps',{skip:!url},async()=>{
  assert.equal(url,'postgresql://climbing@127.0.0.1/rockingest_workflow_test');
  const apiUrl=url!.replace('climbing@','climbing_api@');
  const api=new pg.Pool({connectionString:apiUrl});
  const runtime=new pg.Pool({connectionString:url!.replace('climbing@','climbing_runtime@')});
  const job='rockingest-test-'+randomUUID(),now=Date.now(),start=now-100*60_000;
  try{
    // The first interval has already fallen outside the host's 30-minute view.
    const record=(windows:number[][])=>api.query('SELECT rockingest_record_capacity_waits($1)',[{[job]:windows}]);
    await record([[start,start+50*60_000]]);
    await record([[start+30*60_000,start+50*60_000],[start+55*60_000,now-5*60_000]]);
    await record([[start+55*60_000,now-5*60_000]]);
    for(const bad of [[[now,now+60_000]],[[start,start]],[[start,-1]],[[start+0.5,start+1]]])
      await assert.rejects(record(bad),/invalid measured/u);
    await assert.rejects(runtime.query('SELECT rockingest_record_capacity_waits($1)',[{[job]:[[start,now]]}]),/permission denied/u);
    await assert.rejects(api.query('DELETE FROM workflow_capacity_accounting WHERE job=$1',[job]),/permission denied/u);
  }finally{await api.end();await runtime.end();}
  const restarted=new pg.Pool({connectionString:apiUrl});
  try{
    const result=await sourceAdmission({[job]:'Page checks'},undefined,{client:restarted,since:start});
    assert.deepEqual(result.capacityWindows['Page checks'],[[start,start+50*60_000],[start+55*60_000,now-5*60_000]],
      'overlap counts once and the five-minute unobserved gap remains uncredited');
    const task={run_id:randomUUID(),stage:'Page checks',state:'ready',runnable:true,blocked_reason:null,
      eligible_at:new Date(start),last_progress_at:null,available_at:new Date(start)};
    assert.deepEqual(workflowStageIssues([task],{now,capacityWindows:result.capacityWindows}),[]);
    assert.equal(workflowStageIssues([task],{now:now+6*60_000,capacityWindows:result.capacityWindows})[0]?.code,
      'durable_progress_stalled','stored waits cannot hide subsequent missing progress');
    const later=await sourceAdmission({[job]:'Page checks'},undefined,{client:restarted,since:now});
    assert.deepEqual(later.capacityWindows['Page checks'],[],'new work cannot inherit a past capacity allowance');
  }finally{await restarted.end();}
});
