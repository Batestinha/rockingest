import assert from 'node:assert/strict';
import {createHash,randomUUID} from 'node:crypto';
import {chmod,mkdtemp,readFile,rm,writeFile,stat} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import test from 'node:test';
import pg from 'pg';
import {config} from './config.js';
import {receiveCapture} from './captureService.js';
import {reprocessRetainedSources} from './workflowCutover.js';
import {advanceSourceCopy} from './sourceCopyTransfer.js';
import {canonicalJson} from './rockdb-contract/canonical-json.js';
import {WorkflowClaim,transition,workflowPool,peekWorkflow} from './workflow.js';

const url=process.env.WORKFLOW_CAPTURE_TEST_DATABASE_URL;
const sha=(bytes:Buffer|string)=>createHash('sha256').update(bytes).digest('hex');
test('retained-original cutover and transfer use real claims and atomic receipts',{skip:!url},async t=>{
  assert.equal(url,'postgresql://climbing@127.0.0.1/rockingest_workflow_test');
  const admin=new pg.Pool({connectionString:url});
  const pool=workflowPool(new pg.Pool({connectionString:url!.replace('climbing@','climbing_api@')}));
  const root=await mkdtemp(path.join(tmpdir(),'workflow-maintenance-'));const runs:string[]=[];
  const settings={storage:config.STORAGE_DIR,origin:config.ROCKDB_SOURCE_COPY_ORIGIN,token:config.ROCKDB_SOURCE_COPY_TOKEN_FILE};
  const originalFetch=globalThis.fetch;config.STORAGE_DIR=root;
  try{
    await t.test('a fresh extraction atomically fences the previous cycle and preserves its evidence',async()=>{
      const document=randomUUID();
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status) VALUES($1,'Isolated reprocessing fixture.pdf','application/pdf',$2,'/unused','uploaded')",[document,sha(document)]);
      const first=(await pool.query("INSERT INTO ingestion_runs(source_document_id,status) VALUES($1,'queued') RETURNING *",[document])).rows[0];runs.push(first.workflow_run_id);
      const owned=await WorkflowClaim.acquire(pool,'rockingest-ingestion','foreground','source.extract',first.workflow_task_id);assert.ok(owned);
      try{
        await owned.checkpoint(pool,'isolated-saved-work',{immutableEvidence:true});
        const next=(await pool.query("INSERT INTO ingestion_runs(source_document_id,status) VALUES($1,'queued') RETURNING *",[document])).rows[0];runs.push(next.workflow_run_id);
        assert.notEqual(next.workflow_run_id,first.workflow_run_id);
        assert.equal((await pool.query('SELECT state FROM workflow_runs WHERE id=$1',[first.workflow_run_id])).rows[0].state,'superseded');
        assert.equal((await pool.query('SELECT state FROM source_cycles WHERE id=$1',[first.id])).rows[0].state,'ended');
        assert.equal((await pool.query('SELECT state FROM source_cycles WHERE id=$1',[next.id])).rows[0].state,'active');
        assert.equal((await pool.query('SELECT predecessor_id FROM workflow_runs WHERE id=$1',[next.workflow_run_id])).rows[0].predecessor_id,first.workflow_run_id);
        assert.equal((await pool.query("SELECT count(*)::int AS n FROM workflow_results WHERE task_id=$1 AND result_key='isolated-saved-work'",[first.workflow_task_id])).rows[0].n,1);
        await assert.rejects(owned.require(pool),/claim lost/u);
      }finally{await owned.release();}
    });
    await t.test('reprocessing preserves original bytes and acceptance, and replay creates no duplicate work',async()=>{
      const original=path.join(root,'original.pdf');const bytes=Buffer.from('%PDF-1.4\n% Isolated intake transaction fixture\n%%EOF');
      await writeFile(original,bytes,{mode:0o400});
      const client=await pool.connect();let capture;
      try{await client.query('BEGIN');capture=await receiveCapture(client,root,{originalFilename:'Isolated intake fixture.pdf',
        mediaType:'application/pdf',sha256:sha(bytes),sizeBytes:bytes.length,stagingPath:original,storagePath:original});
        await client.query('COMMIT');}finally{client.release();}
      const before=(await admin.query('SELECT * FROM source_captures WHERE id=$1',[capture.capture.id])).rows[0];runs.push(before.workflow_run_id);
      const web=(await pool.query(`INSERT INTO web_sources(display_name,start_url,normalized_url)
        VALUES('Isolated workflow website',$1,$1) RETURNING id`,['https://example.test/'+randomUUID()])).rows[0];
      const request={cutoverId:randomUUID(),captureIds:[before.id],webSourceIds:[web.id]};
      const plan=await reprocessRetainedSources(pool,root,request);
      assert.equal(plan.executed,false);assert.equal(plan.sources.length,2);
      await assert.rejects(reprocessRetainedSources(pool,root,request,true),/requires_global_pause/u);
      await admin.query("UPDATE source_automation_controls SET state='suspended' WHERE singleton");
      try{
        const result=await reprocessRetainedSources(pool,root,request,true);
        for(const source of result.sources)runs.push(String(source.workflowRunId));
        const fresh=(await admin.query('SELECT c.*,w.accepted_at FROM source_captures c JOIN workflow_runs w ON w.id=c.workflow_run_id WHERE c.id=$1',[result.sources[0]!.captureId])).rows[0];
        assert.equal(fresh.accepted_at.toISOString(),before.created_at.toISOString());
        assert.equal(fresh.workspace_document_id,before.workspace_document_id);
        assert.deepEqual(await readFile(fresh.received_path),bytes);assert.deepEqual(await readFile(before.received_path),bytes);
        assert.equal((await admin.query('SELECT state FROM workflow_runs WHERE id=$1',[before.workflow_run_id])).rows[0].state,'superseded');
        assert.equal((await admin.query("SELECT count(*)::int AS n FROM workflow_events WHERE run_id=$1 AND event='automation_paused'",[fresh.workflow_run_id])).rows[0].n,1);
        const replay=await reprocessRetainedSources(pool,root,request,true);
        assert.ok(replay.sources.every(source=>source.replayed));
        assert.deepEqual(replay.sources.map(source=>source.workflowRunId),result.sources.map(source=>source.workflowRunId));
        assert.equal((await admin.query('SELECT count(*)::int AS n FROM capture_preparation_jobs WHERE capture_id=$1',[fresh.id])).rows[0].n,1);
      }finally{await admin.query("UPDATE source_automation_controls SET state='active' WHERE singleton");}
    });
    await t.test('copy resumes from remote offset after a crash without committing an incomplete local result',async()=>{
      const document=randomUUID(),run=randomUUID(),file=path.join(root,'source-copy.pdf');runs.push(run);
      const bytes=Buffer.alloc(1_048_579,65),digest=sha(bytes);await writeFile(file,bytes,{mode:0o400});
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status) VALUES($1,'Isolated copy fixture.pdf','application/pdf',$2,$3,'processed')",[document,digest,file]);
      await transition(pool,'start',{id:run,subjectKind:'repair',subjectId:document,inputKey:digest,acceptedAt:new Date().toISOString()});
      const task=await transition(pool,'enqueue',{runId:run,key:'copy',kind:'source.copy',executor:'rockingest-coordinator',
        serviceClass:'background',input:{sourceDocumentId:document}});
      const tokenPath=path.join(root,'copy-token');await writeFile(tokenPath,'isolated-source-transfer-0123456789abcdef',{mode:0o400});
      config.ROCKDB_SOURCE_COPY_TOKEN_FILE=tokenPath;config.ROCKDB_SOURCE_COPY_ORIGIN='https://isolated-rockdb.test';
      const unsigned={contract:'topomare.rockdb.source-copy.v1',sourceDocumentId:document,sha256:digest,sizeBytes:bytes.length,
        objectKey:'source-copies/objects/'+digest,verifiedAt:new Date().toISOString()};
      const receipt={...unsigned,receiptSha256:sha(canonicalJson(unsigned))};let offset=0,puts=0;
      globalThis.fetch=async(input,options)=>{
        const address=String(input);
        if(options?.method==='PUT'){
          assert.ok(address.endsWith('/chunks/'+offset));const chunk=Buffer.from(options.body as Buffer);
          assert.deepEqual(chunk,bytes.subarray(offset,offset+chunk.length));offset+=chunk.length;puts++;
          return Response.json({offset,complete:offset===bytes.length,receipt:offset===bytes.length?receipt:null});
        }
        return Response.json({offset,complete:offset===bytes.length,receipt:offset===bytes.length?receipt:null});
      };
      const claim=async()=>{await peekWorkflow(pool,'rockingest-coordinator');
        const owned=await WorkflowClaim.acquire(pool,'rockingest-coordinator','background','source.copy',task.id);assert.ok(owned);return owned;};
      let owned=await claim();try{await advanceSourceCopy(pool,owned);}finally{await owned.release();}
      assert.equal(offset,1_048_576);
      assert.equal((await pool.query('SELECT count(*)::int AS n FROM source_copy_receipts WHERE source_document_id=$1',[document])).rows[0].n,0);
      owned=await claim();owned.finish=async()=>{throw new Error('injected completion crash');};
      try{await assert.rejects(advanceSourceCopy(pool,owned),/injected completion crash/u);}finally{await owned.release();}
      assert.equal((await pool.query('SELECT count(*)::int AS n FROM source_copy_receipts WHERE source_document_id=$1',[document])).rows[0].n,0);
      owned=await claim();try{await advanceSourceCopy(pool,owned);}finally{await owned.release();}
      assert.equal(puts,2,'committed remote bytes are not sent again');
      assert.equal((await pool.query('SELECT state FROM workflow_tasks WHERE id=$1',[task.id])).rows[0].state,'completed');
      assert.equal((await pool.query('SELECT count(*)::int AS n FROM source_copy_receipts WHERE source_document_id=$1',[document])).rows[0].n,1);
      assert.equal((await stat(file)).size,bytes.length);
    });
  }finally{
    globalThis.fetch=originalFetch;Object.assign(config,{STORAGE_DIR:settings.storage,ROCKDB_SOURCE_COPY_ORIGIN:settings.origin,ROCKDB_SOURCE_COPY_TOKEN_FILE:settings.token});
    await admin.query("UPDATE source_automation_controls SET state='active' WHERE singleton");
    for(const id of runs){const state=(await admin.query('SELECT state FROM workflow_runs WHERE id=$1',[id])).rows[0]?.state;
      if(state==='active'||state==='suspended')await transition(pool,'supersede',{runId:id,reason:'isolated_fixture_finished'});}
    await rm(root,{recursive:true,force:true});await pool.end();await admin.end();
  }
});
