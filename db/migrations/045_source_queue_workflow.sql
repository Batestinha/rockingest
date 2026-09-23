-- A run is one immutable processing cycle. A monitored URL can create many
-- source documents and therefore many cycles without losing its monitor.
CREATE TABLE source_cycles (
  id uuid PRIMARY KEY REFERENCES ingestion_runs(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','suspended','ended')),
  created_at timestamptz NOT NULL DEFAULT now(),
  ended_at timestamptz,
  CHECK ((state='ended')=(ended_at IS NOT NULL))
);
CREATE INDEX source_cycles_document_order ON source_cycles(source_document_id,created_at DESC,id DESC);

INSERT INTO source_cycles(id,source_document_id,created_at)
SELECT id,source_document_id,created_at FROM ingestion_runs;

CREATE TABLE source_cycle_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  cycle_id uuid NOT NULL REFERENCES source_cycles(id),
  event_kind text NOT NULL CHECK (event_kind IN
    ('started','suspended','continued','ended','diagnosis','successor_interpretation',
     'parser_gap','patch_verified','extraction_restarted','snapshot_discarded')),
  evidence_revision text CHECK (evidence_revision IS NULL OR evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid,
  details jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(details)='object'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX source_cycle_events_timeline ON source_cycle_events(cycle_id,created_at,id);
INSERT INTO source_cycle_events(cycle_id,event_kind,created_at)
SELECT id,'started',created_at FROM source_cycles;
WITH ranked AS (
  SELECT c.id,r.completed_at,row_number() OVER (
    PARTITION BY c.source_document_id ORDER BY c.created_at DESC,c.id DESC) AS ordinal
  FROM source_cycles c JOIN ingestion_runs r ON r.id=c.id
), ended AS (
  UPDATE source_cycles c SET state='ended',ended_at=GREATEST(c.created_at + interval '1 microsecond',COALESCE(r.completed_at,now()))
  FROM ranked r WHERE c.id=r.id AND r.ordinal>1 RETURNING c.id,c.ended_at
)
INSERT INTO source_cycle_events(cycle_id,event_kind,details,created_at)
SELECT id,'ended',jsonb_build_object('reason','superseded_by_later_run'),ended_at FROM ended;
UPDATE ingestion_runs r SET status='failed',error_message='superseded_by_later_run',
  completed_at=c.ended_at FROM source_cycles c WHERE c.id=r.id AND c.state='ended'
  AND r.status IN ('queued','processing');
CREATE UNIQUE INDEX source_cycles_one_open ON source_cycles(source_document_id) WHERE state<>'ended';

CREATE TABLE source_page_decisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  cycle_id uuid NOT NULL REFERENCES source_cycles(id),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[a-f0-9]{64}$'),
  proposed_output_sha256 text NOT NULL CHECK(proposed_output_sha256 ~ '^[a-f0-9]{64}$'),
  decision text NOT NULL CHECK(decision IN ('approved','sent_back')),
  feedback_prompt text,
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK((decision='sent_back')=(feedback_prompt IS NOT NULL AND length(btrim(feedback_prompt)) BETWEEN 1 AND 4000))
);
ALTER TABLE codex_jobs DROP CONSTRAINT codex_jobs_resource_type_check;
ALTER TABLE codex_jobs ADD CONSTRAINT codex_jobs_resource_type_check CHECK(resource_type IN
  ('source_page','source_page_decision','candidate','ingestion_run','parser_gap','training_campaign'));
CREATE TABLE source_refusal_diagnoses (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  decision_id uuid NOT NULL UNIQUE REFERENCES source_page_decisions(id),
  codex_job_id uuid NOT NULL UNIQUE REFERENCES codex_jobs(id),
  choice text NOT NULL CHECK(choice IN ('successor_interpretation','parser_gap')),
  rationale text NOT NULL,
  parser_gap_cluster_id uuid REFERENCES parser_gap_clusters(id),
  output jsonb NOT NULL CHECK(jsonb_typeof(output)='object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK((choice='parser_gap')=(parser_gap_cluster_id IS NOT NULL))
);
CREATE INDEX source_page_decisions_page ON source_page_decisions(source_page_id,created_at DESC,id DESC);

CREATE TABLE source_batch_grouping_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  cycle_id uuid NOT NULL REFERENCES source_cycles(id),
  revision integer NOT NULL CHECK(revision>0),
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  groups jsonb NOT NULL CHECK(jsonb_typeof(groups)='array'),
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(cycle_id,revision)
);

CREATE TABLE source_batch_retry_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL REFERENCES submission_batches(id),
  source_id uuid NOT NULL,
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_batch_abandonments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL UNIQUE REFERENCES submission_batches(id),
  source_id uuid NOT NULL,
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  reason text NOT NULL DEFAULT 'admin_removed' CHECK(reason='admin_removed'),
  created_at timestamptz NOT NULL DEFAULT now()
);

