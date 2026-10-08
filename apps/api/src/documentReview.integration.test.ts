import {reviewedFixture} from './testing/reviewFixture.js';
import assert from 'node:assert/strict';
import { randomUUID, createHash } from 'node:crypto';
import { after, test } from 'node:test';
import { pool } from './db.js';
import { loadReviewWorkspace, resolveDocumentIssue, stampDocument } from './documentReview.js';

const integration = process.env.ROCKINGEST_DOCUMENT_DB_TEST_REQUIRED === '1' ? test : test.skip;
const actor = { topomareUserId: randomUUID(), displayName: 'Isolated document reviewer' };
after(async () => { await pool.end(); });

async function fixture(names: string[] = []) {
  const id = randomUUID(), run = randomUUID(), page = randomUUID(),workspace=randomUUID();
  await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
    VALUES($1,'Isolated topo.pdf','application/pdf',$2,'/isolated/document.pdf','processed')`,
  [id, createHash('sha256').update(id).digest('hex')]);
  await pool.query('INSERT INTO workspace_documents(id) VALUES($1)',[workspace]);
  await pool.query('INSERT INTO source_versions(workspace_document_id,source_document_id) VALUES($1,$2)',[workspace,id]);
  await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [run,id]);
  await pool.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
    VALUES($1,$2,$3,1,$4)`, [page,id,run,names.join('\n')]);
  const candidates: string[] = [];
  for (const name of names) {
    const candidate = randomUUID();
    const citation = { sourceDocumentId:id,sourcePageId:page,pageNumber:1,sourceText:name };
    await pool.query(`INSERT INTO candidate_entities(id,source_document_id,source_page_id,ingestion_run_id,
      entity_type,display_name,raw_payload,source_citations) VALUES($1,$2,$3,$4,'area',$5,$6::jsonb,$7::jsonb)`,
    [candidate,id,page,run,name,JSON.stringify({entityType:'area',name:{value:name,citation}}),JSON.stringify([citation])]);
    await pool.query(`INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,
      proposed_decision_json,rationale,checked_citations) VALUES($1,'proposed','approved','approved',$2::jsonb,'Source checked',true)`,
    [candidate,JSON.stringify({candidateId:candidate,decision:'approved',rationale:'Source checked',checkedCitations:true,riskClass:'low'})]);
    candidates.push(candidate);
  }
  await reviewedFixture(pool,run);
  return {id,run,page,candidates,workspace};
}

integration('a cleaned successor keeps workspace identity and cannot inherit a historical approval',async()=>{
  const old=await fixture(['Historical source']);
  const before=await loadReviewWorkspace(pool,old.workspace);
  const stamp=await stampDocument(actor,old.workspace,{requestId:randomUUID(),reviewSetSha256:before.reviewSetSha256,outcome:'approved'});
  const next=await fixture(['Cleaned successor']);
  await pool.query(`INSERT INTO source_versions(workspace_document_id,source_document_id,predecessor_id)
    VALUES($1,$2,(SELECT id FROM source_versions WHERE workspace_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1))`,[old.workspace,next.id]);
  const current=await loadReviewWorkspace(pool,old.workspace);
  assert.equal(current.documentId,next.id);assert.equal(current.workspaceDocumentId,old.workspace);assert.equal(current.stamp,null);
  const historical=await loadReviewWorkspace(pool,old.id);
  assert.equal(historical.currentSourceDocumentId,next.id);assert.equal(historical.readiness.ready,false);
  await assert.rejects(stampDocument(actor,old.id,{requestId:randomUUID(),reviewSetSha256:historical.reviewSetSha256,outcome:'approved'}),/successor/);
  assert.equal((await pool.query('SELECT count(*)::int n FROM document_final_stamps WHERE id=$1',[stamp.id])).rows[0].n,1);
});

