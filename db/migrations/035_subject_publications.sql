-- Additive subject publications. Historical candidate V1 snapshots remain intact.
CREATE TABLE catalog_subject_publication_snapshots (
  id uuid PRIMARY KEY,
  subject_id uuid NOT NULL REFERENCES review_subjects(id),
  subject_kind text NOT NULL,
  subject_revision integer NOT NULL CHECK(subject_revision>0),
  final_stamp_id uuid NOT NULL REFERENCES review_subject_stamps(id),
  submitted_by_user_id uuid NOT NULL,
  schema_version integer NOT NULL CHECK(schema_version IN(1,2)),
  envelope jsonb NOT NULL CHECK(jsonb_typeof(envelope)='object'),
  envelope_canonical_json text NOT NULL,
  envelope_sha256 text NOT NULL CHECK(envelope_sha256 ~ '^[a-f0-9]{64}$'),
  evidence jsonb NOT NULL CHECK(jsonb_typeof(evidence)='object'),
  evidence_canonical_json text NOT NULL,
  evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[a-f0-9]{64}$'),
  selection jsonb NOT NULL CHECK(jsonb_typeof(selection)='object'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE(subject_id,final_stamp_id),
  FOREIGN KEY(subject_id,subject_revision) REFERENCES review_subject_revisions(subject_id,revision),
  CHECK(envelope_canonical_json::jsonb=envelope AND evidence_canonical_json::jsonb=evidence),
  CHECK(envelope_sha256=encode(digest(convert_to(envelope_canonical_json,'UTF8'),'sha256'),'hex')),
  CHECK(evidence_sha256=encode(digest(convert_to(evidence_canonical_json,'UTF8'),'sha256'),'hex'))
);
CREATE INDEX catalog_subject_publication_subject_idx ON catalog_subject_publication_snapshots(subject_id,created_at DESC);

CREATE TABLE catalog_subject_publication_receipts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  snapshot_id uuid NOT NULL REFERENCES catalog_subject_publication_snapshots(id),
  central_proposal_id uuid NOT NULL,
  central_state text NOT NULL CHECK(central_state IN('SUBMITTED','IN_REVIEW','CHANGES_REQUESTED','ACCEPTED','REJECTED','WITHDRAWN')),
  central_payload_sha256 text NOT NULL CHECK(central_payload_sha256 ~ '^[a-f0-9]{64}$'),
  central_created boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE(snapshot_id,central_proposal_id,central_state,central_payload_sha256,central_created)
);
CREATE INDEX catalog_subject_receipt_proposal_idx ON catalog_subject_publication_receipts(central_proposal_id,snapshot_id);

CREATE FUNCTION validate_subject_publication_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE stamp review_subject_stamps%ROWTYPE; revision review_subject_revisions%ROWTYPE; subject review_subjects%ROWTYPE;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('rockingest-evidence-review'));
  SELECT * INTO stamp FROM review_subject_stamps WHERE id=NEW.final_stamp_id;
  SELECT * INTO subject FROM review_subjects WHERE id=NEW.subject_id;
  SELECT * INTO revision FROM review_subject_revisions WHERE subject_id=NEW.subject_id ORDER BY revision DESC LIMIT 1;
  IF stamp.id IS NULL OR stamp.subject_id IS DISTINCT FROM NEW.subject_id OR stamp.revision IS DISTINCT FROM NEW.subject_revision
    OR stamp.reviewer_topomare_user_id IS DISTINCT FROM NEW.submitted_by_user_id OR stamp.decision IS DISTINCT FROM 'approve'
    OR stamp.id IS DISTINCT FROM (SELECT id FROM review_subject_stamps WHERE subject_id=NEW.subject_id ORDER BY sequence DESC LIMIT 1)
    OR revision.revision IS DISTINCT FROM NEW.subject_revision OR stamp.dependencies_sha256 IS DISTINCT FROM revision.dependency_sha256
    OR subject.subject_kind IS DISTINCT FROM NEW.subject_kind
    OR NEW.envelope->>'schemaVersion' IS DISTINCT FROM NEW.schema_version::text
    OR NEW.envelope->>'submittedByUserId' IS DISTINCT FROM NEW.submitted_by_user_id::text
    OR NEW.envelope->>'sourceSystem' IS DISTINCT FROM 'CLIMBING_INGEST'
    OR NEW.envelope->>'idempotencyKey' IS DISTINCT FROM NEW.id::text
    OR jsonb_array_length(NEW.envelope->'changes') IS DISTINCT FROM 1
    OR NEW.envelope->>'sourceRecordId' IS DISTINCT FROM (CASE WHEN NEW.subject_kind='reconciliation' THEN 'cluster:' ELSE 'subject:' END)||NEW.subject_id::text
    OR NEW.envelope->'changes'->0->>'localRef' IS DISTINCT FROM NEW.envelope->>'sourceRecordId'
    OR NEW.evidence->>'schemaVersion' IS DISTINCT FROM 'rockingest-subject-publication-evidence.v1'
    OR NEW.evidence->'subject'->>'subjectId' IS DISTINCT FROM NEW.subject_id::text
    OR NEW.evidence->'subject'->>'revision' IS DISTINCT FROM NEW.subject_revision::text
    OR NEW.evidence->'subject'->'payload' IS DISTINCT FROM revision.payload_json
    OR NEW.evidence->'subject'->'dependencies' IS DISTINCT FROM revision.dependencies_json
    OR NEW.evidence->'subject'->'stamp'->>'id' IS DISTINCT FROM NEW.final_stamp_id::text
    OR NEW.evidence->'subject'->'stamp'->>'reviewerId' IS DISTINCT FROM NEW.submitted_by_user_id::text
    OR NEW.evidence->'request'->'selection' IS DISTINCT FROM NEW.selection
    OR (NEW.schema_version=1 AND (NEW.subject_kind<>'reconciliation' OR NEW.envelope->'changes'->0->>'entityKind' NOT IN('PLACE','PROBLEM')))
    OR (NEW.subject_kind<>'reconciliation' AND (NEW.schema_version<>2 OR NEW.envelope->'changes'->0->>'visibility' IS DISTINCT FROM 'MEMBERS')) THEN
    RAISE EXCEPTION 'subject publication must bind the exact current human Final Stamp, revision and immutable evidence' USING ERRCODE='23514';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER catalog_subject_snapshot_valid BEFORE INSERT ON catalog_subject_publication_snapshots
  FOR EACH ROW EXECUTE FUNCTION validate_subject_publication_snapshot();
