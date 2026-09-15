-- All map/legend/place human review uses the subject revision and stamp authority in031.
CREATE TABLE place_evidence_items (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE RESTRICT,
  source_asset_id uuid REFERENCES source_assets(id) ON DELETE RESTRICT,
  extraction_artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  item_kind text NOT NULL CHECK (item_kind IN ('qr', 'coordinate', 'map_feature', 'legend', 'attribute', 'rating', 'pictogram', 'chart', 'georeferencing')),
  schema_version text NOT NULL,
  payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
  payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[a-f0-9]{64}$'),
  citation_ids text[] NOT NULL CHECK (cardinality(citation_ids) BETWEEN 1 AND 100),
  origin text NOT NULL CHECK (origin IN ('source_native', 'deterministic', 'codex_proposed', 'human_corrected')),
  actor_topomare_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_document_id, item_kind, payload_sha256),
  CHECK ((origin = 'human_corrected') = (actor_topomare_user_id IS NOT NULL))
);
CREATE INDEX place_evidence_items_source_idx ON place_evidence_items(source_document_id, item_kind, created_at DESC);
CREATE INDEX place_evidence_items_artifact_idx ON place_evidence_items(extraction_artifact_id);
CREATE TABLE place_interpretation_revision_items (
  subject_id uuid NOT NULL,
  revision integer NOT NULL,
  item_id uuid NOT NULL REFERENCES place_evidence_items(id) ON DELETE RESTRICT,
  disposition text NOT NULL CHECK (disposition IN ('accepted', 'rejected', 'unresolved')),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(subject_id, revision, item_id),
  FOREIGN KEY(subject_id, revision) REFERENCES review_subject_revisions(subject_id, revision) ON DELETE RESTRICT
);
CREATE TABLE evidence_computation_jobs (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  kind text NOT NULL CHECK (kind = 'affine_georeference'),
  subject_id uuid NOT NULL,
  expected_revision integer NOT NULL,
  request_json jsonb NOT NULL CHECK (jsonb_typeof(request_json) = 'object'),
  requested_by_user_id uuid NOT NULL,
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'succeeded', 'failed')),
  error_code text,
  artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 3),
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  completed_at timestamptz,
  FOREIGN KEY(subject_id, expected_revision) REFERENCES review_subject_revisions(subject_id, revision) ON DELETE RESTRICT,
  CHECK (state <> 'succeeded' OR (artifact_id IS NOT NULL AND completed_at IS NOT NULL))
);
CREATE INDEX evidence_computation_jobs_queue_idx ON evidence_computation_jobs(state, created_at) WHERE state IN ('queued', 'running');
CREATE TRIGGER place_evidence_items_immutable BEFORE UPDATE OR DELETE ON place_evidence_items
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();
CREATE TRIGGER place_interpretation_revision_items_immutable BEFORE UPDATE OR DELETE ON place_interpretation_revision_items
FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE FUNCTION reject_evidence_computation_input_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR OLD.id IS DISTINCT FROM NEW.id OR OLD.kind IS DISTINCT FROM NEW.kind
     OR OLD.subject_id IS DISTINCT FROM NEW.subject_id OR OLD.expected_revision IS DISTINCT FROM NEW.expected_revision
     OR OLD.request_json IS DISTINCT FROM NEW.request_json OR OLD.requested_by_user_id IS DISTINCT FROM NEW.requested_by_user_id
     OR OLD.created_at IS DISTINCT FROM NEW.created_at
     OR (OLD.state IN ('succeeded', 'failed') AND OLD IS DISTINCT FROM NEW) THEN
    RAISE EXCEPTION 'evidence computation inputs and terminal results are immutable';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER evidence_computation_inputs_immutable BEFORE UPDATE OR DELETE ON evidence_computation_jobs
FOR EACH ROW EXECUTE FUNCTION reject_evidence_computation_input_mutation();
