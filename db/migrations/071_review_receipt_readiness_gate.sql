-- Check receipt presence before hashing a document's completed pages. A
-- document with any unfinished latest review is already ineligible; its
-- evidence digest cannot change that decision. Completed documents still
-- validate every current page hash and OCR-region decision.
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
    AND NOT EXISTS(SELECT 1
      FROM LATERAL (SELECT * FROM codex_jobs j WHERE j.workload='runtime_review'
        AND j.resource_type='source_page' AND j.resource_id=p.id
        ORDER BY j.created_at DESC,j.id DESC LIMIT 1) j
      JOIN LATERAL (SELECT * FROM llm_runtime_reviews rr WHERE rr.source_page_id=p.id
        AND rr.ingestion_run_id=p.ingestion_run_id
        ORDER BY rr.created_at DESC,rr.id DESC LIMIT 1) rr ON true
      JOIN runtime_review_completion_receipts receipt ON receipt.job_id=j.id AND receipt.review_id=rr.id
      WHERE j.state='succeeded' AND rr.status IN('pending','reviewed')
        AND NOT(rr.summary_json ? 'importState'))) THEN RETURN false; END IF;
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
