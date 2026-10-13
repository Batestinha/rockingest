-- Idempotent domain-job insertion must not leave obligations without jobs.
-- Existing orphan obligations are retained. They may reuse only an earlier,
-- matching native job's committed completion, never an unfinished attempt.
CREATE VIEW workflow_duplicate_native_tasks AS
SELECT duplicate.id AS task_id,original.id AS original_task_id,
  CASE WHEN job.state='succeeded' AND original.state='completed' AND artifact.id IS NOT NULL
    AND receipt.evidence->>'artifactId'=artifact.id::text THEN receipt.sha256 END AS result_sha256,
  jsonb_build_object('sourcePageId',job.source_page_id,'artifactId',artifact.id,
    'sourceSha256',job.source_sha256,'recipe',job.recipe_version) AS native_evidence
FROM workflow_tasks duplicate
JOIN source_page_presentation_jobs job ON job.source_page_id=(duplicate.input->>'sourcePageId')::uuid
  AND job.source_sha256=duplicate.input->>'sourceSha256' AND job.recipe_version=duplicate.input->>'recipe'
JOIN workflow_tasks original ON original.id=job.workflow_task_id AND original.run_id=duplicate.run_id
  AND original.kind=duplicate.kind AND original.created_at<=duplicate.created_at
  AND original.input-'jobId'=duplicate.input-'jobId'
LEFT JOIN workflow_results receipt ON receipt.task_id=original.id AND receipt.result_key='$complete'
LEFT JOIN extraction_artifacts artifact ON artifact.id=job.artifact_id AND artifact.source_page_id=job.source_page_id
  AND artifact.artifact_type=job.recipe_version AND artifact.payload->>'jobId'=job.id::text
  AND artifact.payload->>'sourceSha256'=job.source_sha256
WHERE duplicate.kind='page.present' AND duplicate.state<>'completed'
  AND NOT EXISTS(SELECT 1 FROM source_page_presentation_jobs bound WHERE bound.id=(duplicate.input->>'jobId')::uuid)
UNION ALL
SELECT duplicate.id,original.id,
  CASE WHEN job.state='succeeded' AND original.state='completed' AND review.id IS NOT NULL
    AND review.input_sha256=rockingest_review_input_sha256(job.resource_id)
    THEN receipt.sha256 END,
  jsonb_build_object('sourcePageId',job.resource_id,'reviewReceiptId',review.id,
    'inputSha256',review.input_sha256,'resultSha256',review.result_sha256)
FROM workflow_tasks duplicate
JOIN LATERAL (
  SELECT candidate.* FROM codex_jobs candidate
  JOIN workflow_tasks registered ON registered.id=candidate.workflow_task_id
  WHERE candidate.resource_id=(duplicate.input->>'resourceId')::uuid
    AND candidate.resource_type='source_page' AND candidate.workload='runtime_review'
    AND registered.run_id=duplicate.run_id AND registered.kind=duplicate.kind
    AND registered.created_at<=duplicate.created_at
    AND registered.input-'jobId'-'request'=duplicate.input-'jobId'-'request'
    AND (registered.input->'request')-'reasons'=(duplicate.input->'request')-'reasons'
  ORDER BY registered.created_at DESC,registered.id DESC LIMIT 1
) job ON true
JOIN workflow_tasks original ON original.id=job.workflow_task_id
LEFT JOIN workflow_results receipt ON receipt.task_id=original.id AND receipt.result_key='$complete'
LEFT JOIN runtime_review_completion_receipts review ON review.job_id=job.id AND review.source_page_id=job.resource_id
WHERE duplicate.kind='codex.runtime_review' AND duplicate.state<>'completed'
  AND NOT EXISTS(SELECT 1 FROM codex_jobs bound WHERE bound.id=(duplicate.input->>'jobId')::uuid);

CREATE OR REPLACE FUNCTION register_presentation_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  source record;
  task jsonb;
BEGIN

  -- BEFORE INSERT also runs for rows discarded by ON CONFLICT. Serialize
  -- the logical job key, and reuse its binding before registering any task.
  PERFORM pg_advisory_xact_lock(hashtext('rockingest-presentation-job'),
    hashtext(NEW.source_page_id::text||':'||NEW.source_sha256||':'||NEW.recipe_version));
  SELECT workflow_task_id INTO NEW.workflow_task_id FROM source_page_presentation_jobs
    WHERE source_page_id=NEW.source_page_id AND source_sha256=NEW.source_sha256 AND recipe_version=NEW.recipe_version;
  IF FOUND THEN RETURN NEW; END IF;
  SELECT p.page_number,r.workflow_run_id,r.workflow_task_id INTO STRICT source
    FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id WHERE p.id=NEW.source_page_id;
  IF source.workflow_run_id IS NULL THEN RAISE EXCEPTION 'historical page requires an explicit new processing run'; END IF;
  task := rockingest_workflow('enqueue',jsonb_build_object('runId',source.workflow_run_id,'key','present:'||NEW.id,
    'kind','page.present','executor','rockingest-evidence','serviceClass','background',
    'input',jsonb_build_object('jobId',NEW.id,'sourcePageId',NEW.source_page_id,'sourceSha256',NEW.source_sha256,'recipe',NEW.recipe_version),
    'dependencies',jsonb_build_array(jsonb_build_object('taskId',source.workflow_task_id,'resultKey','page:'||source.page_number))));
  NEW.workflow_task_id := (task->>'id')::uuid;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION register_codex_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  ingestion uuid; document uuid; page uuid; page_number integer;
  workflow uuid; extraction uuid; dependencies jsonb := '[]'; task jsonb; standalone boolean := false;
