import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {mkdir,writeFile,rm} from 'node:fs/promises';
import test from 'node:test';
import pg from 'pg';
import {boundFactWorkspace,recordFactDecisions} from './factWorkspace.js';
import {approvedFactPayloads,approvedDeliveryProof,sealApprovedDeliveries} from './approvedDelivery.js';
import {evidenceHash} from './evidenceReviewStore.js';
import type {TopomareBrowserUpstream,TopomareBrowserRequestContext} from './topomareBrowser.js';
import {processingSettings} from './processingSettings.js';
import {sourceOverview} from './routes/facts.js';
import {repairFactFeedback} from './factFeedbackRepair.js';
import {adoptLegacyFactFeedbackOnce} from './adoptFactFeedback.js';
import {sourceDetail} from './routes/sourceQueue.js';

const url=process.env.UNATTENDED_FACTS_TEST_DATABASE_URL;
test('native fact review, immutable approval and unattended recovery in isolated PostgreSQL',{skip:!url},async t=>{
  assert.equal(new URL(url!).pathname,'/rockingest_unattended_final');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const pool=new pg.Pool({connectionString:url}),client=await pool.connect();
  const directory=`${process.env.STORAGE_DIR}/fact-test-${randomUUID()}`,image=`${directory}/page.png`;
  await mkdir(directory,{recursive:true});
  await writeFile(image,Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aE1cAAAAASUVORK5CYII=','base64'));
  await client.query('BEGIN');
  try{
    const document=randomUUID(),run=randomUUID(),page=randomUUID(),candidate=randomUUID(),actor=randomUUID();
    await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
      VALUES($1,'Isolated fact fixture.pdf','application/pdf',$2,'/isolated/source.pdf','processed')`,[document,evidenceHash({document})]);
    await client.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number)
      VALUES($1,$2,'completed',1,2)`,[run,document]);
    await client.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,text_content)
      VALUES($1,$2,$3,1,$4,'7 Atlantic 6b EXPO!')`,[page,document,run,image]);
    await client.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,source_page_id,entity_type,
      raw_payload,source_citations,confidence) VALUES($1,$2,$3,$4,'sport_route',$5::jsonb,$6::jsonb,.99)`,
      [candidate,run,document,page,JSON.stringify({name:{value:'Atlantic'},sourceLabel:{value:7},sectorName:{value:'Sea cliff'},grade:{value:'6b'}}),
        JSON.stringify([{pageId:page,sourceText:'7 Atlantic 6b EXPO!',locator:{printedLabel:7}}])]);
    await client.query(`INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,
      proposed_decision_json,rationale) VALUES($1,'proposed','approved','approved','{"decision":"approved"}','Isolated extraction fixture')`,[candidate]);
    const job=randomUUID(),review=randomUUID();
    const input=(await client.query('SELECT rockingest_review_input_sha256($1) AS hash',[page])).rows[0].hash;
    await client.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at)
      VALUES($1,'runtime_review','source_page',$2,'running',$3::jsonb,now())`,[job,page,JSON.stringify({ingestionRunId:run,reviewInputSha256:input})]);
    await client.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,
      prompt_version,deterministic_parser_version,status,summary_json)
      VALUES($1,$2,$3,$4,'google','isolated-fixture','fixture-v1','pending','{"passRecommendation":"pass"}')`,[review,run,document,page]);
    await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
      VALUES($1,$2,'llm_runtime_review','google',$3::jsonb)`,[run,page,JSON.stringify({reviewId:review,result:{passRecommendation:'pass'}})]);
    await client.query(`INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,ingestion_run_id,
      source_page_id,parser_version,validator_version,input_sha256,context_sha256,result_sha256)
      SELECT $1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,'fixture-v1','ai-extraction-review-v2',rockingest_review_input_sha256($5),$6,
        encode(sha256(convert_to((payload->'result')::text,'UTF8')),'hex') FROM extraction_artifacts WHERE payload->>'reviewId'=($2::uuid)::text`,
      [job,review,document,run,page,'b'.repeat(64)]);
    await client.query("UPDATE codex_jobs SET state='succeeded',finished_at=now() WHERE id=$1",[job]);
    const workspace=await boundFactWorkspace(client,document),subject=workspace.subjects[0]!;
    const grade=subject.facts.find(fact=>fact.field==='grade')!;
    const decision=(fact:typeof grade,kind:'approved'|'corrected'='approved',value?:unknown)=>({subjectKey:subject.key,field:fact.field,
      factSha256:fact.factSha256,evidenceSha256:fact.citation.evidenceSha256,decision:kind,...(kind==='corrected'?{value}:{})});

    await t.test('a native review from another provider exposes coherent facts without a manual processing step',()=>{
      assert.equal(workspace.status,'ready_for_review');assert.equal(grade.ready,true);
      assert.equal(grade.citation.sourceDocumentId,document);assert.equal(grade.uncertain,false);
    });
    await t.test('display orientation retains fact and approval bindings and native review hashes',async()=>{
      const presentation={version:'review-page-presentation-v1',rotation:90,textHeight:10,regions:[]};
      const presentationJob=(await client.query(`INSERT INTO source_page_presentation_jobs(source_page_id,source_sha256,recipe_version)
        VALUES($1,$2,'review-page-presentation-v1') RETURNING id`,[page,evidenceHash({document})])).rows[0].id;
      const artifact=(await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
        VALUES($1,$2,'review-page-presentation-v1','page-presentation',$3::jsonb) RETURNING id`,[run,page,JSON.stringify({jobId:presentationJob,sourceSha256:evidenceHash({document}),presentation})])).rows[0].id;
      await client.query("UPDATE source_page_presentation_jobs SET state='succeeded',artifact_id=$2,completed_at=now() WHERE id=$1",[presentationJob,artifact]);
      const presented=await boundFactWorkspace(client,document);
      assert.deepEqual(presented.pages[0]?.presentation,presentation);
      assert.equal(presented.reviewRevision,workspace.reviewRevision);
      assert.deepEqual(presented.subjects,workspace.subjects);
      assert.equal((await client.query('SELECT rockingest_review_input_sha256($1) AS hash',[page])).rows[0].hash,input);
    });
    await t.test('stale source or fact bindings cannot create a human approval',async()=>{
      await assert.rejects(recordFactDecisions(client,document,{requestId:randomUUID(),runId:randomUUID(),decisions:[decision(grade)]},actor),
        {code:'stale_fact_review'});
      await assert.rejects(recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,
        decisions:[{...decision(grade),factSha256:'f'.repeat(64)}]},actor),{code:'stale_fact_review'});
      assert.equal((await client.query('SELECT count(*)::int AS count FROM fact_decisions WHERE source_document_id=$1',[document])).rows[0].count,0);
    });
    await t.test('optional rejection feedback creates one durable job and verified corrections need a fresh human approval',async()=>{
      await client.query('SAVEPOINT feedback_roundtrip');
      const name=subject.facts.find(fact=>fact.field==='name')!;
      const response=await recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,
        feedback:{prompt:'',reviewRevision:workspace.reviewRevision,mentions:[]},
        decisions:[{...decision(grade),decision:'rejected'}]},actor);
      assert.ok(response.feedbackId);
      const batch=(await client.query('SELECT * FROM fact_feedback_batches WHERE id=$1',[response.feedbackId])).rows[0];
      assert.equal(batch.prompt,'');assert.equal(batch.reviewer_user_id,actor);assert.equal(batch.targets.length,1);
      const repairJob=(await client.query("SELECT * FROM codex_jobs WHERE resource_type='fact_feedback' AND resource_id=$1",[batch.id])).rows[0];
      assert.equal(repairJob.input_json.task,'repair_fact_feedback');
      assert.equal((await boundFactWorkspace(client,document)).subjects[0]!.facts.find(fact=>fact.field==='grade')!.decision,'rejected');
      assert.equal((await boundFactWorkspace(client,document)).subjects[0]!.facts.find(fact=>fact.field==='name')!.factSha256,name.factSha256);
      const connection=randomUUID();
      await client.query("INSERT INTO agent_connections(id,name,provider,access_type) VALUES($1,'Isolated feedback fixture','google','api')",[connection]);
      const calls:string[]=[];
      const isolatedPool={query:client.query.bind(client),connect:async()=>({release:()=>{},query:(sql:string,args?:unknown[])=>client.query(
        sql==='BEGIN'?'SAVEPOINT repair_apply':sql==='COMMIT'?'RELEASE SAVEPOINT repair_apply':sql==='ROLLBACK'?'ROLLBACK TO SAVEPOINT repair_apply':sql,args)})} as unknown as pg.Pool;
      const invoke=async(input:{task:string;prompt:string})=>{
        assert.match(input.prompt,/optional|proposed/u);const callId=randomUUID();calls.push(input.task);
        const text=JSON.stringify(input.task==='targeted_repair'?{corrections:[{key:grade.key,value:'6c',rationale:'The source grade is 6c.'}],patch:null}:
          {results:[{key:grade.key,supported:true,rationale:'The retained source image establishes 6c.'}]});
        await client.query(`INSERT INTO agent_calls(id,task,job_id,connection_id,model,settings_revision,state,input_sha256,lease_expires_at)
          VALUES($1,$2,$3,$4,'isolated-model',1,'succeeded',$5,now())`,[callId,input.task,repairJob.id,connection,evidenceHash(input)]);
        await client.query('INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES($1,$2)',[callId,evidenceHash(text)]);
        return {text,callId};
      };
      await repairFactFeedback(isolatedPool,batch.id,invoke);
      const repaired=await boundFactWorkspace(client,document),replacement=repaired.subjects[0]!.facts.find(fact=>fact.field==='grade')!;
      assert.deepEqual(calls,['targeted_repair','fact_correction']);
      assert.equal(replacement.value,'6c');assert.equal(replacement.previousValue,'6b');assert.equal(replacement.decision,'pending');
      assert.equal(replacement.approval,null);assert.equal(replacement.ready,true);assert.notEqual(replacement.factSha256,grade.factSha256);
      assert.notEqual(replacement.citation.evidenceSha256,grade.citation.evidenceSha256);
      assert.equal(repaired.feedback?.[0]?.state,'ready_for_review');
      await repairFactFeedback(isolatedPool,batch.id,invoke);assert.equal(calls.length,2,'retry reuses durable completed targets');
      await assert.rejects(recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,decisions:[decision(grade)]},actor),{code:'stale_fact_review'});
      await recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,decisions:[decision(replacement)]},actor);
      assert.equal((await boundFactWorkspace(client,document)).subjects[0]!.facts.find(fact=>fact.field==='grade')!.approval?.actorUserId,actor);
      await client.query('SAVEPOINT immutable_feedback');
      await assert.rejects(client.query("UPDATE fact_feedback_batches SET prompt='rewritten' WHERE id=$1",[batch.id]));
      await client.query('ROLLBACK TO SAVEPOINT immutable_feedback');
      await client.query('SAVEPOINT invalid_target');
      const revision=(await client.query('SELECT * FROM fact_repair_revisions WHERE batch_id=$1',[batch.id])).rows[0];
      await assert.rejects(client.query(`INSERT INTO fact_repair_revisions(batch_id,subject_key,field_name,parent_fact_sha256,value_json,
        supported,rationale,call_id,verification_call_id) VALUES($1,$2,'name',$3,'"forged"',true,'Unselected target',$4,$5)`,
        [batch.id,subject.key,name.factSha256,revision.call_id,revision.verification_call_id]),/outside the human feedback targets/);
      await client.query('ROLLBACK TO SAVEPOINT invalid_target');
      await client.query('ROLLBACK TO SAVEPOINT feedback_roundtrip');
    });
    await t.test('legacy refusal adoption uses actual API privileges and preserves literal prompt history',async()=>{
      await client.query('SAVEPOINT legacy_feedback');
      const detail=await sourceDetail(client,document),sourcePage=detail.pages.find(item=>item.id===page)!;
      const legacy=randomUUID();
      await client.query(`INSERT INTO source_page_decisions(id,cycle_id,source_page_id,evidence_sha256,proposed_output_sha256,
        decision,feedback_prompt,actor_user_id,request_id) VALUES($1,$2,$3,$4,$5,'sent_back','Check the old @999 wording',$6,$7)`,
        [legacy,run,page,sourcePage.evidenceSha256,sourcePage.proposedOutputSha256,actor,randomUUID()]);
      await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
        VALUES('targeted_repair','source_page_decision',$1,'{"task":"diagnose_refusal"}')`,[legacy]);
      const apiPool={connect:async()=>({release:()=>{},query:(sql:string,args?:unknown[])=>client.query(
        sql==='BEGIN'?'SAVEPOINT adopt_legacy':sql==='COMMIT'?'RELEASE SAVEPOINT adopt_legacy':sql==='ROLLBACK'?'ROLLBACK TO SAVEPOINT adopt_legacy':sql,args)})} as unknown as pg.Pool;
      await client.query('SET LOCAL ROLE climbing_api');
      await adoptLegacyFactFeedbackOnce(apiPool);await adoptLegacyFactFeedbackOnce(apiPool);
      await client.query('RESET ROLE');
      const adopted=(await client.query('SELECT * FROM fact_feedback_batches WHERE legacy_decision_id=$1',[legacy])).rows;
      assert.equal(adopted.length,1);assert.equal(adopted[0].prompt,'Check the old @999 wording');
      assert.equal(adopted[0].reviewer_user_id,actor);assert.deepEqual(adopted[0].mentions,[]);assert.ok(adopted[0].targets.length>0);
      assert.equal((await client.query("SELECT count(*)::int AS count FROM codex_jobs WHERE resource_type='fact_feedback' AND resource_id=$1",[adopted[0].id])).rows[0].count,1);
      await client.query('ROLLBACK TO SAVEPOINT legacy_feedback');
    });
    await t.test('real actor decisions are append only, and sealing fails without current Platform authorization',async()=>{
      await client.query('SAVEPOINT approval_unavailable');
      await recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,decisions:[decision(grade)]},actor);
      const upstream={fetch:async()=>new Response('{"error":"unavailable"}',{status:503})} as unknown as TopomareBrowserUpstream;
      await assert.rejects(sealApprovedDeliveries(client,document,actor,upstream,{} as TopomareBrowserRequestContext),
        {code:'delivery_authorization_unavailable'});
      await client.query('ROLLBACK TO SAVEPOINT approval_unavailable');
      assert.equal((await boundFactWorkspace(client,document)).subjects[0]!.facts.find(fact=>fact.field==='grade')!.decision,'pending');
      await recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,decisions:[decision(grade)]},actor);
      const approved=await boundFactWorkspace(client,document),payload=approvedFactPayloads(approved,actor)[0]!;
      assert.equal(payload.facts.length,1);assert.equal(payload.facts[0]!.approval.actorUserId,actor);
      await client.query('SAVEPOINT mutation_denied');
      await assert.rejects(client.query("UPDATE fact_decisions SET reviewer_user_id=$1 WHERE source_document_id=$2",[randomUUID(),document]));
      await client.query('ROLLBACK TO SAVEPOINT mutation_denied');
      const authorization=randomUUID(),sha=evidenceHash(payload);
      await client.query(`INSERT INTO approved_delivery_outbox(source_document_id,ingestion_run_id,approving_user_id,payload_json,
        payload_sha256,authorization_id,idempotency_key,state) VALUES($1,$2,$3,$4::jsonb,$5,$6,$7,'queued')`,
        [document,run,actor,JSON.stringify(payload),sha,authorization,payload.idempotencyKey]);
      // The proof uses the same transaction-bound client, so fixture state is
      // never committed or attributed to a production user.
      const proof=await approvedDeliveryProof({connect:async()=>({...client,query:client.query.bind(client),release:()=>{}})} as never,
        {schemaVersion:1,contract:'rockingest.approval-seal.request.v1',authorizationId:authorization,payloadSha256:sha,idempotencyKey:payload.idempotencyKey});
      assert.equal(proof.approvingUserId,actor);assert.equal(proof.factCount,1);
      assert.equal(proof.sources[0]!.sourceDocumentId,document);
    });
    await t.test('a correction enqueues native verification and remains Processing until its receipt exists',async()=>{
      const current=await boundFactWorkspace(client,document),name=current.subjects[0]!.facts.find(fact=>fact.field==='name')!;
      await recordFactDecisions(client,document,{requestId:randomUUID(),runId:run,decisions:[decision(name,'corrected','Atlantic corrected')]},actor);
      const updated=await boundFactWorkspace(client,document),corrected=updated.subjects[0]!.facts.find(fact=>fact.field==='name')!;
      assert.equal(corrected.value,'Atlantic corrected');assert.equal(corrected.ready,false);assert.equal(corrected.approval,null);
      assert.equal(updated.processing,true);assert.equal(updated.status,'processing','Its coherent section waits for the correction verification.');
      assert.equal((await client.query('SELECT count(*)::int AS count FROM fact_correction_jobs j JOIN fact_decisions d ON d.id=j.decision_id WHERE d.source_document_id=$1',[document])).rows[0].count,1);
    });
    await t.test('an exhausted bounded recovery burst becomes eligible again after its automatic cooldown',async()=>{
      const failed=randomUUID();
      await client.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,last_error_code,input_json,finished_at,created_at)
        VALUES($1,'runtime_review','source_page',$2,'failed','codex_invalid_output',$3::jsonb,now()-interval '25 hours',now()+interval '1 second')`,
        [failed,page,JSON.stringify({ingestionRunId:run,reviewInputSha256:input,reviewRecoveryPolicy:'ai-extraction-review-v2',automaticOutputRetry:2,reviewModelCalls:6})]);
      const retry=(await client.query('SELECT * FROM rockingest_review_recovery_candidates() WHERE page_id=$1',[page])).rows[0];
      assert.ok(retry);assert.equal(retry.input_json.recoveryAfterCooldown,true);assert.equal(retry.input_json.automaticOutputRetry,0);
      assert.equal(retry.input_json.reviewModelCalls,0);
    });
    await t.test('monitored versions preserve actual approvals and require decisions for changes, removals and uncertainty',async()=>{
      const web=randomUUID(),originalActor=randomUUID(),laterActor=randomUUID();let version=0;
      await client.query(`INSERT INTO web_sources(id,display_name,start_url,normalized_url,next_check_at)
        VALUES($1,'Isolated version fixture','https://versions.example.invalid','https://versions.example.invalid',now()+interval '30 days')`,[web]);
      const createVersion=async(fields:Record<string,unknown>,status='completed',confidence=.99)=>{
        // End the prior processing scope explicitly. These fixtures exercise
        // cross-version human approvals, not automatic ingestion completion.
        // Supersession retains every original receipt and approval.
        await client.query(`SELECT rockingest_workflow('supersede',jsonb_build_object('runId',id,
          'reason','isolated_version_fixture')) FROM workflow_runs
          WHERE subject_kind='web_source' AND subject_id=$1 AND state IN('active','suspended')`,[web]);
        const doc=randomUUID(),ingestion=randomUUID(),sourcePage=randomUUID(),entity=randomUUID(),check=randomUUID(),nativeJob=randomUUID(),nativeReview=randomUUID();
        const capturedAt=new Date(Date.UTC(2026,8,1,version++)).toISOString();
        await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status,source_kind)
          VALUES($1,'Isolated web version.zip','application/zip',$2,'/isolated/version.zip','processed','web_snapshot')`,[doc,evidenceHash({doc})]);
        await client.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number)
          VALUES($1,$2,'completed',1,2)`,[ingestion,doc]);
        await client.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,text_content,source_url)
          VALUES($1,$2,$3,1,$4,'Isolated version evidence','https://versions.example.invalid/routes')`,[sourcePage,doc,ingestion,image]);
        await client.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,source_page_id,entity_type,
          raw_payload,source_citations,confidence) VALUES($1,$2,$3,$4,'sport_route',$5::jsonb,$6::jsonb,$7)`,
          [entity,ingestion,doc,sourcePage,JSON.stringify(fields),JSON.stringify([{pageId:sourcePage,sourceText:'Isolated version evidence',locator:{printedLabel:7}}]),confidence]);
        await client.query(`INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,
          proposed_decision_json,rationale) VALUES($1,'proposed','approved','approved','{"decision":"approved"}','Isolated version fixture')`,[entity]);
        const digest=(await client.query('SELECT rockingest_review_input_sha256($1) AS hash',[sourcePage])).rows[0].hash;
        await client.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at)
          VALUES($1,'runtime_review','source_page',$2,'running',$3::jsonb,now())`,[nativeJob,sourcePage,JSON.stringify({ingestionRunId:ingestion,reviewInputSha256:digest})]);
        await client.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,
          prompt_version,deterministic_parser_version,status,summary_json)
          VALUES($1,$2,$3,$4,'anthropic','isolated-fixture','fixture-v1','pending','{"passRecommendation":"pass"}')`,[nativeReview,ingestion,doc,sourcePage]);
        await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
          VALUES($1,$2,'llm_runtime_review','anthropic',$3::jsonb)`,[ingestion,sourcePage,JSON.stringify({reviewId:nativeReview,result:{passRecommendation:'pass'}})]);
        await client.query(`INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,ingestion_run_id,
          source_page_id,parser_version,validator_version,input_sha256,context_sha256,result_sha256)
          SELECT $1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,'fixture-v1','ai-extraction-review-v2',rockingest_review_input_sha256($5),$6,
            encode(sha256(convert_to((payload->'result')::text,'UTF8')),'hex') FROM extraction_artifacts WHERE payload->>'reviewId'=($2::uuid)::text`,
          [nativeJob,nativeReview,doc,ingestion,sourcePage,'c'.repeat(64)]);
        await client.query("UPDATE codex_jobs SET state='succeeded',finished_at=now() WHERE id=$1",[nativeJob]);
        await client.query("INSERT INTO web_source_checks(id,web_source_id,trigger_kind,status) VALUES($1,$2,'scheduled','completed')",[check,web]);
        await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,source_document_id,status,
          manifest_sha256,manifest_storage_path,page_count,captured_at) VALUES($1,$2,$3,$4,$5,'/isolated/manifest.json',1,$6)`,[web,check,doc,status,evidenceHash({doc}),capturedAt]);
        return {doc,ingestion};
      };
      const base={name:'Atlantic',sourceLabel:7,sectorName:'Sea cliff',grade:'6b',length:20};
      const first=await createVersion(base),initial=await boundFactWorkspace(client,web);
      await recordFactDecisions(client,web,{requestId:randomUUID(),runId:first.ingestion,decisions:initial.subjects[0]!.facts.map(fact=>({
        subjectKey:initial.subjects[0]!.key,field:fact.field,factSha256:fact.factSha256,evidenceSha256:fact.citation.evidenceSha256,decision:'approved'}))},originalActor);
      const second=await createVersion({name:'Atlantic',sourceLabel:7,sectorName:'Sea cliff',grade:'6c',note:'New rappel'});
      const current=await boundFactWorkspace(client,web),facts=current.subjects[0]!.facts;
      const name=facts.find(fact=>fact.field==='name')!,changed=facts.find(fact=>fact.field==='grade')!,removed=facts.find(fact=>fact.field==='length')!;
      assert.equal(name.decision,'approved');assert.equal(name.approval!.actorUserId,originalActor);assert.equal(name.approval!.documentId,first.doc);
      assert.equal(changed.decision,'pending');assert.equal(changed.previousValue,'6b');assert.equal(facts.find(fact=>fact.field==='note')!.decision,'pending');
      assert.equal(removed.removed,true);assert.equal(removed.decision,'pending');assert.equal(removed.previousValue,20);assert.equal(removed.citation.sourceDocumentId,first.doc);
      await createVersion({name:'Atlantic',sourceLabel:7,sectorName:'Sea cliff',grade:'6c'},'partial');
      const partial=await boundFactWorkspace(client,web);assert.equal(partial.processing,true);
      assert.ok(partial.subjects.flatMap(subject=>subject.facts).every(fact=>!fact.removed),'Partial scope never creates absence evidence');
      const uncertain=await createVersion({name:'Atlantic',sourceLabel:7,sectorName:'Sea cliff',grade:'6c'},'completed',.5);
      const unsure=await boundFactWorkspace(client,web),unsureFacts=unsure.subjects[0]!.facts;
      assert.equal(unsureFacts.find(fact=>fact.field==='name')!.decision,'pending');assert.equal(unsureFacts.find(fact=>fact.field==='name')!.uncertain,true);
      const laterGrade=unsureFacts.find(fact=>fact.field==='grade')!;
      await recordFactDecisions(client,web,{requestId:randomUUID(),runId:uncertain.ingestion,decisions:[{subjectKey:unsure.subjects[0]!.key,
        field:laterGrade.field,factSha256:laterGrade.factSha256,evidenceSha256:laterGrade.citation.evidenceSha256,decision:'approved'}]},laterActor);
      const historical=await boundFactWorkspace(client,web,second.doc);
      assert.equal(historical.subjects[0]!.facts.find(fact=>fact.field==='grade')!.decision,'pending','A future approval cannot rewrite an older version');
      assert.equal((await processingSettings(client)).sourceDefaults.checkIntervalMinutes,43200);
      const overview=await sourceOverview(client,{q:'Isolated version fixture',limit:30,offset:0});
      assert.equal(overview.items[0]!.sourceId,web);assert.equal(overview.items[0]!.status,'ready_for_review');
    });
  }finally{await client.query('ROLLBACK');client.release();await pool.end();await rm(directory,{recursive:true,force:true});}
});
