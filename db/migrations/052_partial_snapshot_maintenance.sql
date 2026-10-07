-- Root-operated cleanup is a machine action, never a Platform review or stamp.
-- The ordinary browser discard path keeps its existing actor requirement.
CREATE TABLE source_snapshot_maintenance_discards (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  web_source_id uuid NOT NULL REFERENCES web_sources(id),
  snapshot_id uuid NOT NULL UNIQUE REFERENCES web_snapshots(id),
  source_document_id uuid NOT NULL UNIQUE REFERENCES source_documents(id),
  source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[a-f0-9]{64}$'),
  retained_snapshot_id uuid NOT NULL REFERENCES web_snapshots(id),
  retained_document_id uuid NOT NULL REFERENCES source_documents(id),
  retained_sha256 text NOT NULL CHECK(retained_sha256 ~ '^[a-f0-9]{64}$'),
  operation_ref text NOT NULL CHECK(length(btrim(operation_ref)) BETWEEN 1 AND 200),
  actor_kind text NOT NULL DEFAULT 'machine' CHECK(actor_kind='machine'),
  reason text NOT NULL CHECK(reason='user_requested_partial_cleanup'),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK(snapshot_id<>retained_snapshot_id AND source_document_id<>retained_document_id)
);
CREATE TRIGGER source_snapshot_maintenance_discards_immutable BEFORE UPDATE OR DELETE
  ON source_snapshot_maintenance_discards FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
REVOKE ALL ON source_snapshot_maintenance_discards FROM PUBLIC;

CREATE FUNCTION validate_partial_snapshot_maintenance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM web_snapshots target JOIN source_documents d ON d.id=target.source_document_id
    JOIN web_snapshots retained ON retained.id=NEW.retained_snapshot_id
    JOIN source_documents keep ON keep.id=retained.source_document_id
    WHERE target.id=NEW.snapshot_id AND target.web_source_id=NEW.web_source_id
      AND target.source_document_id=NEW.source_document_id AND target.status='partial'
      AND d.sha256=NEW.source_sha256 AND target.archive_sha256=d.sha256
      AND retained.web_source_id=target.web_source_id AND retained.status='completed'
      AND retained.source_document_id=NEW.retained_document_id AND keep.sha256=NEW.retained_sha256
      AND retained.archive_sha256=keep.sha256 AND retained.page_count>target.page_count
      AND NOT (keep.metadata ? 'originalDeletedAt')
      AND NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=keep.id)
      AND NOT EXISTS(SELECT 1 FROM source_retirements r WHERE r.source_id=target.web_source_id))
    OR EXISTS(SELECT 1 FROM topo_export_approvals WHERE source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM document_final_stamps WHERE source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM source_page_decisions p JOIN source_cycles c ON c.id=p.cycle_id
      WHERE c.source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM submission_batches b JOIN document_final_stamps s ON s.id=b.document_stamp_id
      WHERE s.source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM topo_record_jobs WHERE source_document_id=NEW.source_document_id)
  THEN RAISE EXCEPTION 'maintenance cleanup requires an unreviewed partial snapshot and a retained complete snapshot'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER source_snapshot_maintenance_discards_valid BEFORE INSERT ON source_snapshot_maintenance_discards
  FOR EACH ROW EXECUTE FUNCTION validate_partial_snapshot_maintenance();

ALTER TABLE source_purge_intents DROP CONSTRAINT source_purge_intents_reason_check;
ALTER TABLE source_purge_intents DROP CONSTRAINT source_purge_intents_check;
ALTER TABLE source_purge_intents ADD CONSTRAINT source_purge_intents_reason_check
  CHECK(reason IN('completed','admin_removed','snapshot_discarded','maintenance_discarded'));
ALTER TABLE source_purge_intents ADD CONSTRAINT source_purge_intents_actor_check
  CHECK((reason='maintenance_discarded' AND actor_user_id IS NULL)
    OR (reason<>'maintenance_discarded' AND (reason='completed' OR actor_user_id IS NOT NULL)));
