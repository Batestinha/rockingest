import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';

const url=process.env.AI_EXTRACTION_REVIEW_TEST_DATABASE_URL;
test('native review receipts, missing work, recovery budgets and source changes', {skip:!url}, async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_ai_review_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const client=new pg.Client({connectionString:url});await client.connect();
  await client.query('BEGIN');
  try {
    const document=randomUUID(),run=randomUUID(),page=randomUUID();
    await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'Synthetic AI gate.pdf','application/pdf',$2,'/isolated/source.pdf')`,[document,'a'.repeat(64)]);
    await client.query(`INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number)
      VALUES($1,$2,'completed',1,2)`,[run,document]);
    await client.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,text_content)
      VALUES($1,$2,$3,1,'/isolated/page.png','1 unnamed 6a')`,[page,document,run]);
    const complete=async()=> (await client.query('SELECT rockingest_review_completion($1) AS value',[run])).rows[0].value;
    const eligible=async()=> (await client.query('SELECT * FROM rockingest_review_recovery_candidates() WHERE page_id=$1',[page])).rows;
    assert.equal((await complete()).complete,false,'A missing job is not a completed review');
    assert.equal((await eligible()).length,1,'Missing required work is recovered automatically');
    const job=randomUUID(),review=randomUUID();
    await client.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at)
      VALUES($1,'runtime_review','source_page',$2,'running',$3::jsonb,now())`,[job,page,JSON.stringify({ingestionRunId:run,reviewInputSha256:(await client.query("SELECT rockingest_review_input_sha256($1) AS hash",[page])).rows[0].hash})]);
    await client.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,
      provider,prompt_version,deterministic_parser_version,status,summary_json)
      VALUES($1,$2,$3,$4,'codex-local','review-fixture','fixture-v1','pending','{"passRecommendation":"fail"}')`,
      [review,run,document,page]);
    await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
      VALUES($1,$2,'llm_runtime_review','codex-local',$3::jsonb)`,[run,page,JSON.stringify({reviewId:review,result:{passRecommendation:'fail'}})]);
    // A valid negative assessment can unlock repair work, but cannot fabricate
    // a successful technical receipt or force human acceptance of its findings.
    await client.query(`INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,
      ingestion_run_id,source_page_id,parser_version,validator_version,input_sha256,context_sha256,result_sha256)
      SELECT $1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,'fixture-v1','ai-extraction-review-v2',rockingest_review_input_sha256($5),$6,
        encode(sha256(convert_to((payload->'result')::text,'UTF8')),'hex')
      FROM extraction_artifacts WHERE payload->>'reviewId'=($2::uuid)::text`,[job,review,document,run,page,'b'.repeat(64)]);
    assert.equal((await complete()).complete,false,'A running job does not unlock completion');
    await client.query("UPDATE codex_jobs SET state='succeeded',finished_at=now() WHERE id=$1",[job]);
    assert.equal((await complete()).complete,true);
    assert.equal((await client.query('SELECT rockingest_page_adjudications_complete($1) AS ready',[run])).rows[0].ready,true);
    await client.query('SAVEPOINT changed_candidates');
    await client.query(`INSERT INTO candidate_entities(ingestion_run_id,source_document_id,source_page_id,entity_type,raw_payload)
      VALUES($1,$2,$3,'area','{"entityType":"area","name":{"value":"Changed evidence"}}')`,[run,document,page]);
    assert.equal((await complete()).complete,false,'Changed parser evidence invalidates a retained receipt');
    assert.equal((await eligible()).length,1);
    await client.query('ROLLBACK TO SAVEPOINT changed_candidates');
    const digest=(await complete()).receiptSetSha256;
    assert.match(digest,/^[a-f0-9]{64}$/u);
    await client.query('SAVEPOINT immutable_receipt');
    await assert.rejects(client.query('DELETE FROM runtime_review_completion_receipts WHERE job_id=$1',[job]));
    await client.query('ROLLBACK TO SAVEPOINT immutable_receipt');
    const failure=randomUUID();
    await client.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,last_error_code,input_json,finished_at,created_at)
      VALUES($1,'runtime_review','source_page',$2,'failed','codex_invalid_output',$3::jsonb,now(),now()+interval '1 second')`,
      [failure,page,JSON.stringify({ingestionRunId:run,reviewRecoveryPolicy:'ai-extraction-review-v2',automaticOutputRetry:1,
        reviewInputSha256:(await client.query('SELECT rockingest_review_input_sha256($1) AS hash',[page])).rows[0].hash})]);
    assert.equal((await complete()).complete,false,'A later failure invalidates current completion');
    assert.equal((await eligible())[0].input_json.automaticOutputRetry,2);
    await client.query(`UPDATE codex_jobs SET input_json=input_json||'{"automaticOutputRetry":2}'::jsonb WHERE id=$1`,[failure]);
    assert.equal((await eligible()).length,0,'The second fresh recovery failure exhausts its budget');
    await client.query(`UPDATE codex_jobs SET input_json=input_json||'{"reviewRecoveryPolicy":"older-policy"}'::jsonb WHERE id=$1`,[failure]);
    assert.equal((await eligible()).length,1,'A released policy can resume the old failure once');
    await client.query(`UPDATE codex_jobs SET last_error_code='agent_timeout',finished_at=now()-interval '2 minutes',
      input_json=input_json||'{"reviewRecoveryPolicy":"ai-extraction-review-v2","automaticOutputRetry":0,"automaticTimeoutRetry":0,"reviewModelCalls":2}'::jsonb
      WHERE id=$1`,[failure]);
    const providerTimeout=(await eligible())[0];
    assert.equal(providerTimeout.error_code,'agent_timeout');
    assert.equal(providerTimeout.input_json.automaticTimeoutRetry,1,'Provider-neutral timeouts enter the bounded timeout recovery burst');
    await client.query(`UPDATE ingestion_runs SET page_count=2 WHERE id=$1`,[run]);
    assert.equal((await complete()).complete,false,'An absent expected page cannot be hidden by receipts');
  } finally {await client.query('ROLLBACK');await client.end();}
});
