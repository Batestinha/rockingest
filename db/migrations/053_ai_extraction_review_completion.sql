-- A successful process is not proof that its required source review completed.
-- Receipts are issued only by the controller after strict validation and import.
CREATE TABLE runtime_review_completion_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid NOT NULL UNIQUE REFERENCES codex_jobs(id),
  review_id uuid NOT NULL UNIQUE REFERENCES llm_runtime_reviews(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  parser_version text NOT NULL,
  validator_version text NOT NULL CHECK(validator_version='ai-extraction-review-v2'),
  input_sha256 text NOT NULL CHECK(input_sha256 ~ '^[a-f0-9]{64}$'),
  context_sha256 text NOT NULL CHECK(context_sha256 ~ '^[a-f0-9]{64}$'),
  result_sha256 text NOT NULL CHECK(result_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX runtime_review_receipt_page ON runtime_review_completion_receipts(source_page_id,created_at DESC);
CREATE TRIGGER immutable_runtime_review_receipt BEFORE UPDATE OR DELETE ON runtime_review_completion_receipts
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
CREATE TRIGGER runtime_review_receipt_epoch AFTER INSERT ON runtime_review_completion_receipts
  FOR EACH ROW EXECUTE FUNCTION advance_document_review_epoch();

-- Hash bounded database evidence, not the complete multi-gigabyte archive on
-- every slice. Immutable archive admission and page staging verify file bytes.
CREATE FUNCTION rockingest_review_input_sha256(page_id uuid) RETURNS text LANGUAGE sql STABLE AS $$
  SELECT encode(sha256(convert_to(jsonb_build_object(
    'page',jsonb_build_object('id',p.id,'run',p.ingestion_run_id,'document',p.source_document_id,
      'number',p.page_number,'text',p.text_content,'artifact',p.artifact,'image',p.image_storage_path),
    'ocrEvidence',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',a.id,'type',a.artifact_type,'payload',a.payload) ORDER BY a.created_at,a.id)
      FROM extraction_artifacts a WHERE a.source_page_id=p.id AND a.ingestion_run_id=p.ingestion_run_id
        AND a.artifact_type IN('ocr_adjudicated_page_v1','ocr_region_set_v2')),'[]'::jsonb),
    'candidates',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',c.id,'type',c.entity_type,
      'name',c.display_name,'raw',c.raw_payload,'normalized',c.normalized_payload,
      'citations',c.source_citations) ORDER BY c.id) FROM candidate_entities c
      WHERE c.source_page_id=p.id AND c.ingestion_run_id=p.ingestion_run_id),'[]'::jsonb)
  )::text,'UTF8')),'hex') FROM source_pages p WHERE p.id=page_id
$$;

CREATE FUNCTION validate_runtime_review_completion_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM codex_jobs j JOIN source_pages p ON p.id=j.resource_id
    JOIN llm_runtime_reviews rr ON rr.id=NEW.review_id
    JOIN extraction_artifacts a ON a.source_page_id=p.id AND a.ingestion_run_id=p.ingestion_run_id
      AND a.artifact_type='llm_runtime_review' AND a.payload->>'reviewId'=rr.id::text
    WHERE j.id=NEW.job_id AND j.workload='runtime_review' AND j.resource_type='source_page'
      AND j.state='running' AND p.id=NEW.source_page_id
      AND p.source_document_id=NEW.source_document_id AND p.ingestion_run_id=NEW.ingestion_run_id
      AND rr.source_page_id=p.id AND rr.source_document_id=p.source_document_id
      AND rr.ingestion_run_id=p.ingestion_run_id AND rr.provider='codex-local'
      AND rr.deterministic_parser_version=NEW.parser_version AND rr.status IN('pending','reviewed')
      AND NOT(rr.summary_json ? 'importState')
      AND NEW.input_sha256=j.input_json->>'reviewInputSha256'
      AND NEW.result_sha256=encode(sha256(convert_to((a.payload->'result')::text,'UTF8')),'hex')) THEN
    RAISE EXCEPTION 'Review completion receipt is not bound to a complete native review';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER validate_runtime_review_receipt BEFORE INSERT ON runtime_review_completion_receipts
  FOR EACH ROW EXECUTE FUNCTION validate_runtime_review_completion_receipt();