integration('required review failures block approval while parser improvement stays independent',async()=>{
  const source=await fixture(['Independent repair']);
  const before=await loadReviewWorkspace(pool,source.id);assert.equal(before.readiness.ready,true);
  await pool.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,state,finished_at,last_error_code)
    VALUES('targeted_repair','ingestion_run',$1,'failed',now(),'fixture_failed')`,[source.run]);
  const afterRepair=await loadReviewWorkspace(pool,source.id);
  assert.equal(afterRepair.reviewSetSha256,before.reviewSetSha256);
  assert.equal(afterRepair.readiness.ready,true);
  await pool.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,state,finished_at,last_error_code)
    VALUES('candidate_review','ingestion_run',$1,'failed',now(),'fixture_failed')`,[source.run]);
  const failed=await loadReviewWorkspace(pool,source.id);
  assert.equal(failed.readiness.ready,false);
  assert.ok(failed.readiness.blockers.some((item:string)=>item.includes('AI Extraction Review recovery is exhausted')));
  await assert.rejects(stampDocument(actor,source.id,{requestId:randomUUID(),reviewSetSha256:failed.reviewSetSha256,outcome:'approved'}),/AI Extraction Review recovery is exhausted/);
});

integration('document approval stamps every member once and rejects stale sets without partial approval', async () => {
  const source = await fixture(['São João','Mexilhoeiro']);
  const before = await loadReviewWorkspace(pool,source.id);
  assert.equal(before.readiness.ready,true);
  await assert.rejects(stampDocument(actor,source.id,{requestId:randomUUID(),reviewSetSha256:'0'.repeat(64),outcome:'approved'}), /changed/);
  assert.equal((await pool.query('SELECT count(*)::int n FROM review_decisions WHERE candidate_entity_id=ANY($1)',[source.candidates])).rows[0].n,0);
  const input = { requestId:randomUUID(),reviewSetSha256:before.reviewSetSha256,outcome:'approved' };
  const stamp = await stampDocument(actor,source.id,input);
  assert.equal(stamp.members.length,2);
  assert.deepEqual(await stampDocument(actor,source.id,input),stamp);
  const after = await loadReviewWorkspace(pool,source.id);
  assert.equal(after.stamp?.id,stamp.id);
  assert.equal((await pool.query('SELECT count(*)::int n FROM review_decisions WHERE candidate_entity_id=ANY($1)',[source.candidates])).rows[0].n,2);
  // A new completed extraction becomes current and cannot inherit approval.
  await pool.query("INSERT INTO ingestion_runs(source_document_id,status,created_at) VALUES($1,'completed',now()+interval '1 second')",[source.id]);
  assert.equal((await loadReviewWorkspace(pool,source.id)).stamp,null);
  assert.equal((await pool.query('SELECT count(*)::int n FROM document_final_stamps WHERE id=$1',[stamp.id])).rows[0].n,1);
});

integration('a member failure rolls back earlier member stamps and a reviewed-empty outcome makes no proposals', async () => {
  const source = await fixture(['A','B']);
  const last = [...source.candidates].sort().at(-1)!;
  await pool.query("UPDATE codex_candidate_decision_proposals SET proposed_decision_json=jsonb_set(proposed_decision_json,'{checkedCitations}','false') WHERE candidate_entity_id=$1",[last]);
  const view = await loadReviewWorkspace(pool,source.id);
  await assert.rejects(stampDocument(actor,source.id,{requestId:randomUUID(),reviewSetSha256:view.reviewSetSha256,outcome:'approved'}));
  assert.equal((await pool.query('SELECT count(*)::int n FROM review_decisions WHERE candidate_entity_id=ANY($1)',[source.candidates])).rows[0].n,0);
  const empty = await fixture();
  const emptyView = await loadReviewWorkspace(pool,empty.id);
  const stamp = await stampDocument(actor,empty.id,{requestId:randomUUID(),reviewSetSha256:emptyView.reviewSetSha256,outcome:'reviewed_empty'});
  assert.equal(stamp.outcome,'reviewed_empty');
  assert.equal(stamp.members.length,0);
  assert.equal((await pool.query('SELECT count(*)::int n FROM submission_batches WHERE document_stamp_id=$1',[stamp.id])).rows[0].n,0);
});

