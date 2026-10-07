-- Connections are execution capabilities, never identities or human approvals.
CREATE TABLE agent_connections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL CHECK(length(name) BETWEEN 1 AND 120),
  provider text NOT NULL CHECK(provider IN('openai','anthropic','google','compatible')),
  access_type text NOT NULL CHECK(access_type IN('api','subscription')),
  endpoint text,
  credential_file text,
  enabled boolean NOT NULL DEFAULT true,
  health text NOT NULL DEFAULT 'untested' CHECK(health IN('untested','ready','waiting','error')),
  capabilities jsonb NOT NULL DEFAULT '{}'::jsonb,
  last_error_code text,
  last_checked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK(provider<>'compatible' OR access_type='api'),
  CHECK(credential_file IS NULL OR credential_file LIKE '/etc/topomare/rockingest/secrets/%')
);
INSERT INTO agent_connections(id,name,provider,access_type,credential_file)
  VALUES('d6974104-d413-4cae-8ff5-80930f3a5a77','OpenAI subscription','openai','subscription',
    '/etc/topomare/rockingest/secrets/codex-subscription/auth.json');

ALTER TABLE auto_patch_runs ADD COLUMN promotion_next_retry_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN promotion_attempt_count integer NOT NULL DEFAULT 0 CHECK(promotion_attempt_count>=0);

-- Preserve the existing bounded burst policy, then start a fresh burst after
-- a day. Exhausted technical recovery no longer requires a maintainer action.
ALTER FUNCTION rockingest_review_recovery_candidates() RENAME TO rockingest_review_recovery_burst_candidates;
CREATE FUNCTION rockingest_review_recovery_candidates() RETURNS TABLE(
  page_id uuid,previous_job_id uuid,input_json jsonb,available_at timestamptz,error_code text
) LANGUAGE sql STABLE AS $$
  WITH burst AS MATERIALIZED(SELECT * FROM rockingest_review_recovery_burst_candidates())
  SELECT * FROM burst
  UNION ALL
  SELECT p.id,j.id,j.input_json-'reviewModelCallInFlight'||jsonb_build_object(
    'ingestionRunId',p.ingestion_run_id,'sourceDocumentId',p.source_document_id,'retryOfJobId',j.id,
    'reviewRecoveryPolicy','ai-extraction-review-v2','automaticOutputRetry',0,'automaticTimeoutRetry',0,
    'reviewModelCalls',0,'recoveryAfterCooldown',true),now(),j.last_error_code
  FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id
  JOIN LATERAL(SELECT * FROM codex_jobs j WHERE j.workload='runtime_review'
    AND j.resource_type='source_page' AND j.resource_id=p.id ORDER BY j.created_at DESC,j.id DESC LIMIT 1)j ON true
  WHERE j.state='failed' AND j.finished_at<=now()-interval '24 hours'
    AND r.status IN('queued','processing','completed') AND p.page_number<r.next_page_number
    AND p.image_storage_path IS NOT NULL AND rockingest_automation_allowed() AND rockingest_cycle_allowed(r.id)
    AND NOT rockingest_page_review_complete(p.id)
    AND NOT EXISTS(SELECT 1 FROM burst WHERE burst.page_id=p.id)
$$;
REVOKE EXECUTE ON FUNCTION rockingest_review_recovery_candidates() FROM PUBLIC;

