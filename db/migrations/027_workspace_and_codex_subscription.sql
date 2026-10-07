-- Additive half of the subscription cutover. This migration is safe to deploy
-- while the former model proxy still exists so the subscription release can
-- become the rollback baseline before migration 028 retires API control data.

CREATE TABLE workspace_audit_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  topomare_user_id uuid NOT NULL,
  action text NOT NULL CHECK (action ~ '^[a-z][a-z0-9_.-]{2,95}$'),
  resource_type text NOT NULL CHECK (resource_type ~ '^[a-z][a-z0-9_.-]{1,63}$'),
  resource_id text NOT NULL CHECK (length(resource_id) BETWEEN 1 AND 200),
  details_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (
    jsonb_typeof(details_json) = 'object'
    AND octet_length(details_json::text) <= 8192
  ),
  occurred_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX workspace_audit_events_actor_time_idx
  ON workspace_audit_events (topomare_user_id, occurred_at DESC);
CREATE INDEX workspace_audit_events_resource_time_idx
  ON workspace_audit_events (resource_type, resource_id, occurred_at DESC);

CREATE TABLE codex_jobs (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  workload text NOT NULL CHECK (workload IN (
    'runtime_review', 'candidate_review', 'targeted_repair', 'parser_patch'
  )),
  resource_type text NOT NULL CHECK (resource_type IN (
    'source_page', 'candidate', 'ingestion_run', 'parser_gap', 'training_campaign'
  )),
  resource_id uuid NOT NULL,
  state text NOT NULL DEFAULT 'queued' CHECK (state IN (
    'queued', 'running', 'rate_limited', 'succeeded', 'failed', 'cancelled'
  )),
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
  available_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  next_retry_at timestamptz,
  last_error_code text CHECK (
    last_error_code IS NULL OR last_error_code ~ '^[a-z][a-z0-9_.-]{1,95}$'
  ),
  input_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (
    jsonb_typeof(input_json) = 'object'
    AND octet_length(input_json::text) <= 262144
  ),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (
    (state = 'running' AND started_at IS NOT NULL AND finished_at IS NULL)
    OR (state IN ('succeeded', 'failed', 'cancelled') AND finished_at IS NOT NULL)
    OR (state IN ('queued', 'rate_limited') AND finished_at IS NULL)
  ),
  CHECK ((state = 'rate_limited') = (next_retry_at IS NOT NULL))
);

CREATE INDEX codex_jobs_ready_idx
  ON codex_jobs (available_at, created_at)
  WHERE state = 'queued';
CREATE INDEX codex_jobs_backlog_idx
  ON codex_jobs (workload, state, created_at);
CREATE UNIQUE INDEX codex_jobs_one_live_resource_workload_idx
  ON codex_jobs (workload, resource_type, resource_id)
  WHERE state IN ('queued', 'running', 'rate_limited');

CREATE TABLE codex_runtime_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  workload text CHECK (workload IS NULL OR workload IN (
    'runtime_review', 'candidate_review', 'targeted_repair', 'parser_patch'
  )),
  job_id uuid REFERENCES codex_jobs(id) ON DELETE RESTRICT,
  run_id text CHECK (run_id IS NULL OR length(run_id) BETWEEN 1 AND 200),
  event_type text NOT NULL CHECK (event_type IN (
    'readiness', 'start', 'success', 'failure', 'auth_failure',
    'rate_limited', 'next_retry', 'host_pressure_pause'
  )),
  status text NOT NULL CHECK (status IN (
    'ready', 'degraded', 'running', 'succeeded', 'failed', 'waiting', 'paused'
  )),
  error_code text CHECK (
    error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_.-]{1,95}$'
  ),
  next_retry_at timestamptz,
  details_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (
    jsonb_typeof(details_json) = 'object'
    AND octet_length(details_json::text) <= 8192
    AND NOT (details_json ?| ARRAY[
      'accountEmail', 'accessToken', 'refreshToken', 'idToken',
      'rawError', 'inputTokens', 'outputTokens', 'totalTokens', 'cost'
    ])
  ),
  occurred_at timestamptz NOT NULL DEFAULT now(),
  CHECK (next_retry_at IS NULL OR event_type IN ('rate_limited', 'next_retry')),
  CHECK (event_type <> 'next_retry' OR next_retry_at IS NOT NULL)
);

CREATE INDEX codex_runtime_events_time_idx
  ON codex_runtime_events (occurred_at DESC);
CREATE INDEX codex_runtime_events_workload_time_idx
  ON codex_runtime_events (workload, occurred_at DESC);

CREATE OR REPLACE FUNCTION reject_workspace_append_only_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'workspace audit and Codex runtime event records are append-only';
END;
$$;

CREATE TRIGGER workspace_audit_events_immutable
BEFORE UPDATE OR DELETE ON workspace_audit_events
FOR EACH ROW EXECUTE FUNCTION reject_workspace_append_only_mutation();

CREATE TRIGGER codex_runtime_events_immutable
BEFORE UPDATE OR DELETE ON codex_runtime_events
FOR EACH ROW EXECUTE FUNCTION reject_workspace_append_only_mutation();

COMMENT ON TABLE workspace_audit_events IS
  'Append-only successful human workspace mutations attributed only to Platform opaque UUIDs.';
COMMENT ON TABLE codex_runtime_events IS
  'Append-only non-metering subscription runtime events; tokens, identity secrets, and raw upstream errors are forbidden.';
