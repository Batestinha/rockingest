import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {claimCodexJob,nextCodexJobId} from './codexJobQueue.js';

const url=process.env.AI_EXTRACTION_REVIEW_TEST_DATABASE_URL;
test('native queue helpers share page reviews across sources and retain interruption history',{skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_ai_review_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const pool=new pg.Pool({connectionString:url}),account=randomUUID(),runs:string[]=[],sources:string[][]=[];
  const original=(await pool.query('SELECT routing FROM processing_settings WHERE singleton')).rows[0].routing;
  try{
    const configuration={model:'fixture-review',reasoningSettings:{},vision:true,nativeContract:'2026-10-06.1',verifiedAt:'2026-10-08T00:00:00Z'};
    await pool.query(`INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
      VALUES($1,'Isolated review queue provider','compatible','api','http://rockingest-local-model:8000/v1',$2)`,
    [account,{verifiedConfigurations:[configuration]}]);
    const primary={provider:'compatible',accessType:'api',endpoint:'http://rockingest-local-model:8000/v1',
      model:'fixture-review',reasoningSettings:{},accountPreferences:[account]};
    await pool.query('UPDATE processing_settings SET routing=$1 WHERE singleton',
      [{version:3,preferredAccountId:null,tasks:{runtime_review:{primary,fallbacks:[]}}}]);
    for(const [size,age,state] of [[27,120,'active'],[2,60,'active'],[1,180,'suspended'],[1,-60,'active']] as const){
      const document=randomUUID(),run=randomUUID(),jobs:string[]=[];runs.push(run);
      await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
        VALUES($1,'Isolated review fairness source','application/pdf',$2,'/isolated/fairness.pdf')`,
      [document,document.replaceAll('-','').repeat(2)]);
      await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')",[run,document]);
      await pool.query(`INSERT INTO source_cycles(id,source_document_id,state) VALUES($1,$2,$3)
        ON CONFLICT(id) DO UPDATE SET state=excluded.state`,[run,document,state]);
      for(let number=1;number<=size;number++){
        const page=randomUUID(),job=randomUUID();
        await pool.query('INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number) VALUES($1,$2,$3,$4)',
          [page,document,run,number]);
        await pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,available_at)
          VALUES($1,'runtime_review','source_page',$2,now()-($3 * interval '1 minute')+($4 * interval '1 second'))`,
        [job,page,age,number]);jobs.push(job);
      }
      sources.push(jobs);
    }
    const [large,small,paused,delayed]=sources as [string[],string[],string[],string[]];
    for(const expected of [large[0],small[0],large[1],small[1]]){
      assert.equal(await nextCodexJobId(pool,'runtime_review'),expected);
      assert.equal((await claimCodexJob(pool,'runtime_review'))?.id,expected);
    }
    await pool.query("UPDATE codex_jobs SET state='queued',started_at=NULL WHERE id=$1",[small[1]]);
    assert.equal(await nextCodexJobId(pool,'runtime_review'),large[2],'An interrupted source keeps its dispatch history');
    assert.equal((await claimCodexJob(pool,'runtime_review'))?.id,large[2]);
    assert.equal(Number((await pool.query('SELECT sum(attempt_count) AS attempts FROM codex_jobs WHERE id=ANY($1)',
      [[...paused,...delayed]])).rows[0].attempts),0);
    await pool.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY($1)",[runs]);
    const document=randomUUID(),run=randomUUID();runs.push(run);
    await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'Retry fairness source','application/pdf',$2,'/isolated/retries.pdf')`,
    [document,document.replaceAll('-','').repeat(2)]);
    await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')",[run,document]);
    await pool.query('INSERT INTO source_cycles(id,source_document_id) VALUES($1,$2) ON CONFLICT DO NOTHING',[run,document]);
    const pages=[randomUUID(),randomUUID(),randomUUID()],fresh:string[]=[randomUUID(),randomUUID()];
    for(const [index,page] of pages.entries())await pool.query(
      'INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number) VALUES($1,$2,$3,$4)',
      [page,document,run,index+1]);
    const failed=randomUUID(),retry=randomUUID(),nextRetry=randomUUID();
    await pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,created_at,finished_at)
      VALUES($1,'runtime_review','source_page',$2,'failed',now()-interval '1 hour',now())`,[failed,pages[0]]);
    for(const [index,job] of fresh.entries())await pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,created_at)
      VALUES($1,'runtime_review','source_page',$2,now()-interval '10 minutes')`,[job,pages[index+1]]);
    const enqueueRetry=(job:string,previous:string)=>pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,input_json)
      VALUES($1,'runtime_review','source_page',$2,$3)`,[job,pages[0],{retryOfJobId:previous}]);
    await enqueueRetry(retry,failed);
    assert.equal((await claimCodexJob(pool,'runtime_review'))?.id,retry,'Recovery retains the page original arrival');
    await pool.query("UPDATE codex_jobs SET state='failed',finished_at=now() WHERE id=$1",[retry]);
    await enqueueRetry(nextRetry,retry);
    const firstFresh=(await claimCodexJob(pool,'runtime_review'))?.id;
    assert.ok(fresh.includes(firstFresh!),'Repeated failures cannot monopolize source review');
    assert.equal((await claimCodexJob(pool,'runtime_review'))?.id,nextRetry,'Fresh pages cannot indefinitely postpone recovery');
    assert.equal((await claimCodexJob(pool,'runtime_review'))?.id,fresh.find(id=>id!==firstFresh));
    await pool.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);
    assert.equal(await nextCodexJobId(pool,'runtime_review'),null);
    assert.equal(await claimCodexJob(pool,'runtime_review'),null);
  }finally{
    await pool.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY($1)",[runs]);
    await pool.query('UPDATE processing_settings SET routing=$1 WHERE singleton',[original]);
    await pool.query('DELETE FROM agent_connections WHERE id=$1',[account]);await pool.end();
  }
});
