import assert from 'node:assert/strict';
import test from 'node:test';
import {randomUUID} from 'node:crypto';
import {pendingHeavyWork} from '../../ops/production/pending-heavy-work.mjs';

const empty=()=>({queued:0,active:0,blocked:0,oldest:null,retry_at:null});
function projectedDatabase(rows,select=()=>({}),gates={}){
  return {query:async(sql,values)=>({rows:sql==='SELECT * FROM workflow_pending'?rows:
    [sql.includes('AS readiness')?{readiness:gates[values[0]]??{ready:true}}:{...empty(),...select(sql)}]})};
}
test('native admission preserves shared queue counts, classes and blocker details',async()=>{
  const oldest='2026-10-02T00:00:00.000Z',retry='2026-10-08T00:00:00Z';
  const jobs=await pendingHeavyWork(projectedDatabase([{executor:'rockingest-topo-records',service_class:'background',
    queued:22,active:1,blocked:3,oldest_queued_at:oldest,blocked_reason:'retry_backoff',retry_at:retry}]));
  assert.deepEqual(jobs['rockingest-topo-records'].background,{queued:22,active:1,blocked:3,
    oldestQueuedAt:oldest,blockedReason:'retry_backoff',retryAt:retry});
  assert.equal(jobs['rockingest-topo-records'].foreground.queued,0);
});
test('provider blockers remain visible without a runnable native hint',async()=>{
  const jobs=await pendingHeavyWork(projectedDatabase([{executor:'rockingest-runtime-review',service_class:'background',
    queued:0,active:0,blocked:22,oldest_queued_at:'2026-10-02T00:00:00Z',
    blocked_reason:'agent_auth_unavailable',retry_at:null}]));
  assert.equal(jobs['rockingest-runtime-review'].background.queued,0);
  assert.equal(jobs['rockingest-runtime-review'].background.blocked,22);
  assert.equal(jobs['rockingest-runtime-review'].background.blockedReason,'agent_auth_unavailable');
});
test('unsupported executors fail the probe rather than disappearing',async()=>{
  await assert.rejects(pendingHeavyWork(projectedDatabase([{executor:'unshipped-worker',service_class:'background'}])),/unsupported native executor/);
});
test('deterministic fixture preflight remains runnable while its provider is blocked',async()=>{
  const jobs=await pendingHeavyWork(projectedDatabase([],sql=>sql.includes("fixture_readiness='pending'")?
    {queued:1}:sql.includes("fixture_readiness='blocked'")?{queued:2}:{},
    {parser_repair:{ready:false,reason:'agent_auth_unavailable',retryAt:null}}));
  assert.equal(jobs['rockingest-automation'].background.queued,1);
  assert.equal(jobs['rockingest-automation'].background.blocked,2);
  assert.equal(jobs['rockingest-automation'].background.blockedReason,'fixture_evidence_missing');
});

test('migrated probe follows provider availability, retry deadlines and page prerequisites',{
  skip:!process.env.PENDING_WORK_TEST_DATABASE_URL,
},async()=>{
  const url=process.env.PENDING_WORK_TEST_DATABASE_URL;
  assert.ok(new URL(url).hostname==='rockingest-heavy-lane-role-db'||url==='postgresql://climbing@127.0.0.1/rockingest_pending_test');
  const {default:pg}=await import('pg');const db=new pg.Client({connectionString:url});await db.connect();
  const call=async(action,args)=>(await db.query('SELECT rockingest_workflow($1,$2) AS result',[action,args])).rows[0].result;
  try{
    await db.query('BEGIN');
    const connection=randomUUID();
    await db.query(`INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
      VALUES($1,'Isolated native probe provider','compatible','api','http://rockingest-local-model:8000/v1',$2)`,
      [connection,{verifiedConfigurations:[{model:'fixture-topo',reasoningSettings:{},vision:true,nativeContract:'2026-10-06.1'}]}]);
    const selection={provider:'compatible',accessType:'api',endpoint:'http://rockingest-local-model:8000/v1',
      model:'fixture-topo',reasoningSettings:{},accountPreferences:[connection]};
    await db.query('UPDATE processing_settings SET routing=$1 WHERE singleton',[
      {version:3,preferredAccountId:null,tasks:Object.fromEntries(['runtime_review','candidate_review','topo_extraction',
        'topo_verification','fact_correction','targeted_repair','parser_repair'].map(task=>[task,{primary:selection,fallbacks:[]}]))}]);
    const run=randomUUID();await call('start',{id:run,subjectKind:'repair',subjectId:randomUUID(),inputKey:'probe-fixture',acceptedAt:'2026-10-02T00:00:00Z'});
    for(let index=0;index<25;index++)await call('enqueue',{runId:run,key:'review:'+index,kind:'codex.runtime_review',
      executor:'rockingest-runtime-review',serviceClass:'background',input:{jobId:randomUUID(),resourceId:randomUUID()},
      ...(index>=22?{retryAt:new Date(Date.now()+86400000).toISOString(),reason:'provider_backoff',interruptionClass:'working'}:{})});
    let jobs=await pendingHeavyWork(db);
    assert.equal(jobs['rockingest-runtime-review'].background.queued,22);
    assert.equal(jobs['rockingest-runtime-review'].background.blocked,3);
    await db.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[connection]);
    jobs=await pendingHeavyWork(db);
    assert.equal(jobs['rockingest-runtime-review'].background.queued,0);
    assert.equal(jobs['rockingest-runtime-review'].background.blocked,25);
    assert.ok(jobs['rockingest-runtime-review'].background.blockedReason);
    const extraction=await call('enqueue',{runId:run,key:'extract',kind:'source.extract',executor:'rockingest-ingestion',
      serviceClass:'foreground',input:{sourceDocumentId:randomUUID(),ingestionRunId:randomUUID()}});
    await call('enqueue',{runId:run,key:'present',kind:'page.present',executor:'rockingest-evidence',serviceClass:'background',
      input:{jobId:randomUUID(),sourcePageId:randomUUID()},dependencies:[{taskId:extraction.id,resultKey:'page:1'}]});
    assert.equal((await pendingHeavyWork(db))['rockingest-evidence'].background.queued,0);
    const token=randomUUID();await db.query("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
    const claim=await call('claim',{executor:'rockingest-ingestion',serviceClass:'foreground',taskId:extraction.id,token,leaseSeconds:300});
    assert.ok(claim);
    await call('checkpoint',{taskId:claim.id,token,key:'page:1',sha256:'a'.repeat(64),evidence:{page:1}});
    jobs=await pendingHeavyWork(db);
    assert.equal(jobs['rockingest-evidence'].background.queued,1,'a committed page can be presented before source extraction completes');
    assert.equal(jobs['rockingest-ingestion'].foreground.active,1);
  }finally{await db.query('ROLLBACK');await db.end();}
});
