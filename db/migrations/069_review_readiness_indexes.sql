-- Readiness is polled under a short statement budget. The review receipt
-- functions repeatedly select the latest job and hash one page's evidence;
-- indexing those exact lookups avoids scanning every historical page/job.
-- These indexes do not change eligibility, evidence, receipts, or job state.
CREATE INDEX codex_jobs_resource_history_idx
  ON codex_jobs(workload,resource_type,resource_id,created_at DESC,id DESC);
CREATE INDEX candidate_entities_page_evidence_idx
  ON candidate_entities(source_page_id,ingestion_run_id,id);
CREATE INDEX extraction_artifacts_run_page_evidence_idx
  ON extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,created_at,id);
