-- Source assets and all machine/human evidence remain immutable. Human Asset
-- and Mapping stamps use the generic review-subject revisions added in 031.
CREATE TABLE source_asset_evidence (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_asset_id uuid NOT NULL UNIQUE REFERENCES source_assets(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  source_page_id uuid REFERENCES source_pages(id),
  sha256 text NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
  original_sha256 text NOT NULL CHECK (original_sha256 ~ '^[a-f0-9]{64}$'),
  byte_size bigint NOT NULL CHECK (byte_size > 0 AND byte_size <= 10000000000),
  width integer NOT NULL CHECK (width > 0 AND width <= 65535),
  height integer NOT NULL CHECK (height > 0 AND height <= 65535),
  orientation_degrees integer NOT NULL CHECK (orientation_degrees IN (0,90,180,270)),
  source_to_crop jsonb NOT NULL CHECK (jsonb_typeof(source_to_crop) = 'array' AND jsonb_array_length(source_to_crop) = 6),
  source_locator jsonb NOT NULL CHECK (jsonb_typeof(source_locator) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (ingestion_run_id, source_page_id, sha256, source_to_crop)
);
CREATE INDEX source_asset_evidence_document_idx ON source_asset_evidence (source_document_id, source_page_id, id);

-- The Catalog decoder includes its pinned native libraries in its identity.
-- Python extraction does not impersonate that decoder. Before stamping an asset
-- the shared bounded decoder adds an attestation of the exact immutable bytes.
CREATE TABLE source_asset_pixel_attestations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  source_asset_id uuid NOT NULL REFERENCES source_assets(id),
  sha256 text NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
  canonical_pixel_sha256 text NOT NULL CHECK (canonical_pixel_sha256 ~ '^[a-f0-9]{64}$'),
  pixel_decoder_sha256 text NOT NULL CHECK (pixel_decoder_sha256 ~ '^[a-f0-9]{64}$'),
  mime_type text NOT NULL CHECK (mime_type IN ('image/png','image/jpeg','image/webp')),
  byte_size bigint NOT NULL CHECK (byte_size > 0 AND byte_size <= 67108864),
  width integer NOT NULL CHECK (width > 0 AND width <= 65535),
  height integer NOT NULL CHECK (height > 0 AND height <= 65535),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_asset_id, pixel_decoder_sha256),
  CHECK (width::bigint * height::bigint <= 25000000)
);

CREATE TABLE ocr_adjudications (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  region_id text NOT NULL CHECK (length(region_id) BETWEEN 1 AND 200),
  runtime_review_id uuid NOT NULL REFERENCES llm_runtime_reviews(id),
  sequence integer NOT NULL CHECK (sequence >= 1 AND sequence <= 16),
  action text NOT NULL CHECK (action IN ('retain','suppress','retry_with_recipe','select_hypothesis','ai_transcription','uncertain')),
  retry_attempt integer NOT NULL DEFAULT 0 CHECK (retry_attempt BETWEEN 0 AND 2),
  crop_sha256 text NOT NULL CHECK (crop_sha256 ~ '^[a-f0-9]{64}$'),
  payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (ingestion_run_id, source_page_id, region_id, sequence),
  UNIQUE (runtime_review_id, region_id)
);
CREATE INDEX ocr_adjudications_page_idx ON ocr_adjudications (ingestion_run_id, source_page_id, region_id, sequence DESC);

CREATE TABLE ocr_retry_jobs (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  adjudication_id uuid NOT NULL UNIQUE REFERENCES ocr_adjudications(id),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','succeeded','failed')),
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 3),
  artifact_id uuid REFERENCES extraction_artifacts(id),
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  completed_at timestamptz
);
CREATE INDEX ocr_retry_jobs_queued_idx ON ocr_retry_jobs (created_at,id) WHERE state='queued';
CREATE FUNCTION reject_ocr_retry_identity_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' OR OLD.id IS DISTINCT FROM NEW.id OR OLD.adjudication_id IS DISTINCT FROM NEW.adjudication_id
     OR OLD.created_at IS DISTINCT FROM NEW.created_at OR (OLD.state IN ('succeeded','failed') AND OLD IS DISTINCT FROM NEW) THEN
    RAISE EXCEPTION 'OCR retry identity and terminal records are immutable';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER ocr_retry_jobs_identity_immutable BEFORE UPDATE OR DELETE ON ocr_retry_jobs
  FOR EACH ROW EXECUTE FUNCTION reject_ocr_retry_identity_mutation();

CREATE TRIGGER source_asset_evidence_immutable BEFORE UPDATE OR DELETE ON source_asset_evidence
  FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();
CREATE TRIGGER source_asset_pixel_attestations_immutable BEFORE UPDATE OR DELETE ON source_asset_pixel_attestations
  FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();
CREATE TRIGGER ocr_adjudications_immutable BEFORE UPDATE OR DELETE ON ocr_adjudications
  FOR EACH ROW EXECUTE FUNCTION reject_rendered_evidence_mutation();

-- Claimers in Python and TypeScript apply this same database predicate. A
-- failed review remains a visible blocker instead of allowing premature review.
CREATE FUNCTION rockingest_page_adjudications_complete(run_id uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM ingestion_runs r WHERE r.id = run_id AND r.status = 'completed')
     AND NOT EXISTS (
       SELECT 1 FROM (
         SELECT DISTINCT ON (j.resource_type,j.resource_id) j.state
         FROM codex_jobs j WHERE j.workload='runtime_review'
           AND (j.input_json->>'ingestionRunId')=run_id::text
         ORDER BY j.resource_type,j.resource_id,j.created_at DESC,j.id DESC
       ) latest WHERE latest.state <> 'succeeded'
     )
     AND NOT EXISTS (
       SELECT 1 FROM extraction_artifacts a,
         LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(a.payload->'regions') = 'array'
           THEN a.payload->'regions' ELSE '[]'::jsonb END) region
       WHERE a.ingestion_run_id = run_id AND a.artifact_type = 'ocr_region_set_v2'
         AND NOT EXISTS (
           SELECT 1 FROM ocr_adjudications o
           WHERE o.ingestion_run_id = run_id AND o.source_page_id = a.source_page_id
             AND o.region_id = region->>'regionId'
             AND o.sequence = (SELECT max(last_o.sequence) FROM ocr_adjudications last_o
               WHERE last_o.ingestion_run_id = o.ingestion_run_id AND last_o.source_page_id = o.source_page_id
                 AND last_o.region_id = o.region_id)
             AND o.action <> 'retry_with_recipe'
         )
     );
$$;
