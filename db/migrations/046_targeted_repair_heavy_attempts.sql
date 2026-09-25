-- Targeted repair uses the same bounded heavy-job lease as candidate review.
ALTER TABLE heavy_job_attempts DROP CONSTRAINT heavy_job_attempts_workload_check;
ALTER TABLE heavy_job_attempts ADD CONSTRAINT heavy_job_attempts_workload_check
  CHECK (workload IN (
    'ingestion', 'web_capture', 'runtime_review', 'candidate_review',
    'targeted_repair', 'parser_patch', 'backup', 'restore_rehearsal'
  ));
