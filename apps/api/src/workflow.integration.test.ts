import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {claimCodexJob,rateLimitCodexJob,succeedCodexJob,deferCodexJobForAuth} from './codexJobQueue.js';
import {WorkflowClaim,outsideWorkflow,transition,withWorkflowClaim,workflowOutput,workflowPool,peekWorkflow} from './workflow.js';
import {advanceWorkflowOnce} from './workflowCoordinator.js';
import {workflowSourceProgress} from './workflowSourceProgress.js';
import {advanceParserPatchReextractionOnce} from './sourceParserReextraction.js';
import type {FactWorkspace} from '@topomare/rockingest-core';

const url=process.env.WORKFLOW_CAPTURE_TEST_DATABASE_URL;
test('TypeScript workers use the shared claim, retry and atomic output authority', {skip:!url},async t=>{
  assert.equal(url,'postgresql://climbing@127.0.0.1/rockingest_workflow_test');
  const admin=new pg.Pool({connectionString:url});
  const pool=workflowPool(new pg.Pool({connectionString:url!.replace('climbing@','climbing_runtime@')}));
  const ownedRuns:string[]=[];
  async function fixture(){
    const id=randomUUID();
    await pool.query("INSERT INTO training_campaigns(id,name) VALUES($1,'Isolated workflow contract fixture')",[id]);
    const job=(await pool.query<{id:string;workflow_run_id:string;workflow_task_id:string}>(`
      INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
        VALUES('candidate_review','training_campaign',$1,'{}') RETURNING id,workflow_run_id,workflow_task_id`,[id])).rows[0]!;
    ownedRuns.push(job.workflow_run_id);return {...job,campaignId:id};
  }
  async function suspend(id:string){await transition(pool,'supersede',{runId:id,reason:'isolated_fixture_finished'});}
  try{
    await t.test('a repaired child holds its parent until the replacement actually completes',async()=>{
      const parent=randomUUID(),original=randomUUID(),replacement=randomUUID(),latest=randomUUID(),subject=randomUUID();
      const acceptedAt=new Date().toISOString();
      for(const [id,subjectId] of [[parent,randomUUID()],[original,subject]] as const){
        await transition(pool,'start',{id,subjectKind:'document',subjectId,inputKey:id,acceptedAt});
        ownedRuns.push(id);
      }
      await transition(pool,'child',{runId:parent,childId:original});
      for(const id of [parent,original])await transition(pool,'seal',{runId:id,evidence:{fixture:'closed source'}});
      await suspend(original);
      assert.equal((await pool.query('SELECT remaining_children FROM workflow_progress WHERE run_id=$1',[parent])).rows[0].remaining_children,1,
        'supersession alone cannot complete an accepted source');
      await transition(pool,'start',{id:replacement,subjectKind:'document',subjectId:subject,inputKey:replacement,
        acceptedAt,predecessorId:original});ownedRuns.push(replacement);
      await transition(pool,'seal',{runId:replacement,evidence:{fixture:'closed repaired source'}});
      const finalizer=async(id:string)=>{
        const task=(await pool.query("SELECT id FROM workflow_tasks WHERE run_id=$1 AND kind='source.finalize'",[id])).rows[0];
        return WorkflowClaim.acquire(pool,'rockingest-coordinator','background','source.finalize',task.id);
      };
      assert.equal(await finalizer(parent),null,'the new extraction still blocks its parent');
      await suspend(replacement);
      await transition(pool,'start',{id:latest,subjectKind:'document',subjectId:subject,inputKey:latest,
        acceptedAt,predecessorId:replacement});ownedRuns.push(latest);
      await transition(pool,'seal',{runId:latest,evidence:{fixture:'second repair'}});
      assert.equal(await finalizer(parent),null,'successive repairs retain the same obligation');
      const child=await finalizer(latest);assert.ok(child);
      try{await child.finish(pool,{fixture:'all replacement obligations completed'});}finally{await child.release();}
      assert.equal((await pool.query('SELECT remaining_children FROM workflow_progress WHERE run_id=$1',[parent])).rows[0].remaining_children,0,
        'a successfully repaired source must release the original parent');
      const parentClaim=await finalizer(parent);assert.ok(parentClaim);
      try{await parentClaim.finish(pool,{fixture:'all linked sources completed'});}finally{await parentClaim.release();}
      assert.equal((await pool.query('SELECT state FROM workflow_runs WHERE id=$1',[original])).rows[0].state,'superseded',
        'historical interrupted work must not be rewritten as completed');
    });
    await t.test('re-extraction carries accepted children before sealing the new workflow',async()=>{
      const document=randomUUID(),parent=randomUUID(),child=randomUUID(),acceptedAt=new Date().toISOString();
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'Re-extraction hierarchy.pdf','application/pdf',$2,'/qa/hierarchy.pdf')",
        [document,document.replaceAll('-','').repeat(2)]);
      for(const [id,subjectId] of [[parent,document],[child,randomUUID()]] as const){
        await transition(pool,'start',{id,subjectKind:'document',subjectId,inputKey:id,acceptedAt});ownedRuns.push(id);
      }
      await transition(pool,'child',{runId:parent,childId:child});
      const original=(await pool.query("INSERT INTO ingestion_runs(source_document_id,workflow_run_id,status) VALUES($1,$2,'completed') RETURNING *",[document,parent])).rows[0];
      await transition(pool,'seal',{runId:parent,evidence:{fixture:'original accepted children'}});
      const next=(await pool.query('INSERT INTO ingestion_runs(source_document_id) VALUES($1) RETURNING *',[document])).rows[0];
      ownedRuns.push(next.workflow_run_id);
      const row=(await pool.query('SELECT * FROM workflow_progress WHERE run_id=$1',[next.workflow_run_id])).rows[0];
      assert.ok(row.discovery_closed_at);
      assert.equal(row.remaining_children,1);
      assert.deepEqual((await pool.query('SELECT child_id FROM workflow_children WHERE parent_id=$1',[next.workflow_run_id])).rows,
        [{child_id:child}],'the new workflow retains immutable accepted-child links');
      assert.equal((await pool.query('SELECT state FROM source_cycles WHERE id=$1',[original.id])).rows[0].state,'ended');
      assert.deepEqual((await pool.query('SELECT run_id FROM rockingest_workflow_replacements($1)',[parent])).rows,
        [{run_id:next.workflow_run_id}]);
      await suspend(next.workflow_run_id);await suspend(child);
    });
    await t.test('a native parser promotion automatically reextracts its sources exactly once',async sub=>{
      const application=new pg.Pool({connectionString:url!.replace('climbing@','climbing_api@')});
      sub.after(()=>application.end());
      const document=randomUUID(),page=randomUUID(),cluster=randomUUID(),patch=randomUUID();
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'Parser repair fixture.pdf','application/pdf',$2,'/qa/repair.pdf')",
        [document,document.replaceAll('-','').repeat(2)]);
      const run=(await pool.query("INSERT INTO ingestion_runs(source_document_id,status,page_count) VALUES($1,'completed',1) RETURNING *",[document])).rows[0];
      ownedRuns.push(run.workflow_run_id);
      const web=randomUUID();
      await pool.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Parser repair parent',$2,$2)",
        [web,'https://example.test/'+web]);
      const parent=(await pool.query("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES($1,'initial') RETURNING *",[web])).rows[0];
      ownedRuns.push(parent.workflow_run_id);
      await transition(pool,'child',{runId:parent.workflow_run_id,childId:run.workflow_run_id});
      await pool.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES($1,$2,$3,1,'Immutable route evidence')",[page,document,run.id]);
      await pool.query("INSERT INTO parser_gap_clusters(id,component,gap_key,summary,parser_version) VALUES($1,'candidates',$2,'Isolated repair','fixture-v1')",[cluster,cluster]);
      await pool.query(`INSERT INTO parser_gap_evidence(cluster_id,source_kind,source_id,source_document_id,source_page_id,
        parser_version,component,gap_key,human_status) VALUES($1,'deterministic_feedback',$2,$3,$4,'fixture-v1','candidates',$5,'useful')`,
        [cluster,randomUUID(),document,page,cluster]);
      await pool.query(`INSERT INTO auto_patch_runs(id,cluster_id,branch_name,status,commit_sha,promotion_bundle_sha256)
        VALUES($1,$2,'auto/parser-gap/isolated','promotion_queued',$3,$4)`,[patch,cluster,'a'.repeat(40),'b'.repeat(64)]);
      await advanceParserPatchReextractionOnce(application);
      assert.equal((await pool.query('SELECT count(*)::int AS n FROM ingestion_runs WHERE source_document_id=$1',[document])).rows[0].n,1,
        'an unverified candidate cannot restart extraction');
      const receipt={contract:'rockingest.parser-promotion.receipt.v1',actorKind:'machine',state:'deployed',
        runId:patch,commit:'a'.repeat(40),bundleSha256:'b'.repeat(64),verification:{testSuite:'installed-parser-tests',evaluationSha256:'c'.repeat(64)}};
      const acknowledge=`UPDATE auto_patch_runs SET status='merged',deployment_status='deployed',deployment_commit_sha=commit_sha,
        local_release_id=commit_sha,local_release_report_json=$2,deployment_completed_at=now() WHERE id=$1`;
      await assert.rejects(pool.query(acknowledge,[patch,receipt]),/verified host consumer receipt/u);
      await admin.query(acknowledge,[patch,receipt]);
      await advanceParserPatchReextractionOnce(application);
      await advanceParserPatchReextractionOnce(application);
      const cycles=(await pool.query('SELECT id,status,workflow_run_id FROM ingestion_runs WHERE source_document_id=$1 ORDER BY created_at,id',[document])).rows;
      assert.equal(cycles.length,2,'a verified repair must automatically start exactly one new extraction');
      assert.equal(cycles[1].status,'queued');ownedRuns.push(cycles[1].workflow_run_id);
      assert.equal((await pool.query('SELECT text_content FROM source_pages WHERE id=$1',[page])).rows[0].text_content,'Immutable route evidence');
      assert.equal((await pool.query("SELECT count(*)::int AS n FROM source_cycle_events WHERE cycle_id=$1 AND event_kind='extraction_restarted'",[run.id])).rows[0].n,1);
      assert.equal((await pool.query('SELECT state FROM workflow_runs WHERE id=$1',[run.workflow_run_id])).rows[0].state,'superseded');
      const workspace={sourceId:web,documentId:null,runId:null,subjects:[]} as unknown as FactWorkspace;
      const progress=await workflowSourceProgress(pool,workspace,'web');assert.ok(progress?.workflow);
      assert.equal(progress.workflow.remainingTasks,4,'only the current child extraction and its completion audit remain');
      assert.deepEqual(progress.linkedSources,{total:1,complete:0});
      await pool.query("UPDATE web_source_checks SET status='cancelled',completed_at=now() WHERE id=$1",[parent.id]);
      assert.equal((await pool.query('SELECT state FROM workflow_runs WHERE id=$1',[cycles[1].workflow_run_id])).rows[0].state,'superseded',
        'cancelling a parent fences the current replacement child');
    });
    await t.test('output and completion roll back together through nested domain helpers',async()=>{
      const item=await fixture();const job=await claimCodexJob(pool,'candidate_review');assert.ok(job?.workflow);
      assert.equal(await advanceWorkflowOnce(pool),0,'an active native task prevents source completion');
      await withWorkflowClaim(job.workflow,async()=>{
        await assert.rejects(workflowOutput(pool,job.workflow!,async()=>{
          const helper=await pool.connect();
          try{
            await helper.query('BEGIN');
            await helper.query("UPDATE training_campaigns SET name='uncommitted output' WHERE id=$1",[item.campaignId]);
            await helper.query('COMMIT');
          }finally{helper.release();}
          await succeedCodexJob(pool,job,{fixture:true});
          throw new Error('injected failure after completion');
        }),/injected failure/u);
        const row=(await pool.query('SELECT name FROM training_campaigns WHERE id=$1',[item.campaignId])).rows[0];
        assert.equal(row.name,'Isolated workflow contract fixture');
        assert.equal((await pool.query('SELECT state FROM workflow_tasks WHERE id=$1',[item.workflow_task_id])).rows[0].state,'running');
        await workflowOutput(pool,job.workflow!,async()=>{
          await pool.query("UPDATE training_campaigns SET name='committed output' WHERE id=$1",[item.campaignId]);
          await succeedCodexJob(pool,job,{fixture:true});
        });
      });
      assert.equal((await pool.query('SELECT name FROM training_campaigns WHERE id=$1',[item.campaignId])).rows[0].name,'committed output');
      assert.equal(await advanceWorkflowOnce(pool),1);
      assert.equal((await pool.query('SELECT state,remaining_tasks FROM workflow_progress WHERE run_id=$1',[item.workflow_run_id])).rows[0].state,'completed');
    });
    await t.test('a stale allocation cannot write through a separately borrowed client',async()=>{
      const item=await fixture();const job=await claimCodexJob(pool,'candidate_review');assert.ok(job?.workflow);
      await withWorkflowClaim(job.workflow,async()=>{
        await outsideWorkflow(()=>admin.query("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=$1",[item.workflow_task_id]));
        const client=await pool.connect();
        try{await assert.rejects(client.query("UPDATE training_campaigns SET name='stale output' WHERE id=$1",[item.campaignId]),/claim lost/u);}
        finally{client.release();}
      });
      assert.equal((await pool.query('SELECT name FROM training_campaigns WHERE id=$1',[item.campaignId])).rows[0].name,'Isolated workflow contract fixture');
      await suspend(item.workflow_run_id);
    });
    await t.test('concurrent claims cannot share work and a provider delay retains the task',async()=>{
      for(let round=0;round<12;round++){
        const item=await fixture();
        const attempts=await Promise.allSettled(Array.from({length:4},()=>claimCodexJob(pool,'candidate_review')));
        const jobs=attempts.flatMap(result=>result.status==='fulfilled'&&result.value?[result.value]:[]);
        try{
          assert.equal(attempts.filter(result=>result.status==='rejected').length,0,'a concurrent claimant must lose cleanly');
          assert.equal(jobs.length,1);const job=jobs[0]!;
          await withWorkflowClaim(job.workflow!,()=>rateLimitCodexJob(pool,job,new Error('429 retry-after: 60')));
          assert.equal(await claimCodexJob(pool,'candidate_review'),null);
          const state=(await pool.query('SELECT state,interruption_class FROM workflow_tasks WHERE id=$1',[item.workflow_task_id])).rows[0];
          assert.deepEqual(state,{state:'retrying',interruption_class:'working'});
          assert.equal((await pool.query('SELECT count(*)::integer AS n FROM codex_jobs WHERE resource_id=$1',[item.campaignId])).rows[0].n,1);
        }finally{
          for(const job of jobs)await job.workflow!.release();
          await suspend(item.workflow_run_id);
        }
      }
    });
    await t.test('provider availability is shared by dispatch and claims without launching a worker',async()=>{
      const item=await fixture();
      try{
        await admin.query("UPDATE agent_connections SET enabled=false WHERE name='Isolated workflow provider fixture'");
        assert.equal(await peekWorkflow(pool,'rockingest-candidate-review'),null);
        const pending=(await pool.query("SELECT queued,blocked,blocked_reason FROM workflow_pending WHERE executor='rockingest-candidate-review'")).rows[0];
        assert.equal(pending.queued,0);assert.ok(pending.blocked>0);
        assert.equal(pending.blocked_reason,'agent_assignment_unavailable');
        await admin.query("UPDATE agent_connections SET enabled=true WHERE name='Isolated workflow provider fixture'");
        assert.equal((await peekWorkflow(pool,'rockingest-candidate-review'))?.id,item.workflow_task_id);
      }finally{
        await admin.query("UPDATE agent_connections SET enabled=true WHERE name='Isolated workflow provider fixture'");
        await suspend(item.workflow_run_id);
      }
    });
    await t.test('global pause fences the current owner even after automation resumes',async()=>{
      const item=await fixture();const job=await claimCodexJob(pool,'candidate_review');assert.ok(job?.workflow);
      try{
        await admin.query("UPDATE source_automation_controls SET state='suspended' WHERE singleton");
        await admin.query("UPDATE source_automation_controls SET state='active' WHERE singleton");
        await assert.rejects(workflowOutput(pool,job.workflow,client=>client.query("UPDATE training_campaigns SET name='stale' WHERE id=$1",[item.campaignId])),/claim lost/u);
      }finally{
        await job.workflow.release();
        await admin.query("UPDATE source_automation_controls SET state='active' WHERE singleton");
        await suspend(item.workflow_run_id);
      }
    });
    await t.test('source progress reports the same unfinished obligations and rejects unknown work',async()=>{
      const document=randomUUID();
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'Climbing workflow fixture.pdf','application/pdf',$2,'/qa/fixture.pdf')",
        [document,document.replaceAll('-','').repeat(2)]);
      const run=(await pool.query('INSERT INTO ingestion_runs(source_document_id,page_count) VALUES($1,2) RETURNING id,workflow_run_id',[document])).rows[0];
      ownedRuns.push(run.workflow_run_id);
      const workspace={sourceId:document,documentId:document,runId:run.id,subjects:[]} as unknown as FactWorkspace;
      const progress=await workflowSourceProgress(pool,workspace,'file');assert.ok(progress?.workflow);
      assert.equal(progress.automatedComplete,false);
      assert.equal(progress.extraction.completed,0);assert.equal(progress.extraction.total,2);
      assert.equal(progress.workflow.remainingTasks,2);
      assert.equal(progress.workflow.readyTasks,1);
      await assert.rejects(transition(pool,'enqueue',{runId:run.workflow_run_id,key:'unknown',kind:'missing.executor',
        executor:'rockingest-coordinator',serviceClass:'background',input:{}}),/unsupported workflow task executor/u);
      const repair=randomUUID();ownedRuns.push(repair);
      await transition(pool,'start',{id:repair,subjectKind:'repair',subjectId:randomUUID(),
        inputKey:'source-progress-repair',acceptedAt:new Date().toISOString()});
      await transition(pool,'enqueue',{runId:repair,key:'repair-extraction',kind:'source.extract',
        executor:'rockingest-ingestion',serviceClass:'foreground',
        input:{sourceDocumentId:document,ingestionRunId:run.id}});
      const repairing=await workflowSourceProgress(pool,workspace,'file');assert.ok(repairing?.workflow);
      assert.equal(repairing.workflow.remainingTasks,4);
      assert.equal(repairing.remaining.find(item=>item.stage==='Extraction')?.count,2,
        'same-source repair work remains in this source stage');
      assert.equal(repairing.remaining.find(item=>item.stage==='Source completion audit')?.count,2,
        'a repair finalizer remains local even without document metadata in its own input');
      assert.equal(repairing.remaining.some(item=>item.stage==='Linked files'),false);
      await suspend(repair);
      await suspend(run.workflow_run_id);
    });
    await t.test('a promoted PDF exposes its validated page total before extraction starts',async()=>{
      const captureId=randomUUID(),document=randomUUID(),hash=document.replaceAll('-','').repeat(2);
      const capture=(await pool.query(`INSERT INTO source_captures(id,filename,media_type,input_sha256,size_bytes,received_path)
        VALUES($1,'Validated climbing topo.pdf','application/pdf',$2,1234,$3) RETURNING *`,
        [captureId,hash,'/qa/'+captureId])).rows[0];
      ownedRuns.push(capture.workflow_run_id);
      const job=(await pool.query(`INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version)
        VALUES($1,1,'progress-fixture') RETURNING *`,[captureId])).rows[0];
      const workspace={sourceId:captureId,documentId:null,runId:null,subjects:[]} as unknown as FactWorkspace;
      assert.equal((await workflowSourceProgress(pool,workspace,'file'))?.extraction.total,null);
      const claim=await WorkflowClaim.acquire(pool,'rockingest-preparation','foreground','capture.prepare',job.workflow_task_id);
      assert.ok(claim);
      try{await workflowOutput(pool,claim,async client=>{
        await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
          VALUES($1,'Validated climbing topo.pdf','application/pdf',$2,'/qa/promoted.pdf')`,[document,hash]);
        await client.query(`INSERT INTO source_cleanup_receipts(capture_id,job_id,source_document_id,input_sha256,
          output_sha256,recipe_version,tool_versions,page_mapping,validation)
          VALUES($1,$2,$3,$4,$4,'progress-fixture','{}','[]',$5)`,
          [captureId,job.id,document,hash,{passed:true,pages:[{page:1},{page:2},{page:3}]}]);
        await client.query("UPDATE source_captures SET state='promoted',source_document_id=$2 WHERE id=$1",[captureId,document]);
        await client.query("UPDATE capture_preparation_jobs SET state='succeeded',completed_at=now() WHERE id=$1",[job.id]);
        const run=(await client.query(`INSERT INTO ingestion_runs(source_document_id,workflow_run_id)
          VALUES($1,$2) RETURNING id`,[document,capture.workflow_run_id])).rows[0];
        workspace.documentId=document;workspace.runId=run.id;
        await transition(client,'seal',{runId:capture.workflow_run_id,evidence:{fixture:'validated PDF'}});
        await claim.finish(client,{fixture:'validated PDF before extraction'});
      });}finally{await claim.release();}
      const progress=await workflowSourceProgress(pool,workspace,'file');assert.ok(progress);
      assert.equal(progress.capture.state,'complete');
      assert.equal(progress.capture.pages,3);assert.equal(progress.capture.totalPages,3);
      for(const stage of ['extraction','verification','presentation'] as const)
        assert.deepEqual(progress[stage],{completed:0,total:3});
      assert.equal(progress.remaining.find(item=>item.stage==='Pages to extract')?.count,3);
      assert.equal(progress.automatedComplete,false);
      await suspend(capture.workflow_run_id);
    });
    await t.test('a completed crawl exposes its known workload before extraction starts',async()=>{
      const web=randomUUID();
      await pool.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Captured climbing website',$2,$2)",
        [web,'https://example.test/'+web]);
      const check=(await pool.query("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES($1,'initial') RETURNING *",[web])).rows[0];
      ownedRuns.push(check.workflow_run_id);
      const workspace={sourceId:web,documentId:null,runId:null,subjects:[]} as unknown as FactWorkspace;
      await pool.query(`INSERT INTO web_capture_checkpoints(check_id,settings_sha256,checkpoint_json)
        VALUES($1,$2,$3)`,[check.id,web.replaceAll('-','').repeat(2),
        {pages:Array.from({length:27},(_,index)=>({url:`https://example.test/page-${index}`})),
          queue:Array.from({length:94},(_,index)=>`https://example.test/next-${index}`)}]);
      const partial=await workflowSourceProgress(pool,workspace,'web');assert.ok(partial);
      assert.equal(partial.capture.pages,27);
      assert.equal(partial.capture.discoveredPages,121);
      assert.equal(partial.capture.totalPages,null,'an unfinished crawl is only a lower bound');
      for(const stage of ['extraction','verification','presentation'] as const)
        assert.deepEqual(partial[stage],{completed:0,total:null});
      assert.equal(partial.automatedComplete,false);
      const capture=await WorkflowClaim.acquire(pool,'rockingest-capture','foreground','capture.web',check.workflow_task_id);
      assert.ok(capture);
      try{await workflowOutput(pool,capture,async client=>{
        await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,status,manifest_sha256,
          manifest_storage_path,page_count,captured_at) VALUES($1,$2,'completed',$3,'/qa/snapshot.json',121,now())`,
          [web,check.id,web.replaceAll('-','').repeat(2)]);
        await capture.finish(client,{fixture:'completed crawl before extraction'});
      });}finally{await capture.release();}
      // Retain the old checkpoint deliberately: the immutable result wins.
      const captured=await workflowSourceProgress(pool,workspace,'web');assert.ok(captured);
      assert.equal(captured.capture.pages,121);
      assert.equal(captured.capture.totalPages,121);
      assert.equal(captured.capture.discoveredPages,121);
      for(const stage of ['extraction','verification','presentation'] as const)
        assert.deepEqual(captured[stage],{completed:0,total:121});
      assert.equal(captured.remaining.find(item=>item.stage==='Pages to extract')?.count,121);
      assert.equal(captured.automatedComplete,false);
      await suspend(check.workflow_run_id);
    });
    await t.test('unchanged monitoring reuses completed page counts across successive observations',async()=>{
      const web=randomUUID(),document=randomUUID(),page=randomUUID();
      const hash=document.replaceAll('-','').repeat(2);
      await pool.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Unchanged climbing website',$2,$2)",
        [web,'https://example.test/'+web]);
      async function observation(){
        const check=(await pool.query("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES($1,'scheduled') RETURNING *",[web])).rows[0];
        ownedRuns.push(check.workflow_run_id);return check;
      }
      async function finish(runId:string,kind:string){
        const task=(await pool.query('SELECT * FROM workflow_tasks WHERE run_id=$1 AND kind=$2',[runId,kind])).rows[0];
        assert.ok(task);
        const claim=await WorkflowClaim.acquire(pool,task.executor,task.service_class,kind,task.id);assert.ok(claim);
        try{await workflowOutput(pool,claim,async client=>{
          if(kind==='capture.web')await client.query("UPDATE web_source_checks SET status='completed',completed_at=now() WHERE workflow_run_id=$1",[runId]);
          await claim.finish(client,{fixture:'completed history for source-progress projection'});
        });}
        finally{await claim.release();}
      }
      const original=await observation();
      await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,source_kind)
        VALUES($1,'Climbing website snapshot','application/zip',$2,'/qa/snapshot.zip','web_snapshot')`,[document,hash]);
      await pool.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,source_document_id,status,
        manifest_sha256,manifest_storage_path,page_count,captured_at)
        VALUES($1,$2,$3,'completed',$4,'/qa/snapshot.json',1,now())`,[web,original.id,document,hash]);
      const ingestion=(await pool.query(`INSERT INTO ingestion_runs(source_document_id,workflow_run_id,page_count)
        VALUES($1,$2,1) RETURNING *`,[document,original.workflow_run_id])).rows[0];
      await pool.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
        VALUES($1,$2,$3,1,'Climbing route evidence')`,[page,document,ingestion.id]);
      await finish(original.workflow_run_id,'capture.web');
      const extraction=await WorkflowClaim.acquire(pool,'rockingest-web-extraction',ingestion.service_class,'source.extract',ingestion.workflow_task_id);
      assert.ok(extraction);
      try{
        await extraction.checkpoint(pool,'page:1',{sourcePageId:page});
        await workflowOutput(pool,extraction,async client=>{
          await client.query("UPDATE ingestion_runs SET status='completed',completed_at=now() WHERE id=$1",[ingestion.id]);
          await extraction.finish(client,{fixture:'completed extraction for progress projection'});
        });
      }finally{await extraction.release();}
      // Seed completed display/review history through fenced transitions. Real
      // rendering and provider execution are qualified by the native journeys.
      for(const [kind,executor] of [['page.present','rockingest-evidence'],['page.finalize','rockingest-coordinator']] as const){
        await transition(pool,'enqueue',{runId:original.workflow_run_id,key:kind,kind,executor,serviceClass:'background',
          input:{sourcePageId:page,jobId:randomUUID(),ingestionRunId:ingestion.id}});
        await finish(original.workflow_run_id,kind);
      }
      await transition(pool,'seal',{runId:original.workflow_run_id,evidence:{fixture:'closed crawl'}});
      await finish(original.workflow_run_id,'source.finalize');
      const workspace={sourceId:web,documentId:document,runId:ingestion.id,subjects:[]} as unknown as FactWorkspace;
      const before=await workflowSourceProgress(pool,workspace,'web');assert.ok(before);
      assert.equal(before.automatedComplete,true);assert.deepEqual(before.remaining,[]);
      for(const stage of ['extraction','verification','presentation'] as const)
        assert.deepEqual(before[stage],{completed:1,total:1});
      let previous=original;
      for(let checkNumber=0;checkNumber<2;checkNumber++){
        const next=await observation();
        await pool.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,status,manifest_sha256,
          manifest_storage_path,page_count,captured_at) VALUES($1,$2,'completed',$3,'/qa/unchanged.json',1,now())`,[web,next.id,hash]);
        await transition(pool,'child',{runId:next.workflow_run_id,childId:previous.workflow_run_id});
        await finish(next.workflow_run_id,'capture.web');
        await transition(pool,'seal',{runId:next.workflow_run_id,evidence:{fixture:'unchanged crawl'}});
        await finish(next.workflow_run_id,'source.finalize');
        const progress=await workflowSourceProgress(pool,workspace,'web');assert.ok(progress);
        assert.equal(progress.workflow?.runId,next.workflow_run_id);
        assert.equal(progress.automatedComplete,true);
        for(const stage of ['extraction','verification','presentation'] as const)
          assert.deepEqual(progress[stage],before[stage],'a completed unchanged observation retains its processing evidence');
        assert.deepEqual(progress.remaining,[],'reused completed work must not reappear as outstanding extraction');
        assert.deepEqual(progress.linkedSources,before.linkedSources,'reused observations are not additional linked sources');
        previous=next;
      }
    });
    await t.test('a linked PDF cannot conceal stalled progress in its parent website',async()=>{
      const web=randomUUID();
      await pool.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Isolated hierarchy fixture',$2,$2)",
        [web,'https://example.test/'+web]);
      const run=(await pool.query("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES($1,'initial') RETURNING *",[web])).rows[0];
      ownedRuns.push(run.workflow_run_id);
      await pool.query("UPDATE workflow_tasks SET created_at=now()-interval '20 minutes',last_progress_at=NULL WHERE run_id=$1 AND kind='capture.web'",[run.workflow_run_id]);
      const workspace={sourceId:web,documentId:null,runId:null,subjects:[]} as unknown as FactWorkspace;
      const before=await workflowSourceProgress(pool,workspace,'web');assert.ok(before);
      const childDocument=randomUUID();
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'Linked climbing fixture.pdf','application/pdf',$2,'/qa/child.pdf')",
        [childDocument,childDocument.replaceAll('-','').repeat(2)]);
      const child=(await pool.query('INSERT INTO ingestion_runs(source_document_id,page_count) VALUES($1,1) RETURNING *',[childDocument])).rows[0];
      ownedRuns.push(child.workflow_run_id);
      await transition(pool,'child',{runId:run.workflow_run_id,childId:child.workflow_run_id});
      const childClaim=await WorkflowClaim.acquire(pool,'rockingest-ingestion','foreground','source.extract',child.workflow_task_id);
      assert.ok(childClaim);
      try{
        await childClaim.checkpoint(pool,'page:1',{fixture:'linked source extraction checkpoint'});
        await childClaim.defer(pool,'agent_auth_unavailable','external','external',60);
      }
      finally{await childClaim.release();}
      const parentProgress=await workflowSourceProgress(pool,workspace,'web');assert.ok(parentProgress?.workflow);
      assert.equal(parentProgress.extraction.completed,0,'a linked PDF must not advance its parent website extraction');
      assert.equal(parentProgress.lastProgressAt,before.lastProgressAt,'a linked PDF must not refresh its parent progress clock');
      assert.ok(parentProgress.stageProgress);
      assert.equal(parentProgress.stageProgress.some(stage=>stage.stage==='Extraction checkpoints'),false,
        'child checkpoints must not conceal a stalled parent stage');
      assert.equal(parentProgress.linkedSources.total,1);
      assert.equal(parentProgress.workflow.remainingTasks,4,'child work still contributes to the completion barrier');
      assert.equal(parentProgress.remaining.some(item=>item.stage==='Extraction'),false,
        'the child extraction task must not be reported as unfinished parent extraction');
      assert.deepEqual(parentProgress.remaining.find(item=>item.stage==='Linked files'),{stage:'Linked files',count:1});
      assert.equal(parentProgress.remaining.find(item=>item.stage==='Source completion audit')?.count,1,
        'the child finalizer belongs to the linked-file barrier');
      assert.ok(parentProgress.issues.some(issue=>issue.kind==='external'&&issue.stage==='Linked files'&&
        issue.code==='agent_auth_unavailable'),'a child blocker must remain visible on its parent');
      assert.equal(parentProgress.automatedComplete,false);
      assert.ok(parentProgress.issues.some(issue=>issue.code==='durable_progress_stalled'&&issue.stage==='Capture'),
        'a recent child checkpoint must not suppress its overdue parent capture');
      const parentTask=(await pool.query("SELECT id FROM workflow_tasks WHERE run_id=$1 AND kind='capture.web'",[run.workflow_run_id])).rows[0];
      const parentClaim=await WorkflowClaim.acquire(pool,'rockingest-capture','foreground','capture.web',parentTask.id);
      assert.ok(parentClaim);
      try{await parentClaim.checkpoint(pool,'captured:1',{fixture:'parent capture checkpoint'});
        await parentClaim.defer(pool,'quantum_complete');}
      finally{await parentClaim.release();}
      const advanced=await workflowSourceProgress(pool,workspace,'web');assert.ok(advanced);
      assert.equal(advanced.issues.some(issue=>issue.code==='durable_progress_stalled'),false,
        'committed output in the parent stage resolves its stall warning');
      await suspend(run.workflow_run_id);
    });
    await t.test('review work accepted while its source is paused cannot escape into a runnable repair workflow',async()=>{
      const document=randomUUID();
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'Paused climbing fixture.pdf','application/pdf',$2,'/qa/fixture.pdf')",[document,document.replaceAll('-','').repeat(2)]);
      const run=(await pool.query('INSERT INTO ingestion_runs(source_document_id) VALUES($1) RETURNING *',[document])).rows[0];ownedRuns.push(run.workflow_run_id);
      await pool.query("UPDATE source_cycles SET state='suspended' WHERE id=$1",[run.id]);
      const review=(await pool.query("INSERT INTO codex_jobs(workload,resource_type,resource_id) VALUES('candidate_review','ingestion_run',$1) RETURNING workflow_run_id,workflow_task_id",[run.id])).rows[0];
      assert.equal(review.workflow_run_id,run.workflow_run_id);
      assert.equal((await pool.query('SELECT runnable,blocked_reason FROM workflow_task_progress WHERE id=$1',[review.workflow_task_id])).rows[0].runnable,false);
      assert.equal((await pool.query('SELECT state FROM workflow_runs WHERE id=$1',[review.workflow_run_id])).rows[0].state,'suspended');
      await suspend(run.workflow_run_id);
    });
    await t.test('topo cursor and completion commit together, including rollback after successor registration',async()=>{
      const document=randomUUID();
      await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
        VALUES($1,'Isolated continuation fixture.pdf','application/pdf',$2,'/fixture.pdf','processed')`,[document,document.replaceAll('-','').repeat(2)]);
      const run=(await pool.query(`INSERT INTO ingestion_runs(source_document_id,status,page_count)
        VALUES($1,'queued',1) RETURNING *`,[document])).rows[0];ownedRuns.push(run.workflow_run_id);
      const upstream=await WorkflowClaim.acquire(pool,'rockingest-ingestion','foreground','source.extract',run.workflow_task_id);
      assert.ok(upstream);
      try{await workflowOutput(pool,upstream,async client=>{
        await client.query("UPDATE ingestion_runs SET status='completed' WHERE id=$1",[run.id]);
        await upstream.finish(client,{fixture:'upstream extraction boundary'});
      });}finally{await upstream.release();}
      await pool.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
        VALUES('targeted_repair','ingestion_run',$1,'{"task":"match_topo_labels"}')`,[run.id]);
      const job=await claimCodexJob(pool,'targeted_repair');assert.ok(job?.workflow);
      const continuation={task:'match_topo_labels',afterArtifactId:randomUUID()};
      try{
        await assert.rejects(succeedCodexJob(pool,job,{}, {...continuation,afterArtifactId:'invalid cursor'}),/Invalid bounded/u);
        const originalFinish=job.workflow.finish;
        job.workflow.finish=async()=>{throw new Error('injected failure after successor insert');};
        try{await assert.rejects(succeedCodexJob(pool,job,{artifactCount:25},continuation),/injected failure/u);}
        finally{job.workflow.finish=originalFinish;}
        assert.equal((await pool.query('SELECT count(*)::int AS n FROM codex_jobs WHERE resource_id=$1',[run.id])).rows[0].n,1);
        assert.equal((await pool.query('SELECT state FROM codex_jobs WHERE id=$1',[job.id])).rows[0].state,'running');
        await succeedCodexJob(pool,job,{artifactCount:25},continuation);
        const successor=(await pool.query('SELECT * FROM codex_jobs WHERE resource_id=$1 AND id<>$2',[run.id,job.id])).rows[0];
        assert.equal(successor.workflow_run_id,run.workflow_run_id);assert.deepEqual(successor.input_json,continuation);
        assert.equal((await pool.query('SELECT state FROM workflow_tasks WHERE id=$1',[job.workflow.task.id])).rows[0].state,'completed');
      }finally{await job.workflow.release();await suspend(run.workflow_run_id);}
    });
    await t.test('auth failure defers the same task and retains a classified external blocker',async()=>{
      const item=await fixture(),job=await claimCodexJob(pool,'candidate_review');assert.ok(job?.workflow);
      try{
        await deferCodexJobForAuth(pool,job,new Error('login required'));
        const state=(await pool.query('SELECT state,reason,interruption_class FROM workflow_tasks WHERE id=$1',[job.workflow.task.id])).rows[0];
        assert.deepEqual(state,{state:'external',reason:'codex_auth_unavailable',interruption_class:'external'});
        assert.equal((await pool.query('SELECT count(*)::int AS n FROM codex_jobs WHERE resource_id=$1',[item.campaignId])).rows[0].n,1);
        assert.equal(await peekWorkflow(pool,'rockingest-candidate-review','background'),null);
      }finally{await job.workflow.release();await suspend(item.workflow_run_id);}
    });
    await t.test('empty or missing processing evidence remains an explicit defect',async()=>{
      const id=randomUUID();ownedRuns.push(id);
      await transition(pool,'start',{id,subjectKind:'repair',subjectId:randomUUID(),inputKey:'missing-input',acceptedAt:new Date().toISOString()});
      assert.equal((await pool.query('SELECT remaining_tasks FROM workflow_progress WHERE run_id=$1',[id])).rows[0].remaining_tasks,1);
      assert.equal(await advanceWorkflowOnce(pool),0,'open discovery cannot be finalized');
      await transition(pool,'seal',{runId:id});
      assert.equal(await advanceWorkflowOnce(pool),0);
      const progress=(await pool.query('SELECT state,remaining_tasks,defects FROM workflow_progress WHERE run_id=$1',[id])).rows[0];
      assert.deepEqual(progress,{state:'active',remaining_tasks:1,defects:1});
      await suspend(id);
    });
  }finally{
    for(const id of ownedRuns){
      const state=(await pool.query('SELECT state FROM workflow_runs WHERE id=$1',[id])).rows[0].state;
      if(state==='active'||state==='suspended')await suspend(id);
    }
    await pool.end();await admin.end();
  }
});
