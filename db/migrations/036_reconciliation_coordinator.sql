-- Monotonic decision order is independent of a waiting transaction's start time.
ALTER TABLE reconciliation_match_decisions ADD COLUMN sequence bigint GENERATED ALWAYS AS IDENTITY;
CREATE UNIQUE INDEX reconciliation_match_decisions_sequence_idx ON reconciliation_match_decisions(sequence);
CREATE INDEX reconciliation_match_decisions_pair_idx ON reconciliation_match_decisions(left_candidate_id,right_candidate_id,sequence DESC);

CREATE TABLE reconciliation_run_receipts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  context_sha256 text NOT NULL CHECK (context_sha256 ~ '^[a-f0-9]{64}$'),
  context_json jsonb NOT NULL,
  input_sha256 text NOT NULL CHECK (input_sha256 ~ '^[a-f0-9]{64}$'),
  shadow_mode boolean NOT NULL,
  result_json jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(ingestion_run_id,context_sha256,input_sha256,shadow_mode)
);
CREATE TRIGGER reconciliation_run_receipts_immutable BEFORE UPDATE OR DELETE ON reconciliation_run_receipts
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

-- A scan cursor is operational state, not source evidence or a human decision.
CREATE TABLE reconciliation_coordinator_state (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  last_run_id uuid,
  updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO reconciliation_coordinator_state(singleton) VALUES(true);

-- Operational cursors never assert identity. All indexed inputs and evaluation receipts remain immutable.
CREATE TABLE reconciliation_source_index_state (
  source_document_id uuid PRIMARY KEY REFERENCES source_documents(id) ON DELETE RESTRICT,
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  source_input_sha256 text NOT NULL CHECK (source_input_sha256 ~ '^[a-f0-9]{64}$'),
  after_candidate_id uuid,
  indexing_complete boolean NOT NULL DEFAULT false,
  after_context_sha256 text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE reconciliation_candidate_match_inputs (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  candidate_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  source_input_sha256 text NOT NULL CHECK (source_input_sha256 ~ '^[a-f0-9]{64}$'),
  identity_sha256 text NOT NULL CHECK (identity_sha256 ~ '^[a-f0-9]{64}$'),
  context_sha256 text NOT NULL CHECK (context_sha256 ~ '^[a-f0-9]{64}$'),
  context_json jsonb NOT NULL,
  identity_json jsonb NOT NULL,
  current_generation boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(candidate_id,source_input_sha256)
);
CREATE INDEX reconciliation_match_context_idx ON reconciliation_candidate_match_inputs(context_sha256,source_document_id,source_input_sha256);
CREATE INDEX reconciliation_match_source_idx ON reconciliation_candidate_match_inputs(source_document_id,source_input_sha256,context_sha256);
CREATE TRIGGER reconciliation_match_inputs_immutable BEFORE UPDATE OR DELETE ON reconciliation_candidate_match_inputs
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

-- One shared fingerprint definition prevents stale partner indices from hiding a competitor.
CREATE VIEW current_reconciliation_source_inputs AS
WITH latest AS (
  SELECT DISTINCT ON(source_document_id) id,source_document_id FROM ingestion_runs
  WHERE status='completed' ORDER BY source_document_id,created_at DESC,id DESC
), inputs AS (
  SELECT r.id AS ingestion_run_id,r.source_document_id,
    jsonb_build_object('ingestionRunId',r.id,'candidateCount',c.count,'candidateUpdatedAt',c.updated,
      'identityVersions',i.count,'editionAssertionId',e.id,'policyVersions',p.ids,'humanMembershipEvents',m.count) AS input_json
  FROM latest r
  CROSS JOIN LATERAL(SELECT count(*) AS count,to_char(max(updated_at) AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS.US') AS updated FROM candidate_entities WHERE ingestion_run_id=r.id) c
  CROSS JOIN LATERAL(SELECT count(*) AS count FROM candidate_identity_contexts i JOIN candidate_entities c ON c.id=i.candidate_id WHERE c.source_document_id=r.source_document_id) i
  CROSS JOIN LATERAL(SELECT coalesce(jsonb_agg(id ORDER BY policy_id),'[]'::jsonb) AS ids FROM
    (SELECT DISTINCT ON(policy_id) id,policy_id FROM source_priority_policy_versions ORDER BY policy_id,version DESC) v) p
  CROSS JOIN LATERAL(SELECT count(*) AS count FROM reconciliation_membership_events m JOIN candidate_entities c ON c.id=m.candidate_id
    WHERE c.source_document_id=r.source_document_id AND m.actor_topomare_user_id IS NOT NULL) m
  LEFT JOIN LATERAL(SELECT id FROM source_edition_assertions WHERE source_document_id=r.source_document_id ORDER BY revision DESC LIMIT 1) e ON true
  WHERE c.count>0 AND rockingest_page_adjudications_complete(r.id)
)
SELECT ingestion_run_id,source_document_id,input_json,encode(digest(input_json::text,'sha256'),'hex') AS input_sha256 FROM inputs;
