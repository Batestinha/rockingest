import {randomUUID} from 'node:crypto';
import type pg from 'pg';

/** SQL integration input for tests of downstream review rules.
 * Full-stack qualification never calls this helper: its receipts must come
 * from the real worker/provider path. No production readiness policy changes.
 */
export async function reviewedFixture(pool:pg.Pool,run:string){
  if(process.env.TOPO_QA_DISPOSABLE!=='1')throw new Error('Disposable test database required');
  await pool.query(`INSERT INTO source_pages(source_document_id,ingestion_run_id,page_number,text_content)
    SELECT source_document_id,id,1,'Isolated climbing source page' FROM ingestion_runs r WHERE r.id=$1
      AND NOT EXISTS(SELECT 1 FROM source_pages WHERE ingestion_run_id=r.id)`,[run]);
  await pool.query(`UPDATE ingestion_runs SET page_count=(SELECT count(*) FROM source_pages WHERE ingestion_run_id=$1),
    next_page_number=(SELECT max(page_number)+1 FROM source_pages WHERE ingestion_run_id=$1) WHERE id=$1`,[run]);
  for(const page of (await pool.query('SELECT * FROM source_pages WHERE ingestion_run_id=$1 AND NOT rockingest_page_review_complete(id)',[run])).rows){
    const job=randomUUID(),review=randomUUID();
    await pool.query(`INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at)
      VALUES($1,'runtime_review','source_page',$2,'running',jsonb_build_object('ingestionRunId',$3::text,
        'reviewInputSha256',rockingest_review_input_sha256($2)),now())`,[job,page.id,run]);
    await pool.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,
      provider,prompt_version,deterministic_parser_version,status,summary_json)
      VALUES($1,$2,$3,$4,'codex-local','isolated-sql-fixture','fixture-v1','pending','{"passRecommendation":"pass"}')`,
      [review,run,page.source_document_id,page.id]);
    await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
      VALUES($1,$2,'llm_runtime_review','codex-local',jsonb_build_object('reviewId',$3::text,'result','{"passRecommendation":"pass"}'::jsonb))`,[run,page.id,review]);
    await pool.query(`INSERT INTO runtime_review_completion_receipts(job_id,review_id,source_document_id,
      ingestion_run_id,source_page_id,parser_version,validator_version,input_sha256,context_sha256,result_sha256)
      SELECT $1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,'fixture-v1','ai-extraction-review-v2',rockingest_review_input_sha256($5),repeat('b',64),
        encode(sha256(convert_to((payload->'result')::text,'UTF8')),'hex') FROM extraction_artifacts WHERE payload->>'reviewId'=($2::uuid)::text`,
      [job,review,page.source_document_id,run,page.id]);
    await pool.query("UPDATE codex_jobs SET state='succeeded',finished_at=now() WHERE id=$1",[job]);
  }
}