ALTER TABLE source_purge_receipts DROP CONSTRAINT source_purge_receipts_reason_check;
ALTER TABLE source_purge_receipts DROP CONSTRAINT source_purge_receipts_check;
ALTER TABLE source_purge_receipts ADD CONSTRAINT source_purge_receipts_reason_check
  CHECK(reason IN('completed','admin_removed','snapshot_discarded','maintenance_discarded'));
ALTER TABLE source_purge_receipts ADD CONSTRAINT source_purge_receipts_actor_check
  CHECK((reason='maintenance_discarded' AND actor_user_id IS NULL)
    OR (reason<>'maintenance_discarded' AND (reason='completed' OR actor_user_id IS NOT NULL)));

CREATE FUNCTION validate_maintenance_purge() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.reason='maintenance_discarded' AND (
    NEW.actor_user_id IS NOT NULL OR NOT EXISTS(SELECT 1 FROM source_snapshot_maintenance_discards m
      JOIN source_documents d ON d.id=m.source_document_id
      WHERE m.source_document_id=NEW.source_document_id AND d.sha256=m.source_sha256)
    OR EXISTS(SELECT 1 FROM source_cycles WHERE source_document_id=NEW.source_document_id AND state<>'ended')
    OR EXISTS(SELECT 1 FROM topo_export_approvals WHERE source_document_id=NEW.source_document_id)
    OR EXISTS(SELECT 1 FROM document_final_stamps WHERE source_document_id=NEW.source_document_id)
  ) THEN RAISE EXCEPTION 'maintenance purge requires its immutable machine cleanup record and ended cycles'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER source_purge_intents_maintenance_valid BEFORE INSERT ON source_purge_intents
  FOR EACH ROW EXECUTE FUNCTION validate_maintenance_purge();
CREATE TRIGGER source_purge_receipts_maintenance_valid BEFORE INSERT ON source_purge_receipts
  FOR EACH ROW EXECUTE FUNCTION validate_maintenance_purge();

-- Only the database maintenance identities can create the authorization record.
-- Application identities can inspect it for native purge validation.
DO $$ DECLARE role_name text; BEGIN
  FOREACH role_name IN ARRAY ARRAY['climbing_api','climbing_runtime'] LOOP
    IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
      EXECUTE format('REVOKE ALL ON source_snapshot_maintenance_discards FROM %I',role_name);
      EXECUTE format('GRANT SELECT ON source_snapshot_maintenance_discards TO %I',role_name);
    END IF;
  END LOOP;
END $$;
REVOKE ALL ON FUNCTION validate_partial_snapshot_maintenance(),validate_maintenance_purge() FROM PUBLIC;

-- A discarded capture keeps its immutable snapshot and original document
-- binding in the maintenance record. Once native deletion is receipted, its
-- live document link can be removed so older APIs select the retained capture.
-- No captured bytes, hashes, timestamps, page links or approvals are rewritten.
CREATE OR REPLACE FUNCTION reject_web_snapshot_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'web snapshots are immutable'; END IF;
  IF OLD IS NOT DISTINCT FROM NEW THEN RETURN NEW; END IF;
  IF OLD.source_document_id IS NOT NULL AND NEW.source_document_id IS NULL
    AND (to_jsonb(OLD)-'source_document_id')=(to_jsonb(NEW)-'source_document_id')
    AND EXISTS(SELECT 1 FROM source_snapshot_maintenance_discards m
      JOIN source_purge_receipts p ON p.source_document_id=m.source_document_id
      WHERE m.snapshot_id=OLD.id AND m.source_document_id=OLD.source_document_id
        AND m.source_sha256=OLD.archive_sha256 AND p.reason='maintenance_discarded'
        AND p.actor_user_id IS NULL)
  THEN RETURN NEW; END IF;
  IF OLD.source_document_id IS NULL AND NEW.source_document_id IS NOT NULL
    AND (to_jsonb(OLD)-'source_document_id')=(to_jsonb(NEW)-'source_document_id')
    AND NOT EXISTS(SELECT 1 FROM source_snapshot_maintenance_discards WHERE snapshot_id=OLD.id)
  THEN RETURN NEW; END IF;
  RAISE EXCEPTION 'web snapshots are immutable';
END $$;