BEGIN

  PERFORM pg_advisory_xact_lock(hashtext('rockingest-codex-job'),
    hashtext(NEW.workload||':'||NEW.resource_type||':'||NEW.resource_id));
  IF NEW.state IN ('queued','running','rate_limited') THEN
    SELECT workflow_run_id,workflow_task_id INTO NEW.workflow_run_id,NEW.workflow_task_id FROM codex_jobs
      WHERE workload=NEW.workload AND resource_type=NEW.resource_type AND resource_id=NEW.resource_id
        AND state IN ('queued','running','rate_limited');
    IF FOUND THEN RETURN NEW; END IF;
  END IF;
  CASE NEW.resource_type
    WHEN 'ingestion_run' THEN ingestion:=NEW.resource_id;
    WHEN 'source_page' THEN
      SELECT p.ingestion_run_id,p.source_document_id,p.id,p.page_number INTO STRICT ingestion,document,page,page_number
        FROM source_pages p WHERE p.id=NEW.resource_id;
    WHEN 'candidate' THEN SELECT ingestion_run_id INTO STRICT ingestion FROM candidate_entities WHERE id=NEW.resource_id;
    WHEN 'fact_feedback' THEN SELECT ingestion_run_id INTO STRICT ingestion FROM fact_feedback_batches WHERE id=NEW.resource_id;
    WHEN 'source_page_decision' THEN SELECT cycle_id INTO STRICT ingestion FROM source_page_decisions WHERE id=NEW.resource_id;
    ELSE NULL;
  END CASE;
  IF ingestion IS NOT NULL THEN
    SELECT r.workflow_run_id,r.workflow_task_id,r.source_document_id INTO STRICT workflow,extraction,document
      FROM ingestion_runs r WHERE r.id=ingestion;
    IF workflow IS NULL THEN RAISE EXCEPTION 'historical ingestion requires explicit workflow cutover'; END IF;
    IF NOT EXISTS(SELECT 1 FROM workflow_runs WHERE id=workflow AND state IN ('active','suspended')) THEN workflow:=NULL; END IF;
  END IF;
  IF workflow IS NULL THEN
    standalone:=true; workflow:=gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind','repair',
      'subjectId',NEW.id,'inputKey',NEW.workload||':'||NEW.resource_id,'acceptedAt',NEW.created_at));
  END IF;
  IF extraction IS NOT NULL THEN
    dependencies:=jsonb_build_array(jsonb_build_object('taskId',extraction,
      'resultKey',CASE WHEN page IS NOT NULL THEN 'page:'||page_number ELSE '$complete' END));
  END IF;
  IF NEW.workload IN ('candidate_review','targeted_repair') AND ingestion IS NOT NULL THEN
    dependencies:=dependencies||(SELECT COALESCE(jsonb_agg(jsonb_build_object('taskId',t.id)),'[]')
      FROM workflow_tasks t WHERE t.kind='page.finalize' AND t.input->>'ingestionRunId'=ingestion::text);
  END IF;
  IF NEW.workload='runtime_review' AND page IS NOT NULL THEN
    dependencies:=dependencies||(SELECT COALESCE(jsonb_agg(jsonb_build_object('taskId',t.id)),'[]')
      FROM workflow_tasks t WHERE t.run_id=workflow AND t.kind='page.ocr_retry'
        AND t.input->>'sourcePageId'=page::text);
  END IF;
  task:=rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','codex:'||NEW.id,
    'kind','codex.'||NEW.workload,'executor',CASE NEW.workload WHEN 'runtime_review' THEN 'rockingest-runtime-review'
      WHEN 'parser_patch' THEN 'rockingest-automation' ELSE 'rockingest-candidate-review' END,
    'serviceClass','background','dependencies',dependencies,
    'input',jsonb_build_object('jobId',NEW.id,'resourceType',NEW.resource_type,'resourceId',NEW.resource_id,
      'ingestionRunId',ingestion,'sourceDocumentId',document,'sourcePageId',page,'request',NEW.input_json))
    ||CASE WHEN NEW.available_at>clock_timestamp() THEN jsonb_build_object('retryAt',NEW.available_at,
      'reason','scheduled_availability','interruptionClass','working') ELSE '{}'::jsonb END);
  NEW.workflow_run_id:=workflow; NEW.workflow_task_id:=(task->>'id')::uuid;
  IF standalone THEN PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('jobId',NEW.id))); END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE VIEW workflow_prerequisites AS
SELECT t.id FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id
WHERE NOT EXISTS(SELECT 1 FROM workflow_duplicate_native_tasks duplicate
    WHERE duplicate.task_id=t.id AND duplicate.result_sha256 IS NULL)
  AND r.state='active' AND t.state='ready' AND t.available_at<=statement_timestamp()
  AND NOT EXISTS(SELECT 1 FROM workflow_dependencies d WHERE d.task_id=t.id
    AND NOT EXISTS(SELECT 1 FROM workflow_results result WHERE result.task_id=d.prerequisite_id AND result.result_key=d.result_key))
  AND (t.kind<>'page.finalize' OR NOT EXISTS(SELECT 1 FROM workflow_tasks page_work
    WHERE page_work.run_id=t.run_id AND page_work.id<>t.id AND page_work.state<>'completed'
      AND page_work.input->>'sourcePageId'=t.input->>'sourcePageId'))
  AND (t.kind<>'source.finalize' OR (r.discovery_closed_at IS NOT NULL
    AND NOT EXISTS(SELECT 1 FROM workflow_tasks other WHERE other.run_id=t.run_id AND other.id<>t.id AND other.state<>'completed')
    AND NOT EXISTS(SELECT 1 FROM workflow_current_children c JOIN workflow_runs child ON child.id=c.child_id
      WHERE c.parent_id=t.run_id AND child.state<>'completed')));
