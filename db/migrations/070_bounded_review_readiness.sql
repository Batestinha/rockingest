-- A boolean prerequisite does not need the full review-completion report and
-- its receipt-set digest. Preserve every completion condition, but stop at the
-- first incomplete page and avoid computing the same evidence hashes twice.
CREATE OR REPLACE FUNCTION rockingest_page_adjudications_complete(run_id uuid)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE expected_pages integer; page_total bigint; first_page integer; last_page integer;
BEGIN
  SELECT page_count INTO expected_pages FROM ingestion_runs
    WHERE id=run_id AND status='completed' AND page_count>0;
  IF NOT FOUND THEN RETURN false; END IF;
  SELECT count(*),min(page_number),max(page_number)
    INTO page_total,first_page,last_page FROM source_pages WHERE ingestion_run_id=run_id;
  IF page_total<>expected_pages OR first_page IS DISTINCT FROM 1
    OR last_page IS DISTINCT FROM expected_pages THEN RETURN false; END IF;
  IF EXISTS(SELECT 1 FROM source_pages p WHERE p.ingestion_run_id=run_id
    AND NOT rockingest_page_review_complete(p.id)) THEN RETURN false; END IF;
  RETURN NOT EXISTS (SELECT 1 FROM extraction_artifacts a,
    LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(a.payload->'regions')='array'
      THEN a.payload->'regions' ELSE '[]'::jsonb END) region
    WHERE a.ingestion_run_id=run_id AND a.artifact_type='ocr_region_set_v2'
      AND NOT EXISTS (SELECT 1 FROM ocr_adjudications o
        WHERE o.ingestion_run_id=run_id AND o.source_page_id=a.source_page_id
          AND o.region_id=region->>'regionId' AND o.action<>'retry_with_recipe'
          AND o.sequence=(SELECT max(last_o.sequence) FROM ocr_adjudications last_o
            WHERE last_o.ingestion_run_id=run_id AND last_o.source_page_id=o.source_page_id
              AND last_o.region_id=o.region_id)));
END $$;

-- The daily recovery branch only concerns old failed jobs. Materialize that
-- cheap selection before evaluating per-page receipt/evidence completeness;
-- queued and successful jobs cannot enter this branch.
CREATE OR REPLACE FUNCTION rockingest_review_recovery_candidates() RETURNS TABLE(
  page_id uuid,previous_job_id uuid,input_json jsonb,available_at timestamptz,error_code text
) LANGUAGE sql STABLE AS $$
  WITH burst AS MATERIALIZED(SELECT * FROM rockingest_review_recovery_burst_candidates()),
  daily AS MATERIALIZED(
    SELECT p.id AS page_id,p.ingestion_run_id,p.source_document_id,
      j.id AS job_id,j.input_json,j.last_error_code
    FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id
    JOIN LATERAL(SELECT * FROM codex_jobs j WHERE j.workload='runtime_review'
      AND j.resource_type='source_page' AND j.resource_id=p.id
      ORDER BY j.created_at DESC,j.id DESC LIMIT 1) j ON true
    WHERE j.state='failed' AND j.finished_at<=now()-interval '24 hours'
      AND r.status IN('queued','processing','completed') AND p.page_number<r.next_page_number
      AND p.image_storage_path IS NOT NULL AND rockingest_automation_allowed()
      AND rockingest_cycle_allowed(r.id))
  SELECT * FROM burst
  UNION ALL
  SELECT d.page_id,d.job_id,d.input_json-'reviewModelCallInFlight'||jsonb_build_object(
    'ingestionRunId',d.ingestion_run_id,'sourceDocumentId',d.source_document_id,'retryOfJobId',d.job_id,
    'reviewRecoveryPolicy','ai-extraction-review-v2','automaticOutputRetry',0,'automaticTimeoutRetry',0,
    'reviewModelCalls',0,'recoveryAfterCooldown',true),now(),d.last_error_code
  FROM daily d WHERE NOT rockingest_page_review_complete(d.page_id)
    AND NOT EXISTS(SELECT 1 FROM burst WHERE burst.page_id=d.page_id)
$$;