CREATE TABLE processing_settings (
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
  revision integer NOT NULL DEFAULT 1,
  source_defaults jsonb NOT NULL DEFAULT '{"checkIntervalMinutes":43200,"scope":"website"}',
  assignments jsonb NOT NULL,
  fallbacks jsonb NOT NULL DEFAULT '[]',
  monthly_api_budget_usd numeric(14,6) CHECK(monthly_api_budget_usd>0),
  updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO processing_settings(singleton,assignments) VALUES(true,
 '{"default":{"connectionId":"d6974104-d413-4cae-8ff5-80930f3a5a77","model":"gpt-5.6-luna"},"overrides":{"extraction":{"connectionId":"d6974104-d413-4cae-8ff5-80930f3a5a77","model":"gpt-5.6-sol"},"verification":{"connectionId":"d6974104-d413-4cae-8ff5-80930f3a5a77","model":"gpt-5.6-sol"},"recovery":{"connectionId":"d6974104-d413-4cae-8ff5-80930f3a5a77","model":"gpt-5.6-sol"}}}');

CREATE TABLE agent_calls (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task text NOT NULL,
  job_id uuid,
  connection_id uuid NOT NULL REFERENCES agent_connections(id),
  model text NOT NULL,
  settings_revision integer NOT NULL,
  state text NOT NULL CHECK(state IN('running','succeeded','failed','interrupted')),
  input_sha256 text NOT NULL CHECK(input_sha256 ~ '^[a-f0-9]{64}$'),
  reserved_usd numeric(14,6) NOT NULL DEFAULT 0 CHECK(reserved_usd>=0),
  cost_usd numeric(14,6) CHECK(cost_usd>=0),
  usage jsonb,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  lease_expires_at timestamptz NOT NULL
);
CREATE INDEX agent_calls_budget ON agent_calls(created_at) WHERE reserved_usd>0;
CREATE TABLE agent_connection_tests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  connection_id uuid NOT NULL REFERENCES agent_connections(id),
  model text NOT NULL,
  state text NOT NULL DEFAULT 'queued' CHECK(state IN('queued','running','succeeded','failed')),
  next_retry_at timestamptz NOT NULL DEFAULT now(),
  lease_expires_at timestamptz,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX active_agent_connection_test ON agent_connection_tests(connection_id,model)
  WHERE state IN('queued','running');
CREATE TABLE source_pipeline_progress (
  ingestion_run_id uuid PRIMARY KEY REFERENCES ingestion_runs(id),
  next_retry_at timestamptz NOT NULL DEFAULT now(),
  error_code text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE agent_attempt_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  call_id uuid NOT NULL UNIQUE REFERENCES agent_calls(id),
  output_sha256 text NOT NULL CHECK(output_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER immutable_agent_attempt_receipt BEFORE UPDATE OR DELETE ON agent_attempt_receipts
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();

CREATE TABLE fact_decisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  subject_key text NOT NULL,
  field_name text NOT NULL,
  fact_sha256 text NOT NULL CHECK(fact_sha256 ~ '^[a-f0-9]{64}$'),
  evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[a-f0-9]{64}$'),
  decision text NOT NULL CHECK(decision IN('approved','rejected','corrected')),
  value_json jsonb,
  note text NOT NULL DEFAULT '',
  reviewer_user_id uuid NOT NULL,
  request_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(request_id,subject_key,field_name)
);
CREATE INDEX fact_decision_latest ON fact_decisions(source_document_id,subject_key,field_name,created_at DESC,id DESC);
CREATE TRIGGER immutable_fact_decision BEFORE UPDATE OR DELETE ON fact_decisions
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
CREATE TRIGGER fact_decision_epoch AFTER INSERT ON fact_decisions
  FOR EACH ROW EXECUTE FUNCTION advance_document_review_epoch();

CREATE TABLE fact_correction_verifications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  decision_id uuid NOT NULL REFERENCES fact_decisions(id),
  call_id uuid NOT NULL REFERENCES agent_calls(id),
  evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[a-f0-9]{64}$'),
  supported boolean NOT NULL,
  rationale text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(decision_id,evidence_sha256)
);
CREATE TRIGGER immutable_fact_correction_verification BEFORE UPDATE OR DELETE ON fact_correction_verifications
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
CREATE TABLE fact_correction_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  decision_id uuid NOT NULL UNIQUE REFERENCES fact_decisions(id),
  input_json jsonb NOT NULL,
  state text NOT NULL DEFAULT 'queued' CHECK(state IN('queued','running','succeeded','failed','cancelled')),
  attempt_count integer NOT NULL DEFAULT 0,
  next_retry_at timestamptz NOT NULL DEFAULT now(),
  lease_expires_at timestamptz,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX pending_fact_corrections ON fact_correction_jobs(next_retry_at,created_at)
  WHERE state IN('queued','running');
ALTER TABLE topo_model_passes ADD COLUMN agent_call_id uuid REFERENCES agent_calls(id);
ALTER TABLE topo_model_passes ADD COLUMN agent_output_sha256 text CHECK(agent_output_sha256 ~ '^[a-f0-9]{64}$');
CREATE FUNCTION validate_topo_agent_call() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.agent_call_id IS NULL OR NOT EXISTS (
    SELECT 1 FROM agent_calls c JOIN agent_attempt_receipts r ON r.call_id=c.id
    WHERE c.id=NEW.agent_call_id AND c.state='succeeded' AND c.job_id=NEW.job_id
      AND c.task IN('topo_extraction','topo_verification') AND c.model=NEW.model
      AND r.output_sha256=NEW.agent_output_sha256) THEN
    RAISE EXCEPTION 'Topo pass requires the source job controller receipt';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER topo_agent_call_receipt BEFORE INSERT ON topo_model_passes
  FOR EACH ROW EXECUTE FUNCTION validate_topo_agent_call();
CREATE TABLE source_labels (
  source_id uuid PRIMARY KEY,
  display_name text,
  edition text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE web_capture_checkpoints (
  check_id uuid PRIMARY KEY REFERENCES web_source_checks(id),
  settings_sha256 text NOT NULL CHECK(settings_sha256 ~ '^[a-f0-9]{64}$'),
  checkpoint_json jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE approved_delivery_outbox (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  approving_user_id uuid NOT NULL,
  payload_json jsonb NOT NULL,
  payload_sha256 text NOT NULL CHECK(payload_sha256 ~ '^[a-f0-9]{64}$'),
  authorization_id uuid,
  idempotency_key uuid NOT NULL UNIQUE,
  state text NOT NULL DEFAULT 'awaiting_authorization' CHECK(state IN('awaiting_authorization','queued','delivering','delivered','waiting','revoked')),
  attempt_count integer NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  lease_expires_at timestamptz,
  receipt jsonb,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  delivered_at timestamptz,
  UNIQUE(source_document_id,payload_sha256)
);
CREATE FUNCTION protect_approved_delivery_payload() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Approved delivery history is immutable'; END IF;
  IF (NEW.source_document_id,NEW.ingestion_run_id,NEW.approving_user_id,NEW.payload_json,NEW.payload_sha256,NEW.idempotency_key)
    IS DISTINCT FROM (OLD.source_document_id,OLD.ingestion_run_id,OLD.approving_user_id,OLD.payload_json,OLD.payload_sha256,OLD.idempotency_key)
    THEN RAISE EXCEPTION 'Approved delivery payload is immutable'; END IF;
  IF OLD.authorization_id IS NOT NULL AND NEW.authorization_id IS DISTINCT FROM OLD.authorization_id
    THEN RAISE EXCEPTION 'Approved delivery authorization is immutable'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER immutable_approved_delivery_payload BEFORE UPDATE OR DELETE ON approved_delivery_outbox
  FOR EACH ROW EXECUTE FUNCTION protect_approved_delivery_payload();

CREATE FUNCTION protect_agent_call() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' OR OLD.state<>'running' THEN RAISE EXCEPTION 'Agent attempt history is immutable'; END IF;
  IF (NEW.task,NEW.job_id,NEW.connection_id,NEW.model,NEW.settings_revision,NEW.input_sha256,NEW.reserved_usd,NEW.created_at,NEW.lease_expires_at)
    IS DISTINCT FROM (OLD.task,OLD.job_id,OLD.connection_id,OLD.model,OLD.settings_revision,OLD.input_sha256,OLD.reserved_usd,OLD.created_at,OLD.lease_expires_at)
    THEN RAISE EXCEPTION 'Agent assignment is pinned to its attempt'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER immutable_agent_call BEFORE UPDATE OR DELETE ON agent_calls
  FOR EACH ROW EXECUTE FUNCTION protect_agent_call();
CREATE FUNCTION validate_fact_correction_call() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM fact_correction_jobs j JOIN fact_decisions d ON d.id=j.decision_id
    JOIN agent_calls c ON c.id=NEW.call_id JOIN agent_attempt_receipts r ON r.call_id=c.id
    WHERE d.id=NEW.decision_id AND d.decision='corrected' AND d.evidence_sha256=NEW.evidence_sha256
      AND c.job_id=j.id AND c.task='fact_correction' AND c.state='succeeded') THEN
    RAISE EXCEPTION 'Correction verification requires its source job controller receipt';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER correction_agent_call_receipt BEFORE INSERT ON fact_correction_verifications
  FOR EACH ROW EXECUTE FUNCTION validate_fact_correction_call();

-- The controller's receipt, rather than a provider name, proves completion.
CREATE OR REPLACE FUNCTION validate_runtime_review_completion_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM codex_jobs j JOIN source_pages p ON p.id=j.resource_id
    JOIN llm_runtime_reviews rr ON rr.id=NEW.review_id
    JOIN extraction_artifacts a ON a.source_page_id=p.id AND a.ingestion_run_id=p.ingestion_run_id
      AND a.artifact_type='llm_runtime_review' AND a.payload->>'reviewId'=rr.id::text
    WHERE j.id=NEW.job_id AND j.workload='runtime_review' AND j.resource_type='source_page'
      AND j.state='running' AND p.id=NEW.source_page_id
      AND p.source_document_id=NEW.source_document_id AND p.ingestion_run_id=NEW.ingestion_run_id
      AND rr.source_page_id=p.id AND rr.source_document_id=p.source_document_id
      AND rr.ingestion_run_id=p.ingestion_run_id
      AND rr.deterministic_parser_version=NEW.parser_version AND rr.status IN('pending','reviewed')
      AND NOT(rr.summary_json ? 'importState')
      AND NEW.input_sha256=j.input_json->>'reviewInputSha256'
      AND NEW.result_sha256=encode(sha256(convert_to((a.payload->'result')::text,'UTF8')),'hex')) THEN
    RAISE EXCEPTION 'Review completion receipt is not bound to a complete native review';
  END IF;
  RETURN NEW;
END $$;
CREATE OR REPLACE FUNCTION rockingest_page_review_complete(page_id uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM source_pages p
    JOIN LATERAL (SELECT * FROM codex_jobs j WHERE j.workload='runtime_review'
      AND j.resource_type='source_page' AND j.resource_id=p.id ORDER BY j.created_at DESC,j.id DESC LIMIT 1) j ON true
    JOIN LATERAL (SELECT * FROM llm_runtime_reviews rr WHERE rr.source_page_id=p.id
      AND rr.ingestion_run_id=p.ingestion_run_id ORDER BY rr.created_at DESC,rr.id DESC LIMIT 1) rr ON true
    JOIN runtime_review_completion_receipts receipt ON receipt.job_id=j.id AND receipt.review_id=rr.id
    WHERE p.id=page_id AND j.state='succeeded' AND rr.status IN('pending','reviewed')
      AND NOT(rr.summary_json ? 'importState') AND receipt.input_sha256=rockingest_review_input_sha256(p.id))
$$;
