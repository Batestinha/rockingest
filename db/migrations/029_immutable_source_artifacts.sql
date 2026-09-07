-- Originals and rendered/captured evidence are an append-only record. Workflow
-- status may advance, and a web snapshot may acquire its source-document link
-- exactly once during capture finalization, but evidence bytes and metadata may
-- never be rewritten or deleted.

CREATE OR REPLACE FUNCTION reject_source_document_original_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'source document originals are immutable';
  END IF;

  IF OLD.id IS DISTINCT FROM NEW.id
     OR OLD.original_filename IS DISTINCT FROM NEW.original_filename
     OR OLD.media_type IS DISTINCT FROM NEW.media_type
     OR OLD.sha256 IS DISTINCT FROM NEW.sha256
     OR OLD.storage_path IS DISTINCT FROM NEW.storage_path
     OR OLD.source_rights IS DISTINCT FROM NEW.source_rights
     OR OLD.metadata IS DISTINCT FROM NEW.metadata
     OR OLD.source_kind IS DISTINCT FROM NEW.source_kind
     OR OLD.captured_at IS DISTINCT FROM NEW.captured_at
     OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
    RAISE EXCEPTION 'source document originals are immutable';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER source_documents_original_immutable
BEFORE UPDATE OR DELETE ON source_documents
FOR EACH ROW EXECUTE FUNCTION reject_source_document_original_mutation();

CREATE OR REPLACE FUNCTION reject_rendered_evidence_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' OR OLD IS DISTINCT FROM NEW THEN
    RAISE EXCEPTION 'rendered source evidence is immutable';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER source_pages_immutable
BEFORE UPDATE OR DELETE ON source_pages
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE TRIGGER source_assets_immutable
BEFORE UPDATE OR DELETE ON source_assets
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE TRIGGER extraction_artifacts_immutable
BEFORE UPDATE OR DELETE ON extraction_artifacts
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE TRIGGER rendered_page_tables_immutable
BEFORE UPDATE OR DELETE ON rendered_page_tables
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE OR REPLACE FUNCTION reject_web_snapshot_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'web snapshots are immutable';
  END IF;
  IF OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NEW;
  END IF;
  IF OLD.source_document_id IS NULL
     AND NEW.source_document_id IS NOT NULL
     AND (to_jsonb(OLD) - 'source_document_id') =
         (to_jsonb(NEW) - 'source_document_id') THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'web snapshots are immutable';
END;
$$;

CREATE TRIGGER web_snapshots_immutable
BEFORE UPDATE OR DELETE ON web_snapshots
FOR EACH ROW EXECUTE FUNCTION reject_web_snapshot_mutation();

CREATE TRIGGER web_snapshot_pages_immutable
BEFORE UPDATE OR DELETE ON web_snapshot_pages
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE TRIGGER web_page_versions_immutable
BEFORE UPDATE OR DELETE ON web_page_versions
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE OR REPLACE FUNCTION reject_web_source_identity_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'source containers with immutable evidence cannot be deleted';
  END IF;
  IF OLD.id IS DISTINCT FROM NEW.id
     OR OLD.start_url IS DISTINCT FROM NEW.start_url
     OR OLD.normalized_url IS DISTINCT FROM NEW.normalized_url
     OR OLD.source_rights IS DISTINCT FROM NEW.source_rights
     OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
    RAISE EXCEPTION 'web source identity and provenance are immutable';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER web_sources_identity_immutable
BEFORE UPDATE OR DELETE ON web_sources
FOR EACH ROW EXECUTE FUNCTION reject_web_source_identity_mutation();

COMMENT ON FUNCTION reject_rendered_evidence_mutation() IS
  'Allows exact idempotent no-op updates but rejects every evidence change and deletion.';