integration('revision-bound corrections preserve proposals and become the approved values', async () => {
  const source = await fixture(['São João']);
  await pool.query("UPDATE codex_candidate_decision_proposals SET proposed_decision_json=jsonb_set(proposed_decision_json,'{decision}','\"needs_more_context\"') WHERE candidate_entity_id=$1",[source.candidates[0]]);
  const before = await loadReviewWorkspace(pool,source.id);
  const issue = before.issues[0]!;
  const value = { ...issue.currentValue, name: { ...issue.currentValue.name, value:'São João ?' } };
  await resolveDocumentIssue(actor,source.id,issue.id,{requestId:randomUUID(),reviewSetSha256:before.reviewSetSha256,
    issueSha256:issue.revision,action:'edit_value',value,reason:'The source includes a placeholder'});
  const corrected = await loadReviewWorkspace(pool,source.id);
  await stampDocument(actor,source.id,{requestId:randomUUID(),reviewSetSha256:corrected.reviewSetSha256,outcome:'approved'});
  const decisions = (await pool.query('SELECT edited_payload FROM review_decisions WHERE candidate_entity_id=$1',[source.candidates[0]])).rows;
  assert.equal(decisions[0].edited_payload.name.value,'São João ?');
  assert.equal((await pool.query('SELECT count(*)::int n FROM codex_candidate_decision_proposals WHERE candidate_entity_id=$1',[source.candidates[0]])).rows[0].n,2);
});

