-- Recognized QR short links use the existing restricted capture worker. These
-- requests are source evidence, never monitored guidebooks or human decisions.
CREATE TABLE qr_capture_requests (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  qr_artifact_id uuid NOT NULL REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  qr_item_index integer NOT NULL CHECK (qr_item_index BETWEEN 0 AND 63),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE RESTRICT,
  request_json jsonb NOT NULL CHECK (jsonb_typeof(request_json)='object' AND octet_length(request_json::text)<=16384),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','succeeded','failed')),
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 3),
  available_at timestamptz NOT NULL DEFAULT now(),
  claim_token uuid,
  lease_expires_at timestamptz,
  result_artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(qr_artifact_id,qr_item_index),
  CHECK ((state='running')=(claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CHECK ((state='succeeded')=(result_artifact_id IS NOT NULL))
);
CREATE INDEX qr_capture_requests_pending_idx ON qr_capture_requests(available_at,created_at,id) WHERE state IN ('queued','running');

CREATE FUNCTION validate_qr_capture_request() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE artifact extraction_artifacts%ROWTYPE; item jsonb; document_id uuid; expected jsonb; raw_url text;
BEGIN
  SELECT * INTO artifact FROM extraction_artifacts WHERE id=NEW.qr_artifact_id;
  SELECT source_document_id INTO document_id FROM ingestion_runs WHERE id=artifact.ingestion_run_id;
  item := artifact.payload->'items'->NEW.qr_item_index;
  IF artifact.artifact_type IS DISTINCT FROM 'qr_observations_v1' OR item IS NULL
    OR item->'decoded' IS DISTINCT FROM 'true'::jsonb
    OR item#>>'{location,status}' IS DISTINCT FROM 'capture_required'
    OR item#>>'{location,semantics}' IS DISTINCT FROM 'shortened_map_link'
    OR NEW.ingestion_run_id IS DISTINCT FROM artifact.ingestion_run_id
    OR NEW.source_page_id IS DISTINCT FROM artifact.source_page_id
    OR NEW.source_document_id IS DISTINCT FROM document_id THEN
    RAISE EXCEPTION 'QR capture request must bind an immutable decoded short-link observation';
  END IF;
  raw_url := convert_from(decode(item->>'rawPayloadBase64','base64'),'UTF8');
  IF raw_url IS DISTINCT FROM item#>>'{location,captureUrl}' OR octet_length(raw_url)>8192
    OR raw_url !~ '^https?://(maps\.app\.goo\.gl|goo\.gl|g\.co)(/|$)'
    OR encode(digest(convert_to(raw_url,'UTF8'),'sha256'),'hex') IS DISTINCT FROM item->>'payloadSha256' THEN
    RAISE EXCEPTION 'QR capture URL and payload digest must match exact decoded source bytes';
  END IF;
  expected := jsonb_build_object('schemaVersion','rockingest-qr-capture-request.v1',
    'sourceArtifactId',NEW.qr_artifact_id,'itemIndex',NEW.qr_item_index,
    'sourceDocumentId',NEW.source_document_id,'sourcePageId',NEW.source_page_id,'ingestionRunId',NEW.ingestion_run_id,
    'requestedUrl',raw_url,'payloadSha256',item->>'payloadSha256');
  IF NEW.request_json IS DISTINCT FROM expected OR NEW.state<>'queued' OR NEW.attempt_count<>0
    OR NEW.result_artifact_id IS NOT NULL OR NEW.claim_token IS NOT NULL THEN
    RAISE EXCEPTION 'QR capture request payload or initial state is invalid';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER qr_capture_requests_source_binding BEFORE INSERT ON qr_capture_requests
  FOR EACH ROW EXECUTE FUNCTION validate_qr_capture_request();

CREATE FUNCTION guard_qr_capture_request_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' OR NEW.id IS DISTINCT FROM OLD.id OR NEW.qr_artifact_id IS DISTINCT FROM OLD.qr_artifact_id
    OR NEW.qr_item_index IS DISTINCT FROM OLD.qr_item_index OR NEW.ingestion_run_id IS DISTINCT FROM OLD.ingestion_run_id
    OR NEW.source_document_id IS DISTINCT FROM OLD.source_document_id OR NEW.source_page_id IS DISTINCT FROM OLD.source_page_id
    OR NEW.request_json IS DISTINCT FROM OLD.request_json OR NEW.created_at IS DISTINCT FROM OLD.created_at
    OR (OLD.state IN ('succeeded','failed') AND NEW IS DISTINCT FROM OLD)
    OR (OLD.state='queued' AND NEW.state='running' AND NEW.attempt_count<>OLD.attempt_count+1)
    OR (NOT (OLD.state='queued' AND NEW.state='running') AND NEW.attempt_count<>OLD.attempt_count)
    OR (OLD.state<>NEW.state AND NOT ((OLD.state='queued' AND NEW.state='running')
      OR (OLD.state='running' AND NEW.state IN ('queued','succeeded','failed')))) THEN
    RAISE EXCEPTION 'QR capture identity, finite attempts and terminal evidence are immutable';
  END IF;
  IF NEW.state='succeeded' AND NOT EXISTS(SELECT 1 FROM extraction_artifacts a
      WHERE a.id=NEW.result_artifact_id AND a.ingestion_run_id=NEW.ingestion_run_id AND a.source_page_id=NEW.source_page_id
        AND a.artifact_type='qr_capture_observation_v1' AND a.payload->>'captureRequestId'=NEW.id::text) THEN
    RAISE EXCEPTION 'QR capture result must bind this exact source request';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER qr_capture_requests_identity_immutable BEFORE UPDATE OR DELETE ON qr_capture_requests
  FOR EACH ROW EXECUTE FUNCTION guard_qr_capture_request_update();

CREATE TABLE qr_capture_attempts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  request_id uuid NOT NULL REFERENCES qr_capture_requests(id) ON DELETE RESTRICT,
  attempt_number integer NOT NULL CHECK (attempt_number BETWEEN 1 AND 3),
  state text NOT NULL CHECK (state IN ('succeeded','failed')),
  artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE RESTRICT,
  capture_manifest_sha256 text CHECK (capture_manifest_sha256 ~ '^[a-f0-9]{64}$'),
  capture_manifest_storage_path text,
  capture_json jsonb NOT NULL CHECK (jsonb_typeof(capture_json)='object' AND octet_length(capture_json::text)<=262144),
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(request_id,attempt_number),
  CHECK ((capture_manifest_sha256 IS NULL)=(capture_manifest_storage_path IS NULL)),
  CHECK (state<>'succeeded' OR (artifact_id IS NOT NULL AND capture_manifest_sha256 IS NOT NULL))
);
CREATE TRIGGER qr_capture_attempts_immutable BEFORE UPDATE OR DELETE ON qr_capture_attempts
  FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

