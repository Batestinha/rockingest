CREATE TABLE catalog_proposal_snapshots (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  final_stamp_proposal_id uuid NOT NULL UNIQUE
    REFERENCES codex_candidate_decision_proposals(id) ON DELETE RESTRICT,
  final_decision_id uuid NOT NULL
    REFERENCES review_decisions(id) ON DELETE RESTRICT,
  candidate_entity_id uuid NOT NULL
    REFERENCES candidate_entities(id) ON DELETE RESTRICT,
  submitted_by_topomare_user_id uuid NOT NULL,
  source_version text NOT NULL,
  idempotency_key text NOT NULL UNIQUE,
  envelope_json jsonb NOT NULL,
  envelope_sha256 text NOT NULL CHECK (envelope_sha256 ~ '^[a-f0-9]{64}$'),
  evidence_json jsonb NOT NULL,
  evidence_sha256 text NOT NULL CHECK (evidence_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE catalog_proposal_submission_receipts (
  snapshot_id uuid PRIMARY KEY
    REFERENCES catalog_proposal_snapshots(id) ON DELETE RESTRICT,
  central_proposal_id uuid NOT NULL UNIQUE,
  central_state text NOT NULL CHECK (
    central_state IN ('SUBMITTED', 'IN_REVIEW', 'CHANGES_REQUESTED', 'ACCEPTED', 'REJECTED', 'WITHDRAWN')
  ),
  central_payload_sha256 text NOT NULL CHECK (central_payload_sha256 ~ '^[a-f0-9]{64}$'),
  central_created boolean NOT NULL,
  submitted_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE catalog_proposal_audit_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  snapshot_id uuid NOT NULL
    REFERENCES catalog_proposal_snapshots(id) ON DELETE RESTRICT,
  actor_topomare_user_id uuid NOT NULL,
  action text NOT NULL CHECK (action IN ('catalog.snapshot.sealed', 'catalog.proposal.submitted')),
  detail_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (snapshot_id, action)
);

CREATE OR REPLACE FUNCTION prevent_catalog_publication_record_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'catalog publication snapshots, receipts, and audit events are immutable';
END;
$$;

CREATE TRIGGER catalog_proposal_snapshots_immutable
BEFORE UPDATE OR DELETE ON catalog_proposal_snapshots
FOR EACH ROW EXECUTE FUNCTION prevent_catalog_publication_record_mutation();

CREATE TRIGGER catalog_proposal_submission_receipts_immutable
BEFORE UPDATE OR DELETE ON catalog_proposal_submission_receipts
FOR EACH ROW EXECUTE FUNCTION prevent_catalog_publication_record_mutation();

CREATE TRIGGER catalog_proposal_audit_events_immutable
BEFORE UPDATE OR DELETE ON catalog_proposal_audit_events
FOR EACH ROW EXECUTE FUNCTION prevent_catalog_publication_record_mutation();

COMMENT ON TABLE catalog_proposal_snapshots IS
  'Immutable reviewed ingest evidence and the exact versioned CLIMBING_INGEST envelope sent through the Topomare Catalog API.';

COMMENT ON TABLE catalog_proposal_submission_receipts IS
  'Idempotent receipts from the central Catalog proposal boundary; this database never owns published Catalog entities.';
