import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {factActivity,factActivityState,type FactActivityJob} from './factActivity.js';

const activity=(jobs:FactActivityJob[],processing=true)=>factActivity({paused:false,jobs},'completed',processing);
const queued:FactActivityJob={kind:'review',state:'queued',reason:null};
const blocked:FactActivityJob={kind:'review',state:'blocked',reason:'agent_auth_unavailable'};

test('source activity distinguishes executing, queued, deferred and blocked work',()=>{
  assert.equal(activity([queued]),'Queued for processing');
  assert.equal(activity([{...queued,state:'running'},blocked]),'Reviewing facts and source coverage');
  assert.equal(activity([queued,blocked]),'Queued for processing');
  assert.equal(activity([{...queued,state:'waiting',reason:'retry_backoff'}]),'Waiting for an automatic retry');
  assert.equal(activity([blocked]),'Waiting for a provider connection');
  assert.equal(activity([{...blocked,reason:'connection_check_required'}]),'Waiting for a provider connection check');
  assert.equal(activity([{...blocked,reason:'agent_account_cooldown'}]),'Waiting to retry the provider');
  assert.equal(activity([{...blocked,reason:'processing_failed'}]),'Processing is blocked');
});

test('incomplete verification never claims that a job is executing',()=>{
  assert.equal(activity([]),'Waiting for verification');
  assert.equal(activity([],false),'No new facts await review');
  assert.equal(factActivity({paused:true,jobs:[queued]},'completed',true),'Background processing is paused');
  assert.equal(factActivity({paused:false,jobs:[]},'failed',true),'Processing is blocked');
});