CREATE FUNCTION validate_qr_capture_attempt() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE request qr_capture_requests%ROWTYPE;
BEGIN
  SELECT * INTO request FROM qr_capture_requests WHERE id=NEW.request_id FOR UPDATE;
  IF request.state IS DISTINCT FROM 'running' OR NEW.attempt_number IS DISTINCT FROM request.attempt_count
    OR (NEW.artifact_id IS NULL AND (NEW.error_code IS DISTINCT FROM 'lease_expired' OR request.lease_expires_at>now())) THEN
    RAISE EXCEPTION 'QR attempt must record the current bounded claim';
  END IF;
  IF NEW.artifact_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM extraction_artifacts a WHERE a.id=NEW.artifact_id
      AND a.ingestion_run_id=request.ingestion_run_id AND a.source_page_id=request.source_page_id
      AND a.artifact_type='qr_capture_observation_v1' AND a.payload->>'captureRequestId'=request.id::text
      AND a.payload->>'captureAttemptId'=NEW.id::text) THEN
    RAISE EXCEPTION 'QR attempt must bind the exact derived source artifact';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER qr_capture_attempts_source_binding BEFORE INSERT ON qr_capture_attempts
  FOR EACH ROW EXECUTE FUNCTION validate_qr_capture_attempt();