integration('submission batches seal every envelope before calls, retain partial successes and retry exact unfinished members', async () => {
  const { default: Fastify } = await import('fastify');
  const { TopomareBrowserError }=await import('./topomareBrowser.js');
  const { registerWorkspaceFacadeHooks,workspaceFacadeRewriteUrl }=await import('./workspaceFacade.js');
  const { registerDocumentWorkflowRoutes }=await import('./routes/documentWorkflow.js');
  const source=await fixture(['Source A','Source B']);
  const view=await loadReviewWorkspace(pool,source.id);
  const stamp=await stampDocument(actor,source.id,{requestId:randomUUID(),reviewSetSha256:view.reviewSetSha256,outcome:'approved'});
  let actorId=randomUUID(),reviewGranted=true;const submittingActor=actorId;
  const calls:Array<{kind:string,id:string,body:unknown,actorId:string}>=[];
  const sealed=new Map<string,unknown>();let failOnce=true;
  const service={
    async seal(id:string,body:unknown,_context:unknown,who:string){
      assert.equal(who,submittingActor);calls.push({kind:'seal',id,body,actorId:who});sealed.set(id,body);
      return {snapshotId:randomUUID(),envelopeSha256:'e'.repeat(64)};
    },
    async submit(id:string,body:unknown,_context:unknown,who:string){
      assert.equal(sealed.size,2,'No proposal may be called before every envelope is durable');
      assert.equal(who,submittingActor);assert.deepEqual(body,sealed.get(id));calls.push({kind:'submit',id,body,actorId:who});
      if(failOnce&&calls.filter(c=>c.kind==='submit').length===2){failOnce=false;throw Object.assign(new Error('Isolated transport loss'),{code:'transport_lost'});}
      return {snapshotId:randomUUID(),centralProposalId:randomUUID(),centralState:'SUBMITTED'};
    }
  };
  const context={host:'review.test',origin:'https://review.test',expectedOrigin:'https://review.test',cookie:'__Host-topomare-session=fixture; __Host-topomare-csrf=fixture',csrf:'fixture',browserAuthorizationPresent:false};
  const authorization={context:()=>context,async requireSession(){return{authenticated:true as const,user:{id:actorId,displayName:'Synthetic submitter'}};},
    async requireViewAuthorization(){return{topomareUserId:actorId} as never;},
    async requireReviewAuthorization(){if(!reviewGranted)throw new TopomareBrowserError('central_rejected','Review grant required',403);return{topomareUserId:actorId} as never;},async requireOperationAuthorization(){return{topomareUserId:actorId} as never;},
    async requireSubmissionAuthorization(){throw new TopomareBrowserError('central_rejected','Legacy submit grant must not authorize',403);},
    async requireConfigurationAuthorization(){return{topomareUserId:actorId} as never;}};
  const app=Fastify({rewriteUrl:workspaceFacadeRewriteUrl});
  await registerWorkspaceFacadeHooks(app,{platform:authorization,database:pool});
  await registerDocumentWorkflowRoutes(app,service as never,service as never,authorization as never);
  const headers={host:context.host,origin:context.origin,cookie:context.cookie,'x-topomare-csrf':'fixture'};
  try {
    const bad=await app.inject({method:'POST',url:'/api/workspace/v1/submission-batches',headers,payload:{requestId:randomUUID(),documentStampId:stamp.id,submittedByUserId:actor.topomareUserId}});
    assert.equal(bad.statusCode,400);assert.equal(calls.length,0);
    reviewGranted=false;
    const forbidden=await app.inject({method:'POST',url:'/api/workspace/v1/submission-batches',headers,payload:{requestId:randomUUID(),documentStampId:stamp.id}});
    assert.equal(forbidden.statusCode,403,forbidden.body);assert.equal(calls.length,0);
    reviewGranted=true;
    const response=await app.inject({method:'POST',url:'/api/workspace/v1/submission-batches',headers,payload:{requestId:randomUUID(),documentStampId:stamp.id}});
    assert.equal(response.statusCode,200,response.body);
    const batch=response.json();assert.equal(batch.attempts.filter((r:any)=>r.state==='succeeded').length,1);
    assert.equal((await pool.query('SELECT count(*)::int n FROM submission_batch_seals WHERE batch_id=$1',[batch.id])).rows[0].n,1);
    actorId=randomUUID();
    const wrong=await app.inject({method:'POST',url:`/api/workspace/v1/submission-batches/${batch.id}/retry`,headers,payload:{}});
    assert.equal(wrong.statusCode,409);assert.equal(calls.length,4);
    actorId=submittingActor;
    // A newer extraction cannot alter or prevent replay of already sealed bytes.
    await pool.query("INSERT INTO ingestion_runs(source_document_id,status,created_at) VALUES($1,'completed',now()+interval '1 second')",[source.id]);
    const retry=await app.inject({method:'POST',url:`/api/workspace/v1/submission-batches/${batch.id}/retry`,headers,payload:{}});
    assert.equal(retry.statusCode,200,retry.body);assert.equal(calls.length,5);
    assert.equal(retry.json().attempts.filter((r:any)=>r.state==='succeeded').length,2);
    const repeat=await app.inject({method:'POST',url:'/api/workspace/v1/submission-batches',headers,payload:{requestId:randomUUID(),documentStampId:stamp.id}});
    assert.equal(repeat.statusCode,200,repeat.body);assert.equal(repeat.json().id,batch.id);assert.equal(calls.length,5);
    const timeline=await app.inject({method:'GET',url:`/api/workspace/v1/documents/${source.id}/timeline`,headers});
    assert.equal(timeline.statusCode,200,timeline.body);
    assert.ok(timeline.json().events.some((e:any)=>e.kind==='submission_succeeded'));
    const inbox=await app.inject({method:'GET',url:'/api/workspace/v1/inbox?bucket=needs_review',headers});
    assert.equal(inbox.statusCode,200,inbox.body);assert.ok(inbox.json().counts.needs_review>0);
  } finally {await app.close();}
});