-- The queue seals one complete Catalog V2 envelope per fact group. Attempts
-- are separate immutable records so an uncertain network result can be retried
-- with the identical envelope and idempotency key.
CREATE TABLE source_group_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  cycle_id uuid NOT NULL REFERENCES source_cycles(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  group_id uuid NOT NULL,
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  envelope jsonb NOT NULL CHECK(jsonb_typeof(envelope)='object'),
  envelope_sha256 text NOT NULL CHECK(envelope_sha256 ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(cycle_id,group_id)
);
CREATE TABLE source_group_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL REFERENCES source_group_batches(id),
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  state text NOT NULL CHECK(state IN ('succeeded','failed')),
  receipt jsonb CHECK(receipt IS NULL OR jsonb_typeof(receipt)='object'),
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK((state='succeeded')=(receipt IS NOT NULL AND error_code IS NULL))
);
CREATE UNIQUE INDEX source_group_attempts_one_success ON source_group_attempts(batch_id) WHERE state='succeeded';
CREATE TABLE source_group_retry_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL REFERENCES source_group_batches(id),
  source_id uuid NOT NULL,
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_group_abandonments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL UNIQUE REFERENCES source_group_batches(id),
  source_id uuid NOT NULL,
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_copy_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  prepared_sha256 text NOT NULL CHECK(prepared_sha256 ~ '^[a-f0-9]{64}$'),
  size_bytes bigint NOT NULL CHECK(size_bytes>=0),
  rockdb_receipt jsonb NOT NULL CHECK(jsonb_typeof(rockdb_receipt)='object'),
  verified_at timestamptz NOT NULL DEFAULT now(),
  CHECK(rockdb_receipt->>'contract'='topomare.rockdb.source-copy.v1'
    AND rockdb_receipt->>'sourceDocumentId'=source_document_id::text
    AND rockdb_receipt->>'sha256'=prepared_sha256
    AND (rockdb_receipt->>'sizeBytes')::bigint=size_bytes
    AND rockdb_receipt->>'receiptSha256' ~ '^[a-f0-9]{64}$'),
  UNIQUE(source_document_id,prepared_sha256)
);

CREATE TABLE source_purge_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL UNIQUE REFERENCES source_documents(id),
  source_copy_receipt_id uuid REFERENCES source_copy_receipts(id),
  reason text NOT NULL CHECK(reason IN ('completed','admin_removed','snapshot_discarded')),
  deletion jsonb NOT NULL CHECK(jsonb_typeof(deletion)='object'),
  actor_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK(reason='completed' OR actor_user_id IS NOT NULL)
);

CREATE TABLE source_purge_intents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL UNIQUE REFERENCES source_documents(id),
  source_copy_receipt_id uuid REFERENCES source_copy_receipts(id),
  reason text NOT NULL CHECK(reason IN ('completed','admin_removed','snapshot_discarded')),
  actor_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK(reason='completed' OR actor_user_id IS NOT NULL),
  CHECK(reason<>'completed' OR source_copy_receipt_id IS NOT NULL)
);

-- A promoted DOCX capture retains its original upload until the reviewed
-- converted PDF is receipted. Only a source-purge receipt can retire it.
DO $$ DECLARE item record; BEGIN
  FOR item IN SELECT conname FROM pg_constraint WHERE conrelid='source_captures'::regclass
    AND contype='c' AND pg_get_constraintdef(oid) LIKE '%deletion_state%'
    AND pg_get_constraintdef(oid) LIKE '%application/pdf%' LOOP
    EXECUTE format('ALTER TABLE source_captures DROP CONSTRAINT %I',item.conname);
  END LOOP;
END $$;
ALTER TABLE source_captures ADD CONSTRAINT source_capture_purge_deletion_check CHECK (
  deletion_state='retained' OR
  (state='promoted' AND (media_type='application/pdf' OR
    (deletion_state='deleted' AND deletion_receipt->>'policy'='source-purge-v1'))) OR
  (state='cancelled' AND source_document_id IS NULL AND deletion_state='deleted'
    AND deletion_receipt->>'policy'='source-removal-v1')
);
CREATE FUNCTION check_source_capture_purge_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.deletion_state<>'deleted' AND NEW.deletion_state='deleted'
    AND NEW.deletion_receipt->>'policy'='source-purge-v1'
    AND NOT EXISTS(SELECT 1 FROM source_purge_receipts r WHERE r.id::text=NEW.deletion_receipt->>'purgeReceiptId'
      AND r.source_document_id=NEW.source_document_id) THEN
    RAISE EXCEPTION 'capture deletion requires its source purge receipt';
  END IF;
  IF OLD.deletion_state<>'deleted' AND NEW.deletion_state='deleted'
    AND NEW.deletion_receipt->>'policy'='source-removal-v1'
    AND NOT EXISTS(SELECT 1 FROM source_capture_removal_receipts r
      WHERE r.id::text=NEW.deletion_receipt->>'removalReceiptId' AND r.capture_id=NEW.id) THEN
    RAISE EXCEPTION 'capture removal requires its deletion receipt';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER source_capture_purge_receipt BEFORE UPDATE ON source_captures