const url=process.env.FACT_ACTIVITY_TEST_DATABASE_URL;
test('source activity uses current attempts and live provider readiness in isolated PostgreSQL',{skip:!url},async t=>{
  assert.equal(new URL(url!).pathname,'/rockingest_activity_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const client=new pg.Client({connectionString:url});await client.connect();
  await client.query('BEGIN');
  try {
    await client.query(`CREATE SCHEMA activity_test;
      SET LOCAL search_path=activity_test;
      CREATE TABLE source_pages(id uuid PRIMARY KEY,ingestion_run_id uuid);
      CREATE TABLE codex_jobs(id uuid PRIMARY KEY,workload text,resource_type text,resource_id uuid,
        state text,input_json jsonb,created_at timestamptz,updated_at timestamptz,finished_at timestamptz,
        available_at timestamptz,next_retry_at timestamptz,last_error_code text,started_at timestamptz DEFAULT now());
      CREATE TABLE agent_calls(id uuid PRIMARY KEY,job_id uuid,state text,created_at timestamptz,lease_expires_at timestamptz);
      CREATE TABLE topo_record_jobs(id uuid PRIMARY KEY,ingestion_run_id uuid,state text,created_at timestamptz,
        lease_expires_at timestamptz,next_retry_at timestamptz,error_code text);
      CREATE TABLE source_automation_controls(singleton boolean,state text);
      INSERT INTO source_automation_controls VALUES(true,'active');
      CREATE TABLE test_readiness(task text PRIMARY KEY,gate jsonb);
      CREATE TABLE test_recovery(previous_job_id uuid,available_at timestamptz);
      CREATE FUNCTION rockingest_task_readiness(task_name text) RETURNS jsonb LANGUAGE sql STABLE AS $$
        SELECT COALESCE((SELECT gate FROM test_readiness WHERE task=task_name),'{}'::jsonb) $$;
      CREATE FUNCTION rockingest_review_recovery_candidates() RETURNS TABLE(previous_job_id uuid,available_at timestamptz)
        LANGUAGE sql STABLE AS $$ SELECT * FROM test_recovery $$;
      INSERT INTO test_readiness VALUES('runtime_review','{"ready":true}'),('candidate_review','{"ready":true}'),
        ('targeted_repair','{"ready":true}'),('parser_repair','{"ready":true}'),
        ('topo_extraction','{"ready":true}'),('topo_verification','{"ready":true}');`);
    const run=randomUUID(),page=randomUUID();
    await client.query('INSERT INTO source_pages VALUES($1,$2)',[page,run]);
    const job=async(state:string,ageDays:number,error:string|null=null,workload='runtime_review')=>{
      const id=randomUUID();
      await client.query(`INSERT INTO codex_jobs VALUES($1,$2,'source_page',$3,$4,'{}',
        now()-($5*interval '1 day'),now(),now(),now(),NULL,$6)`,[id,workload,page,state,ageDays,error]);
      return id;
    };
    const check=async()=>factActivityState(client,run);
    const scenario=async(name:string,callback:()=>Promise<void>)=>t.test(name,async()=>{
      await client.query('SAVEPOINT scenario');
      try {await callback();} finally {await client.query('ROLLBACK TO SAVEPOINT scenario');}
    });
    await scenario('Baía: a September failure cannot override a newer successful review',async()=>{
      await job('failed',9,'codex_run_failed');await job('succeeded',4);
      const state=await check();assert.deepEqual(state.jobs,[]);
      assert.equal(factActivity(state,'completed',false),'No new facts await review');
    });
    await scenario('a cancelled replacement also suppresses its historical failure',async()=>{
      await job('failed',9,'codex_run_failed');await job('cancelled',4);
      assert.deepEqual((await check()).jobs,[]);
    });
    await scenario('historical failures do not trigger an expensive global recovery scan',async()=>{
      await job('failed',9,'codex_run_failed');await job('succeeded',4);
      await client.query(`CREATE OR REPLACE FUNCTION rockingest_review_recovery_candidates()
        RETURNS TABLE(previous_job_id uuid,available_at timestamptz) LANGUAGE plpgsql STABLE AS $$
        BEGIN RAISE EXCEPTION 'Unexpected recovery scan'; END $$`);
      assert.deepEqual((await check()).jobs,[]);
    });
    await scenario('Baía: fresh reviews after OCR are queued even with older errors',async()=>{
      await job('failed',9,'codex_run_failed');await job('succeeded',4);await job('queued',0);
      assert.deepEqual((await check()).jobs,[queued]);
    });
    await scenario('Cabo: a healthy fallback clears historical subscription errors from the activity',async()=>{
      await job('queued',4,'agent_subscription_unavailable');
      assert.deepEqual((await check()).jobs,[queued]);
      await job('running',0,null,'candidate_review');
      assert.equal(factActivity(await check(),'completed',true),'Reviewing facts and source coverage');
    });
    await scenario('current account blocks affect queued jobs but cannot override a running review',async()=>{
      const id=await job('queued',0);
      await client.query(`UPDATE test_readiness SET gate='{"ready":false,"reason":"agent_auth_unavailable"}' WHERE task='runtime_review'`);
      assert.deepEqual((await check()).jobs,[blocked]);
      await client.query(`UPDATE codex_jobs SET state='running' WHERE id=$1`,[id]);
      assert.equal(activity((await check()).jobs),'Reviewing facts and source coverage');
    });
    await scenario('current cooldown and connection checks are reported without reading old error strings',async()=>{
      await job('queued',0,'codex_run_failed');
      for(const [reason,message] of [['agent_account_cooldown','Waiting to retry the provider'],
        ['connection_check_required','Waiting for a provider connection check']]) {
        await client.query('UPDATE test_readiness SET gate=$1 WHERE task=$2',[{ready:false,reason},'runtime_review']);
        assert.equal(activity((await check()).jobs),message);
      }
    });
    await scenario('Cabo: a running row with an expired native call is waiting, not executing',async()=>{
      const id=await job('running',0);
      await client.query(`UPDATE codex_jobs SET started_at=now()-interval '30 minutes' WHERE id=$1`,[id]);
      await client.query(`INSERT INTO agent_calls VALUES($1,$2,'running',now()-interval '20 minutes',now()-interval '1 minute')`,[randomUUID(),id]);
      assert.equal(activity((await check()).jobs),'Queued for processing');
      await client.query(`UPDATE test_readiness SET gate='{"ready":false,"reason":"agent_account_cooldown"}' WHERE task='runtime_review'`);
      assert.equal(activity((await check()).jobs),'Waiting to retry the provider');
      await client.query(`UPDATE agent_calls SET lease_expires_at=now()+interval '1 minute' WHERE job_id=$1`,[id]);
      assert.equal(activity((await check()).jobs),'Reviewing facts and source coverage');
    });
    await scenario('the startup allowance cannot make an abandoned running row active indefinitely',async()=>{
      const id=await job('running',0);
      assert.equal(activity((await check()).jobs),'Reviewing facts and source coverage');
      await client.query(`UPDATE codex_jobs SET started_at=now()-interval '31 seconds' WHERE id=$1`,[id]);
      assert.equal(activity((await check()).jobs),'Queued for processing');
    });
    await scenario('a scheduled recovery is waiting until its retry time, then queued',async()=>{
      const id=await job('failed',0,'codex_timeout');
      await client.query(`INSERT INTO test_recovery VALUES($1,now()+interval '60 seconds')`,[id]);
      assert.equal(activity((await check()).jobs),'Waiting for an automatic retry');
      await client.query(`UPDATE test_recovery SET available_at=now()-interval '1 second'`);
      assert.equal(activity((await check()).jobs),'Queued for processing');
    });
    await scenario('exhausted review bursts wait for daily recovery rather than claiming execution',async()=>{
      await job('failed',0,'codex_run_failed');
      assert.equal(activity((await check()).jobs),'Waiting for an automatic retry');
    });
    await scenario('a terminal current failure remains visible',async()=>{
      await job('failed',0,'fixture_evidence_missing','parser_patch');
      assert.equal(activity((await check()).jobs),'Processing is blocked');
    });
    await scenario('expired topo leases are queued and both extraction and verification gates apply',async()=>{
      const id=randomUUID();
      await client.query(`INSERT INTO topo_record_jobs VALUES($1,$2,'running',now(),now()-interval '1 second',now(),'agent_auth_unavailable')`,[id,run]);
      assert.equal(activity((await check()).jobs),'Queued for processing');
      await client.query(`UPDATE test_readiness SET gate='{"ready":false,"reason":"agent_auth_unavailable"}' WHERE task='topo_verification'`);
      assert.equal(activity((await check()).jobs),'Waiting for a provider connection');
      await client.query(`UPDATE topo_record_jobs SET lease_expires_at=now()+interval '1 minute' WHERE id=$1`,[id]);
      assert.equal(activity((await check()).jobs),'Reviewing facts and source coverage');
    });
    await scenario('completed replacement topo jobs suppress earlier failed attempts',async()=>{
      await client.query(`INSERT INTO topo_record_jobs VALUES
        ($1,$3,'failed',now()-interval '1 day',NULL,now(),'stale_topo_job'),
        ($2,$3,'succeeded',now(),NULL,now(),NULL)`,[randomUUID(),randomUUID(),run]);
      assert.deepEqual((await check()).jobs,[]);
    });
    await scenario('other source runs cannot affect this source activity',async()=>{
      const other=randomUUID();
      await client.query(`INSERT INTO codex_jobs VALUES($1,'targeted_repair','fact_feedback',$2,'running',
        jsonb_build_object('ingestionRunId',$3::text),now(),now(),NULL,now(),NULL,NULL)`,[randomUUID(),randomUUID(),other]);
      assert.deepEqual((await check()).jobs,[]);
    });
  } finally {await client.query('ROLLBACK');await client.end();}
});
