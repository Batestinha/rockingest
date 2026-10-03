-- The provider-neutral broker records agent_* failures. Keep the established
-- bounded review-recovery policy independent of the selected provider client.
CREATE OR REPLACE FUNCTION rockingest_review_recovery_burst_candidates() RETURNS TABLE(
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
    'automaticOutputRetry',CASE WHEN state='succeeded' THEN 0
      WHEN state='failed' AND last_error_code NOT IN('codex_timeout','agent_timeout') THEN output_retry+1 ELSE output_retry END,
    'automaticTimeoutRetry',CASE WHEN state='succeeded' THEN 0
      WHEN last_error_code IN('codex_timeout','agent_timeout') THEN timeout_retry+1 ELSE timeout_retry END),
    GREATEST(now(),COALESCE(finished_at,now()) + CASE
      WHEN last_error_code IN('codex_timeout','agent_timeout') THEN (60*(1<<timeout_retry))*interval '1 second'
      WHEN state='failed' THEN (CASE WHEN output_retry=0 THEN 60 ELSE 300 END)*interval '1 second'
      ELSE interval '0 seconds' END),last_error_code
  FROM eligible WHERE (job_id IS NULL OR state='succeeded'
    OR (state='failed' AND last_error_code IN('codex_timeout','agent_timeout') AND timeout_retry<3)
    OR (state='failed' AND last_error_code IN(
      'codex_run_failed','codex_invalid_output','codex_invalid_source_fact','codex_output_limit',
      'agent_execution_failed','agent_invalid_json','agent_invalid_response','agent_incomplete_output',
      'agent_empty_output','agent_schema_mismatch','agent_output_too_large','agent_duplicate_json_key',
      'agent_attempt_lease_lost','agent_refusal')
      AND (input_json->>'reviewRecoveryPolicy' IS DISTINCT FROM 'ai-extraction-review-v2' OR output_retry<2)))
    AND (state='succeeded' OR input_json->>'reviewRecoveryPolicy' IS DISTINCT FROM 'ai-extraction-review-v2'
      OR COALESCE((input_json->>'reviewModelCalls')::int,0)<6)
$$;

REVOKE EXECUTE ON FUNCTION rockingest_review_recovery_burst_candidates() FROM PUBLIC;