FOR EACH ROW EXECUTE FUNCTION check_source_capture_purge_receipt();

CREATE TABLE source_retirements (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id uuid NOT NULL UNIQUE,
  source_kind text NOT NULL CHECK(source_kind IN ('file','web')),
  source_name text NOT NULL,
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_capture_removal_intents (
  capture_id uuid PRIMARY KEY REFERENCES source_captures(id),
  retirement_id uuid NOT NULL UNIQUE REFERENCES source_retirements(id),
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_capture_removal_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  capture_id uuid NOT NULL UNIQUE REFERENCES source_captures(id),
  input_sha256 text NOT NULL CHECK(input_sha256 ~ '^[a-f0-9]{64}$'),
  deletion jsonb NOT NULL CHECK(jsonb_typeof(deletion)='object'),
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- A source purge receipt permits only removal of bulky derived content. Page
-- identity, parser versions, hashes and all historical decision rows remain.
CREATE FUNCTION allow_receipted_source_artifact_purge() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE document_id uuid; valid_change boolean := false;
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'source artifact identity is immutable'; END IF;
  IF OLD IS NOT DISTINCT FROM NEW THEN RETURN NEW; END IF;
  IF TG_TABLE_NAME='source_pages' THEN
    document_id := OLD.source_document_id;
    valid_change := NEW.image_storage_path IS NULL AND NEW.text_content IS NULL AND NEW.artifact='{}'::jsonb
      AND (to_jsonb(NEW)-ARRAY['image_storage_path','text_content','artifact']) =
          (to_jsonb(OLD)-ARRAY['image_storage_path','text_content','artifact']);
  ELSIF TG_TABLE_NAME='extraction_artifacts' THEN
    SELECT source_document_id INTO document_id FROM ingestion_runs WHERE id=OLD.ingestion_run_id;
    valid_change := NEW.storage_path IS NULL AND NEW.payload='{}'::jsonb
      AND (to_jsonb(NEW)-ARRAY['storage_path','payload']) =
          (to_jsonb(OLD)-ARRAY['storage_path','payload']);
  ELSIF TG_TABLE_NAME='rendered_page_tables' THEN
    document_id := OLD.source_document_id;
    valid_change := NEW.rows_json='[]'::jsonb AND NEW.payload_json='{}'::jsonb
      AND (to_jsonb(NEW)-ARRAY['rows_json','payload_json']) =
          (to_jsonb(OLD)-ARRAY['rows_json','payload_json']);
  END IF;
  IF NOT valid_change OR NOT EXISTS(SELECT 1 FROM source_purge_receipts WHERE source_document_id=document_id) THEN
    RAISE EXCEPTION 'source artifact purge requires its exact receipt';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER source_pages_immutable ON source_pages;
DROP TRIGGER extraction_artifacts_immutable ON extraction_artifacts;
DROP TRIGGER rendered_page_tables_immutable ON rendered_page_tables;
CREATE TRIGGER source_pages_receipted_purge BEFORE UPDATE OR DELETE ON source_pages
FOR EACH ROW EXECUTE FUNCTION allow_receipted_source_artifact_purge();
CREATE TRIGGER extraction_artifacts_receipted_purge BEFORE UPDATE OR DELETE ON extraction_artifacts
FOR EACH ROW EXECUTE FUNCTION allow_receipted_source_artifact_purge();
CREATE TRIGGER rendered_page_tables_receipted_purge BEFORE UPDATE OR DELETE ON rendered_page_tables
FOR EACH ROW EXECUTE FUNCTION allow_receipted_source_artifact_purge();

-- Retain original provenance while permitting only the deletion marker whose
-- timestamp is sealed by a source purge receipt. Migration 029 stays intact.
CREATE OR REPLACE FUNCTION reject_source_document_original_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE purged_at text;
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'source document provenance is immutable'; END IF;
  IF OLD.id IS DISTINCT FROM NEW.id OR OLD.original_filename IS DISTINCT FROM NEW.original_filename
    OR OLD.media_type IS DISTINCT FROM NEW.media_type OR OLD.sha256 IS DISTINCT FROM NEW.sha256
    OR OLD.storage_path IS DISTINCT FROM NEW.storage_path OR OLD.source_rights IS DISTINCT FROM NEW.source_rights
    OR OLD.source_kind IS DISTINCT FROM NEW.source_kind OR OLD.captured_at IS DISTINCT FROM NEW.captured_at
    OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
    RAISE EXCEPTION 'source document provenance is immutable';
  END IF;
  IF OLD.metadata IS DISTINCT FROM NEW.metadata THEN
    SELECT deletion->>'deletedAt' INTO purged_at FROM source_purge_receipts WHERE source_document_id=OLD.id;
    IF purged_at IS NULL OR NEW.metadata IS DISTINCT FROM
      (OLD.metadata || jsonb_build_object('originalDeletedAt',purged_at)) THEN
      RAISE EXCEPTION 'source document deletion marker requires an exact purge receipt';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE TABLE source_automation_controls (
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
  state text NOT NULL DEFAULT 'active' CHECK(state IN ('active','suspended')),
  revision bigint NOT NULL DEFAULT 0 CHECK(revision>=0)
);
INSERT INTO source_automation_controls(singleton) VALUES(true);
CREATE FUNCTION rockingest_cycle_allowed(requested_run_id uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS(SELECT 1 FROM source_cycles c CROSS JOIN source_automation_controls a
    WHERE c.id=requested_run_id AND c.state='active' AND a.state='active'
      AND NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=c.source_document_id))
$$;
CREATE FUNCTION rockingest_automation_allowed() RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT state='active' FROM source_automation_controls WHERE singleton
$$;
CREATE TABLE source_automation_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  event_kind text NOT NULL CHECK(event_kind IN ('suspended','continued','ended_all')),
  revision bigint NOT NULL,
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_monitor_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  web_source_id uuid NOT NULL REFERENCES web_sources(id),
  event_kind text NOT NULL CHECK(event_kind IN ('suspended','continued')),
  evidence_revision text NOT NULL CHECK(evidence_revision ~ '^[a-f0-9]{64}$'),
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION register_source_cycle() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE prior record;
BEGIN
  IF EXISTS(SELECT 1 FROM source_retirements t WHERE t.source_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM source_purge_receipts p WHERE p.source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM web_snapshots sn JOIN source_retirements t ON t.source_id=sn.web_source_id
      WHERE sn.source_document_id=NEW.source_document_id) THEN
    RAISE EXCEPTION 'retired or purged source cannot start another processing cycle';
  END IF;
  FOR prior IN UPDATE source_cycles SET state='ended',ended_at=GREATEST(clock_timestamp(),created_at + interval '1 microsecond')
    WHERE source_document_id=NEW.source_document_id AND state<>'ended' RETURNING id,ended_at LOOP
    UPDATE ingestion_runs SET status='failed',error_message='superseded_by_new_cycle',completed_at=prior.ended_at
      WHERE id=prior.id AND status IN ('queued','processing');
    INSERT INTO source_cycle_events(cycle_id,event_kind,details,created_at)
      VALUES(prior.id,'ended',jsonb_build_object('reason','superseded_by_later_run','nextCycleId',NEW.id),prior.ended_at);
  END LOOP;
  INSERT INTO source_cycles(id,source_document_id,created_at)
  VALUES(NEW.id,NEW.source_document_id,NEW.created_at);
  INSERT INTO source_cycle_events(cycle_id,event_kind,created_at)
  VALUES(NEW.id,'started',NEW.created_at);
  RETURN NEW;
END $$;
CREATE TRIGGER ingestion_run_source_cycle AFTER INSERT ON ingestion_runs
FOR EACH ROW EXECUTE FUNCTION register_source_cycle();

DO $$ DECLARE relation text; BEGIN
  FOREACH relation IN ARRAY ARRAY['source_cycle_events','source_page_decisions',
    'source_refusal_diagnoses','source_batch_grouping_revisions','source_batch_retry_requests','source_batch_abandonments',
    'source_group_batches','source_group_attempts','source_group_retry_requests','source_group_abandonments',
    'source_copy_receipts','source_purge_receipts','source_purge_intents','source_retirements',
    'source_capture_removal_intents','source_capture_removal_receipts',
    'source_automation_events','source_monitor_events'] LOOP
    EXECUTE format('CREATE TRIGGER %I_immutable BEFORE UPDATE OR DELETE ON %I
      FOR EACH ROW EXECUTE FUNCTION protect_preparation_history()',relation,relation);
  END LOOP;
END $$;
