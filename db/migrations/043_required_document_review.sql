-- Required document review excludes independent parser improvement jobs.
CREATE OR REPLACE FUNCTION advance_document_review_epoch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE row_value jsonb; ids uuid[]; document_id uuid;
BEGIN
  row_value := CASE WHEN TG_OP='DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
  IF TG_TABLE_NAME='source_documents' THEN ids:=ARRAY[(row_value->>'id')::uuid];
  ELSIF row_value ? 'source_document_id' THEN ids:=ARRAY[(row_value->>'source_document_id')::uuid];
  ELSIF row_value ? 'source_document_ids' THEN
    SELECT array_agg(value::uuid) INTO ids FROM jsonb_array_elements_text(row_value->'source_document_ids');
  ELSIF TG_TABLE_NAME='codex_candidate_decision_proposals' THEN
    SELECT ARRAY[source_document_id] INTO ids FROM candidate_entities WHERE id=(row_value->>'candidate_entity_id')::uuid;
  ELSIF TG_TABLE_NAME='llm_runtime_review_findings' THEN
    SELECT ARRAY[source_document_id] INTO ids FROM llm_runtime_reviews WHERE id=(row_value->>'review_id')::uuid;
  ELSIF TG_TABLE_NAME='ocr_retry_jobs' THEN
    SELECT ARRAY[source_document_id] INTO ids FROM ocr_adjudications WHERE id=(row_value->>'adjudication_id')::uuid;
  ELSIF TG_TABLE_NAME='review_subject_stamps' THEN
    SELECT source_document_ids INTO ids FROM review_subject_revisions
      WHERE subject_id=(row_value->>'subject_id')::uuid ORDER BY revision DESC LIMIT 1;
  ELSIF TG_TABLE_NAME='codex_jobs' AND row_value->>'workload' IN('runtime_review','candidate_review') THEN
    SELECT array_agg(DISTINCT source_document_id) INTO ids FROM ingestion_runs WHERE
      id::text=row_value->'input_json'->>'ingestionRunId' OR
      (row_value->>'resource_type'='ingestion_run' AND id=(row_value->>'resource_id')::uuid) OR
      id IN(SELECT ingestion_run_id FROM source_pages WHERE id=(row_value->>'resource_id')::uuid) OR
      id IN(SELECT ingestion_run_id FROM candidate_entities WHERE id=(row_value->>'resource_id')::uuid);
  END IF;
  FOR document_id IN SELECT DISTINCT unnest(ids) ORDER BY 1 LOOP
    IF document_id IS NOT NULL THEN
      INSERT INTO document_review_epochs(source_document_id,epoch) VALUES(document_id,1)
        ON CONFLICT(source_document_id) DO UPDATE SET epoch=document_review_epochs.epoch+1;
    END IF;
  END LOOP;
  RETURN NULL;
END $$;

CREATE FUNCTION rockingest_document_prerequisites(run_id uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
  WITH jobs AS(
    SELECT j.* FROM codex_jobs j WHERE j.workload IN('runtime_review','candidate_review') AND
      (j.input_json->>'ingestionRunId'=run_id::text OR j.resource_id=run_id OR
       j.resource_id IN(SELECT id FROM source_pages WHERE ingestion_run_id=run_id) OR
       j.resource_id IN(SELECT id FROM candidate_entities WHERE ingestion_run_id=run_id))
  ), latest AS(
    SELECT DISTINCT ON(workload,resource_type,resource_id) * FROM jobs
    ORDER BY workload,resource_type,resource_id,created_at DESC,id DESC
  )
  SELECT jsonb_build_object(
    'ocr',(SELECT count(*) FROM ocr_retry_jobs j JOIN ocr_adjudications a ON a.id=j.adjudication_id
      WHERE a.ingestion_run_id=run_id AND j.state IN('queued','running')),
    'review',(SELECT count(*) FROM jobs WHERE state IN('queued','running','rate_limited')),
    'reviewFailed',(SELECT count(*) FROM latest WHERE state IN('failed','cancelled')),
    'adjudicated',rockingest_page_adjudications_complete(run_id))
$$;
