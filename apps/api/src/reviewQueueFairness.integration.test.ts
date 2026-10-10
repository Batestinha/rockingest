import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {claimCodexJob,nextCodexJobId,failCodexJob,type CodexJob} from './codexJobQueue.js';
import {WorkflowClaim,workflowOutput,transition} from './workflow.js';

const url=process.env.AI_EXTRACTION_REVIEW_TEST_DATABASE_URL;
test('native queue helpers share page reviews across sources and retain interruption history',{skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_ai_review_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const pool=new pg.Pool({connectionString:url}),account=randomUUID(),runs:string[]=[],sources:string[][]=[];
  const claims:CodexJob[]=[];
  async function claim(){const job=await claimCodexJob(pool,'runtime_review');if(job)claims.push(job);return job;}
  async function finishExtraction(run:string,pages:string[]){
    const task=(await pool.query('SELECT workflow_task_id FROM ingestion_runs WHERE id=$1',[run])).rows[0].workflow_task_id;
    const owned=await WorkflowClaim.acquire(pool,'rockingest-ingestion','foreground','source.extract',task);assert.ok(owned);
    try{await workflowOutput(pool,owned,async client=>{
      for(const [index,page] of pages.entries())await owned.checkpoint(client,'page:'+(index+1),{sourcePageId:page,fixture:'upstream extraction boundary'});
      await owned.finish(client,{fixture:'upstream extraction boundary',pages:pages.length});
    });}finally{await owned.release();}
  }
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
      const document=randomUUID(),run=randomUUID(),jobs:string[]=[],pages:string[]=[];runs.push(run);
      await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
        VALUES($1,'Isolated review fairness source','application/pdf',$2,'/isolated/fairness.pdf')`,
      [document,document.replaceAll('-','').repeat(2)]);
      await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')",[run,document]);
      for(let number=1;number<=size;number++){
        const page=randomUUID(),job=randomUUID();pages.push(page);
        await pool.query('INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number) VALUES($1,$2,$3,$4)',
          [page,document,run,number]);
        await pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,available_at)
          VALUES($1,'runtime_review','source_page',$2,now()-($3 * interval '1 minute')+($4 * interval '1 second'))`,
        [job,page,age,number]);jobs.push(job);
      }
      await finishExtraction(run,pages);
      await pool.query('UPDATE source_cycles SET state=$2 WHERE id=$1',[run,state]);
      sources.push(jobs);
    }
    const [large,small,paused,delayed]=sources as [string[],string[],string[],string[]];
    for(const expected of [large[0],small[0],large[1],small[1]]){
      assert.equal(await nextCodexJobId(pool,'runtime_review'),expected);
      assert.equal((await claim())?.id,expected);
    }
    await claims.find(job=>job.id===small[1])!.workflow!.release();
    assert.equal(await nextCodexJobId(pool,'runtime_review'),large[2],'An interrupted source keeps its dispatch history');
    assert.equal((await claim())?.id,large[2]);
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
    await finishExtraction(run,pages);
    const retry=randomUUID();
    for(const [index,job] of [retry,...fresh].entries())await pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id)
      VALUES($1,'runtime_review','source_page',$2)`,[job,pages[index]]);
    const first=await claim();assert.equal(first?.id,retry);assert.ok(first?.workflow);
    await first.workflow.checkpoint(pool,'saved-unit',{fixture:'immutable review unit'});
    await failCodexJob(pool,first,new Error('isolated controller failure'));await first.workflow.release();
    await transition(pool,'retry',{taskId:first.workflow.task.id});
    const freshClaims=[await claim(),await claim()];
    assert.deepEqual(freshClaims.map(job=>job?.id).sort(),fresh.sort(),'Fresh page work gets its turn before the retry');
    const recovered=await claim();assert.equal(recovered?.id,retry);assert.equal(recovered?.attemptCount,2);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM workflow_results WHERE task_id=$1 AND result_key='saved-unit'",[first.workflow.task.id])).rows[0].n,1);
    await recovered!.workflow!.defer(pool,'quantum_complete');await recovered!.workflow!.release();
    await pool.query('UPDATE agent_connections SET enabled=false WHERE id=$1',[account]);
    assert.equal(await nextCodexJobId(pool,'runtime_review'),null);
    assert.equal(await claimCodexJob(pool,'runtime_review'),null);
  }finally{
    for(const job of claims)await job.workflow!.release();
    await pool.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY($1)",[runs]);
    await pool.query('UPDATE processing_settings SET routing=$1 WHERE singleton',[original]);
    await pool.query('DELETE FROM agent_connections WHERE id=$1',[account]);await pool.end();
  }
});
