-- Scheduling timestamps are activity, never evidence of completed work.
ALTER TABLE ingestion_runs ADD COLUMN last_dispatched_at timestamptz;
ALTER TABLE capture_preparation_jobs ADD COLUMN last_dispatched_at timestamptz;
CREATE INDEX ingestion_fair_dispatch_idx ON ingestion_runs
  (service_class, last_dispatched_at NULLS FIRST, created_at, id) WHERE status='queued';
CREATE INDEX preparation_fair_dispatch_idx ON capture_preparation_jobs
  (last_dispatched_at NULLS FIRST, created_at, id) WHERE state IN ('queued','running');
