import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import {pendingHeavyWork} from '../../ops/production/pending-heavy-work.mjs';

test('obsolete runs retain history and dead owners recover without hiding a live claim',{
  skip:!process.env.STALE_QUEUE_TEST_DATABASE_URL,
},async()=>{
  assert.equal(process.env.STALE_QUEUE_TEST_DATABASE_URL,'postgresql://postgres@127.0.0.1/stale_queue_test');
  const {default:pg}=await import('pg');
  const url=process.env.STALE_QUEUE_TEST_DATABASE_URL;
  const db=new pg.Client({connectionString:url});await db.connect();
  const runs=[];
  const call=async(action,args,connection=db)=>(await connection.query('SELECT rockingest_workflow($1,$2) AS result',[action,args])).rows[0].result;
  const create=async()=>{
    const id=randomUUID();runs.push(id);
    await call('start',{id,subjectKind:'capture',subjectId:randomUUID(),inputKey:'retained-capture',acceptedAt:new Date().toISOString()});
    return call('enqueue',{runId:id,key:'prepare',kind:'capture.prepare',executor:'rockingest-preparation',serviceClass:'foreground',
      input:{jobId:randomUUID(),captureId:randomUUID()}});
  };
  let owner;
  try{
    const old=await create(),current=await create();
    await call('supersede',{runId:old.run_id,reason:'replacement_processing_run'});
    assert.equal((await pendingHeavyWork(db))['rockingest-preparation'].foreground.queued,1);
    owner=new pg.Client({connectionString:url});await owner.connect();const token=randomUUID();
    await owner.query("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
    await call('claim',{executor:'rockingest-preparation',serviceClass:'foreground',taskId:current.id,token,leaseSeconds:300},owner);
    let jobs=await pendingHeavyWork(db);
    assert.equal(jobs['rockingest-preparation'].foreground.active,1);
    assert.equal(jobs['rockingest-preparation'].foreground.queued,0);
    await owner.end();owner=null;
    await call('reconcile',{});
    jobs=await pendingHeavyWork(db);
    assert.equal(jobs['rockingest-preparation'].foreground.queued,1);
    assert.equal(jobs['rockingest-preparation'].foreground.active,0);
    assert.equal((await db.query('SELECT state FROM workflow_runs WHERE id=$1',[old.run_id])).rows[0].state,'superseded');
    assert.equal((await db.query('SELECT count(*)::int AS n FROM workflow_attempts WHERE task_id=$1',[current.id])).rows[0].n,1);
    assert.equal((await db.query("SELECT interruption_class FROM workflow_events WHERE task_id=$1 AND reason='executor_lost'",[current.id])).rows[0].interruption_class,'defective');
  }finally{
    await owner?.end();
    for(const id of runs){
      if((await db.query('SELECT state FROM workflow_runs WHERE id=$1',[id])).rows[0]?.state==='active')
        await call('supersede',{runId:id,reason:'isolated_probe_fixture_finished'});
    }
    await db.end();
  }
});