CREATE FUNCTION rockingest_page_review_complete(page_id uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM source_pages p
    JOIN LATERAL (SELECT * FROM codex_jobs j WHERE j.workload='runtime_review'
      AND j.resource_type='source_page' AND j.resource_id=p.id ORDER BY j.created_at DESC,j.id DESC LIMIT 1) j ON true
    JOIN LATERAL (SELECT * FROM llm_runtime_reviews rr WHERE rr.source_page_id=p.id
      AND rr.ingestion_run_id=p.ingestion_run_id AND rr.provider='codex-local'
      ORDER BY rr.created_at DESC,rr.id DESC LIMIT 1) rr ON true
    JOIN runtime_review_completion_receipts receipt ON receipt.job_id=j.id AND receipt.review_id=rr.id
    WHERE p.id=page_id AND j.state='succeeded' AND rr.status IN('pending','reviewed')
      AND NOT(rr.summary_json ? 'importState') AND receipt.input_sha256=rockingest_review_input_sha256(p.id))
$$;

CREATE FUNCTION rockingest_review_completion(run_id uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
  WITH pages AS(SELECT p.*,rockingest_page_review_complete(p.id) AS complete
    FROM source_pages p WHERE p.ingestion_run_id=run_id), totals AS(
    SELECT count(*) AS total,count(*) FILTER(WHERE complete) AS reviewed,
      min(page_number) AS first,max(page_number) AS last FROM pages)
  SELECT jsonb_build_object('expected',r.page_count,'pages',t.total,'reviewed',t.reviewed,
    'missing',t.total-t.reviewed,'complete',r.status='completed' AND r.page_count IS NOT NULL
      AND r.page_count>0 AND t.total=r.page_count AND t.first=1 AND t.last=r.page_count AND t.reviewed=t.total,
    'receiptSetSha256',encode(sha256(convert_to(COALESCE((SELECT jsonb_agg(
      jsonb_build_object('page',p.id,'receipt',receipt.id,'input',receipt.input_sha256,'result',receipt.result_sha256)
      ORDER BY p.page_number)::text FROM pages p
      JOIN runtime_review_completion_receipts receipt ON receipt.source_page_id=p.id
      JOIN codex_jobs j ON j.id=receipt.job_id AND j.state='succeeded'
      WHERE p.complete AND j.id=(SELECT id FROM codex_jobs last_j WHERE last_j.workload='runtime_review'
        AND last_j.resource_type='source_page' AND last_j.resource_id=p.id
        ORDER BY last_j.created_at DESC,last_j.id DESC LIMIT 1)),'[]'),'UTF8')),'hex'))
  FROM ingestion_runs r CROSS JOIN totals t WHERE r.id=run_id
$$;

-- A valid negative verdict completes the technical review. Candidate repair
-- must remain runnable; human approval still requires resolving its findings.
CREATE OR REPLACE FUNCTION rockingest_page_adjudications_complete(run_id uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT COALESCE((rockingest_review_completion(run_id)->>'complete')::boolean,false)
    AND NOT EXISTS (SELECT 1 FROM extraction_artifacts a,
      LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(a.payload->'regions')='array'
        THEN a.payload->'regions' ELSE '[]'::jsonb END) region
      WHERE a.ingestion_run_id=run_id AND a.artifact_type='ocr_region_set_v2'
        AND NOT EXISTS (SELECT 1 FROM ocr_adjudications o
          WHERE o.ingestion_run_id=run_id AND o.source_page_id=a.source_page_id
            AND o.region_id=region->>'regionId' AND o.action<>'retry_with_recipe'
            AND o.sequence=(SELECT max(last_o.sequence) FROM ocr_adjudications last_o
              WHERE last_o.ingestion_run_id=run_id AND last_o.source_page_id=o.source_page_id
                AND last_o.region_id=o.region_id)))
$$;

CREATE OR REPLACE FUNCTION rockingest_document_prerequisites(run_id uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
  WITH jobs AS(SELECT j.* FROM codex_jobs j WHERE j.workload IN('runtime_review','candidate_review')
    AND (j.input_json->>'ingestionRunId'=run_id::text OR j.resource_id=run_id
      OR j.resource_id IN(SELECT id FROM source_pages WHERE ingestion_run_id=run_id)
      OR j.resource_id IN(SELECT id FROM candidate_entities WHERE ingestion_run_id=run_id))),
  latest AS(SELECT DISTINCT ON(workload,resource_type,resource_id) * FROM jobs
    ORDER BY workload,resource_type,resource_id,created_at DESC,id DESC)
  SELECT jsonb_build_object(
    'ocr',(SELECT count(*) FROM ocr_retry_jobs j JOIN ocr_adjudications a ON a.id=j.adjudication_id
      WHERE a.ingestion_run_id=run_id AND j.state IN('queued','running')),
    'review',(SELECT count(*) FROM latest WHERE state IN('queued','running','rate_limited')),
    'reviewFailed',(SELECT count(*) FROM latest WHERE state IN('failed','cancelled')),
    'adjudicated',rockingest_page_adjudications_complete(run_id),
    'completion',rockingest_review_completion(run_id))
$$;

-- One eligibility policy for the dispatcher, controller and UI. A policy
-- release starts one new bounded recovery series for old technical failures.
CREATE FUNCTION rockingest_review_recovery_candidates() RETURNS TABLE(
  page_id uuid,previous_job_id uuid,input_json jsonb,available_at timestamptz,error_code text
) LANGUAGE sql STABLE AS $$
  WITH eligible AS(SELECT p.id,p.ingestion_run_id,p.source_document_id,j.id AS job_id,j.state,
    j.input_json,j.last_error_code,j.finished_at,
    CASE WHEN j.input_json->>'reviewRecoveryPolicy'='ai-extraction-review-v2'
      AND j.input_json->>'reviewInputSha256'=rockingest_review_input_sha256(p.id)
      AND j.input_json->>'automaticOutputRetry' IN('0','1','2')
      THEN (j.input_json->>'automaticOutputRetry')::int ELSE 0 END AS output_retry,
    CASE WHEN j.input_json->>'reviewRecoveryPolicy'='ai-extraction-review-v2'
      AND j.input_json->>'reviewInputSha256'=rockingest_review_input_sha256(p.id)
      AND j.input_json->>'automaticTimeoutRetry' IN('0','1','2','3')
      THEN (j.input_json->>'automaticTimeoutRetry')::int ELSE 0 END AS timeout_retry
    FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id
    LEFT JOIN LATERAL (SELECT * FROM codex_jobs j WHERE j.workload='runtime_review'
      AND j.resource_type='source_page' AND j.resource_id=p.id
      ORDER BY j.created_at DESC,j.id DESC LIMIT 1) j ON true
    WHERE r.status IN('queued','processing','completed') AND p.page_number<r.next_page_number
      AND p.image_storage_path IS NOT NULL AND rockingest_automation_allowed() AND rockingest_cycle_allowed(r.id)
      AND NOT rockingest_page_review_complete(p.id)
      AND (j.id IS NULL OR j.state IN('failed','cancelled','succeeded')))
  SELECT id,job_id,COALESCE(input_json,'{}'::jsonb)||jsonb_build_object(
    'ingestionRunId',ingestion_run_id,'sourceDocumentId',source_document_id,'retryOfJobId',job_id,
    'reviewRecoveryPolicy','ai-extraction-review-v2',
    'postAdjudicationReview',CASE WHEN state='succeeded' THEN 'true'::jsonb ELSE COALESCE(input_json->'postAdjudicationReview','false'::jsonb) END,
    'reviewModelCalls',CASE WHEN state<>'succeeded' AND input_json->>'reviewRecoveryPolicy'='ai-extraction-review-v2'
      AND input_json->>'reviewInputSha256'=rockingest_review_input_sha256(id)
      THEN COALESCE(input_json->'reviewModelCalls','0'::jsonb) ELSE '0'::jsonb END,
    'automaticOutputRetry',
      CASE WHEN state='succeeded' THEN 0 WHEN state='failed' AND last_error_code<>'codex_timeout' THEN output_retry+1 ELSE output_retry END,
    'automaticTimeoutRetry',CASE WHEN state='succeeded' THEN 0 WHEN last_error_code='codex_timeout' THEN timeout_retry+1 ELSE timeout_retry END),
    GREATEST(now(),COALESCE(finished_at,now()) + CASE
      WHEN last_error_code='codex_timeout' THEN (60*(1<<timeout_retry))*interval '1 second'
      WHEN state='failed' THEN (CASE WHEN output_retry=0 THEN 60 ELSE 300 END)*interval '1 second'
      ELSE interval '0 seconds' END),last_error_code
  FROM eligible WHERE (job_id IS NULL OR state='succeeded'
    OR (state='failed' AND last_error_code='codex_timeout' AND timeout_retry<3)
    OR (state='failed' AND last_error_code IN('codex_run_failed','codex_invalid_output','codex_invalid_source_fact','codex_output_limit')
      AND (input_json->>'reviewRecoveryPolicy' IS DISTINCT FROM 'ai-extraction-review-v2' OR output_retry<2)))
    AND (state='succeeded' OR input_json->>'reviewRecoveryPolicy' IS DISTINCT FROM 'ai-extraction-review-v2'
      OR COALESCE((input_json->>'reviewModelCalls')::int,0)<6)
$$;

REVOKE ALL ON runtime_review_completion_receipts FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION rockingest_review_input_sha256(uuid),rockingest_page_review_complete(uuid),
  rockingest_review_completion(uuid),rockingest_review_recovery_candidates(),
  validate_runtime_review_completion_receipt() FROM PUBLIC;