CREATE FUNCTION validate_subject_publication_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM catalog_subject_publication_snapshots WHERE id=NEW.snapshot_id AND envelope_sha256=NEW.central_payload_sha256)
    OR EXISTS(SELECT 1 FROM catalog_subject_publication_receipts WHERE
      (snapshot_id=NEW.snapshot_id AND central_proposal_id<>NEW.central_proposal_id)
      OR (central_proposal_id=NEW.central_proposal_id AND snapshot_id<>NEW.snapshot_id)) THEN
    RAISE EXCEPTION 'Catalog receipt must bind exactly one immutable envelope' USING ERRCODE='23514';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER catalog_subject_receipt_valid BEFORE INSERT ON catalog_subject_publication_receipts
  FOR EACH ROW EXECUTE FUNCTION validate_subject_publication_receipt();
CREATE TRIGGER catalog_subject_snapshots_immutable BEFORE UPDATE OR DELETE ON catalog_subject_publication_snapshots
  FOR EACH ROW EXECUTE FUNCTION prevent_catalog_publication_record_mutation();
CREATE TRIGGER catalog_subject_receipts_immutable BEFORE UPDATE OR DELETE ON catalog_subject_publication_receipts
  FOR EACH ROW EXECUTE FUNCTION prevent_catalog_publication_record_mutation();
CREATE TRIGGER catalog_subject_snapshots_no_truncate BEFORE TRUNCATE ON catalog_subject_publication_snapshots
  FOR EACH STATEMENT EXECUTE FUNCTION prevent_catalog_publication_record_mutation();
CREATE TRIGGER catalog_subject_receipts_no_truncate BEFORE TRUNCATE ON catalog_subject_publication_receipts
  FOR EACH STATEMENT EXECUTE FUNCTION prevent_catalog_publication_record_mutation();
REVOKE ALL ON catalog_subject_publication_snapshots,catalog_subject_publication_receipts FROM PUBLIC;

-- Crop operations create immutable source evidence and never create human review stamps.
CREATE TABLE source_asset_crop_requests (
  request_id uuid PRIMARY KEY,
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  source_asset_id uuid NOT NULL REFERENCES source_assets(id),
  request_sha256 text NOT NULL CHECK(request_sha256 ~ '^[a-f0-9]{64}$'),
  request_json jsonb NOT NULL CHECK(jsonb_typeof(request_json)='object'),
  result_json jsonb NOT NULL CHECK(jsonb_typeof(result_json)='object'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER source_asset_crop_requests_immutable BEFORE UPDATE OR DELETE ON source_asset_crop_requests
  FOR EACH ROW EXECUTE FUNCTION prevent_catalog_publication_record_mutation();
CREATE TRIGGER source_asset_crop_requests_no_truncate BEFORE TRUNCATE ON source_asset_crop_requests
  FOR EACH STATEMENT EXECUTE FUNCTION prevent_catalog_publication_record_mutation();
REVOKE ALL ON source_asset_crop_requests FROM PUBLIC;
