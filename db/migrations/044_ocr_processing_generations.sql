-- OCR repair is versioned evidence. Provisional revisions cannot be stamped.
CREATE TABLE ocr_stack_manifests (
  sha256 text PRIMARY KEY CHECK (sha256 ~ '^[a-f0-9]{64}$'),
  manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest)='object' AND manifest->>'sha256'=sha256),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE processing_generations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_document_id uuid NOT NULL REFERENCES workspace_documents(id),
  ordinal integer NOT NULL CHECK (ordinal>0),
  state text NOT NULL CHECK(state IN('provisional','testing_improvement','finalizing','final','needs_review','superseded')),
  input_source_document_id uuid REFERENCES source_documents(id),
  input_capture_id uuid REFERENCES source_captures(id),
  final_source_document_id uuid REFERENCES source_documents(id),
  ocr_stack_sha256 text REFERENCES ocr_stack_manifests(sha256),
  blockers jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(blockers)='array'),
  legacy boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  finalized_at timestamptz,
  UNIQUE(workspace_document_id,ordinal),
  CHECK (input_source_document_id IS NOT NULL OR input_capture_id IS NOT NULL),
  CHECK (state NOT IN('final','needs_review') OR (final_source_document_id IS NOT NULL AND finalized_at IS NOT NULL))
);
CREATE UNIQUE INDEX processing_generation_live ON processing_generations(workspace_document_id)
  WHERE state IN('provisional','testing_improvement','finalizing');
CREATE INDEX processing_generation_current ON processing_generations(workspace_document_id,ordinal DESC)
  WHERE state IN('final','needs_review');

ALTER TABLE source_versions ADD COLUMN generation_id uuid REFERENCES processing_generations(id);
ALTER TABLE source_versions ADD COLUMN revision_role text CHECK(revision_role IN('input','provisional','final'));
ALTER TABLE source_captures ADD COLUMN processing_generation_id uuid REFERENCES processing_generations(id);

CREATE OR REPLACE FUNCTION protect_capture_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'capture receipts are retained'; END IF;
  IF (to_jsonb(OLD)-ARRAY['state','source_document_id','workspace_document_id','processing_generation_id','deletion_state','deletion_receipt','updated_at']) IS DISTINCT FROM
     (to_jsonb(NEW)-ARRAY['state','source_document_id','workspace_document_id','processing_generation_id','deletion_state','deletion_receipt','updated_at']) OR
     (OLD.state IN ('promoted','expanded','cancelled') AND (OLD.state,OLD.source_document_id,OLD.workspace_document_id,OLD.processing_generation_id) IS DISTINCT FROM
       (NEW.state,NEW.source_document_id,NEW.workspace_document_id,NEW.processing_generation_id)) OR
     (OLD.processing_generation_id IS NOT NULL AND OLD.processing_generation_id IS DISTINCT FROM NEW.processing_generation_id) OR
     (OLD.deletion_receipt IS NOT NULL AND OLD.deletion_receipt IS DISTINCT FROM NEW.deletion_receipt) THEN
    RAISE EXCEPTION 'capture identity and terminal receipts are immutable';
  END IF;
  RETURN NEW;
END; $$;

-- Existing version chains are frozen as one accepted legacy generation. This
-- records membership without changing source identities or prior approvals.
DO $$ DECLARE item record; workspace_id uuid; BEGIN
  FOR item IN SELECT d.id,d.created_at FROM source_documents d WHERE NOT EXISTS(
    SELECT 1 FROM source_versions v WHERE v.source_document_id=d.id) LOOP
    INSERT INTO workspace_documents(created_at) VALUES(item.created_at) RETURNING id INTO workspace_id;
    INSERT INTO source_versions(workspace_document_id,source_document_id,created_at)
      VALUES(workspace_id,item.id,item.created_at);
  END LOOP;
END $$;
INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_source_document_id,
  final_source_document_id,legacy,created_at,finalized_at)
SELECT workspace_document_id,1,'final',
  (array_agg(source_document_id ORDER BY created_at,id))[1],
  (array_agg(source_document_id ORDER BY created_at DESC,id DESC))[1],true,
  min(created_at),max(created_at)
FROM source_versions GROUP BY workspace_document_id;

CREATE TABLE processing_generation_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  generation_id uuid NOT NULL REFERENCES processing_generations(id),
  source_version_id uuid NOT NULL REFERENCES source_versions(id),
  role text NOT NULL CHECK(role IN('input','provisional','final')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(generation_id,source_version_id)
);
INSERT INTO processing_generation_revisions(generation_id,source_version_id,role,created_at)
SELECT g.id,v.id,CASE WHEN v.source_document_id=g.final_source_document_id THEN 'final'
  WHEN v.source_document_id=g.input_source_document_id THEN 'input' ELSE 'provisional' END,v.created_at
FROM source_versions v JOIN processing_generations g ON g.workspace_document_id=v.workspace_document_id AND g.legacy;

CREATE TABLE verified_extraction_expectations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  generation_id uuid NOT NULL REFERENCES processing_generations(id),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  region_id text NOT NULL CHECK(length(region_id) BETWEEN 1 AND 200),
  crop_sha256 text NOT NULL CHECK(crop_sha256 ~ '^[a-f0-9]{64}$'),
  bounding_box jsonb NOT NULL CHECK(jsonb_typeof(bounding_box)='object'),
  extraction_version text NOT NULL CHECK(length(extraction_version) BETWEEN 1 AND 200),
  expectation_kind text NOT NULL CHECK(expectation_kind IN('ocr_text','table_cells','exclusion')),
  expected jsonb NOT NULL CHECK(jsonb_typeof(expected)='object' AND expected<>'{}'::jsonb),
  verification_state text NOT NULL CHECK(verification_state IN('machine_verified','human_review_required','human_confirmed','rejected')),
  machine_verification jsonb,
  human_actor_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (machine_verification IS NULL OR jsonb_typeof(machine_verification)='object'),
  CHECK ((verification_state='machine_verified' AND machine_verification IS NOT NULL AND human_actor_user_id IS NULL)
    OR (verification_state='human_review_required' AND human_actor_user_id IS NULL)
    OR (verification_state='human_confirmed' AND human_actor_user_id IS NOT NULL)
    OR verification_state='rejected'),
  UNIQUE(generation_id,source_page_id,region_id,expectation_kind,crop_sha256)
);

CREATE TABLE quality_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  generation_id uuid NOT NULL REFERENCES processing_generations(id),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  region_id text NOT NULL CHECK(length(region_id) BETWEEN 1 AND 200),
  ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 2),
  effective_fingerprint text NOT NULL CHECK(effective_fingerprint ~ '^[a-f0-9]{64}$'),
  effective_input jsonb NOT NULL CHECK(jsonb_typeof(effective_input)='object'),
  state text NOT NULL CHECK(state IN('testing','passed','failed','cancelled')),
  created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  UNIQUE(generation_id,source_page_id,region_id,ordinal),
  UNIQUE(generation_id,source_page_id,region_id,effective_fingerprint)
);

CREATE TABLE ocr_improvement_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  receipt_sha256 text NOT NULL UNIQUE CHECK(receipt_sha256 ~ '^[a-f0-9]{64}$'),
  generation_id uuid NOT NULL REFERENCES processing_generations(id),
  quality_attempt_id uuid NOT NULL UNIQUE REFERENCES quality_attempts(id),
  ocr_stack_sha256 text NOT NULL REFERENCES ocr_stack_manifests(sha256),
  effective_recipe jsonb NOT NULL CHECK(jsonb_typeof(effective_recipe)='object'),
  expectation_ids uuid[] NOT NULL CHECK(cardinality(expectation_ids)>0),
  baseline_result jsonb NOT NULL CHECK(baseline_result->>'passed'='false'),
  replacement_result jsonb NOT NULL CHECK(replacement_result->>'passed'='true' AND replacement_result->>'changedEvidence'='true'),
  regression_result jsonb NOT NULL CHECK(regression_result->>'positivePassed'='true' AND regression_result->>'negativePassed'='true'
    AND jsonb_typeof(regression_result->'triggerSourceDocumentId')='string'
    AND jsonb_typeof(regression_result->'heldOutSourceDocumentIds')='array'
    AND jsonb_array_length(regression_result->'heldOutSourceDocumentIds')>=2
    AND NOT (regression_result->'heldOutSourceDocumentIds' ? (regression_result->>'triggerSourceDocumentId'))),
  deployment_identity jsonb NOT NULL CHECK(jsonb_typeof(deployment_identity)='object'),
  state text NOT NULL CHECK(state IN('tested','deployed','rejected','stale')),
  created_at timestamptz NOT NULL DEFAULT now(),
  deployed_at timestamptz,
  CHECK(state<>'deployed' OR deployed_at IS NOT NULL)
);

CREATE TABLE source_finalization_checkpoints (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  generation_id uuid NOT NULL REFERENCES processing_generations(id),
  phase text NOT NULL CHECK(phase IN('assembly','source_validation','final_extraction','publication')),
  source_sha256 text CHECK(source_sha256 IS NULL OR source_sha256 ~ '^[a-f0-9]{64}$'),
  evidence jsonb NOT NULL CHECK(jsonb_typeof(evidence)='object'),
  passed boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(generation_id,phase)
);

ALTER TABLE ocr_retry_jobs ADD COLUMN quality_attempt_id uuid REFERENCES quality_attempts(id);
ALTER TABLE ocr_retry_jobs ADD COLUMN improvement_receipt_id uuid REFERENCES ocr_improvement_receipts(id);
ALTER TABLE parser_feedback_links ADD COLUMN expectation_id uuid REFERENCES verified_extraction_expectations(id);
ALTER TABLE source_cleanup_receipts ADD COLUMN ocr_stack_sha256 text REFERENCES ocr_stack_manifests(sha256);
ALTER TABLE source_cleanup_receipts ADD COLUMN final_extraction jsonb;

-- New generations and every new evidence object are append-only. Mutable job
-- state remains protected by its existing identity trigger.
DO $$ DECLARE relation text; BEGIN
  FOREACH relation IN ARRAY ARRAY['ocr_stack_manifests','processing_generation_revisions',
    'verified_extraction_expectations','ocr_improvement_receipts','source_finalization_checkpoints'] LOOP
    EXECUTE format('CREATE TRIGGER immutable_ocr_generation_evidence BEFORE UPDATE OR DELETE ON %I
      FOR EACH ROW EXECUTE FUNCTION protect_preparation_history()',relation);
  END LOOP;
END $$;

CREATE FUNCTION protect_processing_generation_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' OR (to_jsonb(OLD)-ARRAY['state','final_source_document_id','ocr_stack_sha256','blockers','finalized_at']) IS DISTINCT FROM
    (to_jsonb(NEW)-ARRAY['state','final_source_document_id','ocr_stack_sha256','blockers','finalized_at']) OR
    OLD.state IN('final','needs_review','superseded') THEN
    RAISE EXCEPTION 'processing generation identity or terminal state is immutable';
  END IF;
  IF OLD.state<>NEW.state AND NOT (
    (OLD.state='provisional' AND NEW.state IN('testing_improvement','finalizing','superseded')) OR
    (OLD.state='testing_improvement' AND NEW.state IN('provisional','finalizing','superseded')) OR
    (OLD.state='finalizing' AND NEW.state IN('final','needs_review','superseded'))
  ) THEN
    RAISE EXCEPTION 'invalid processing generation state transition';
  END IF;
  IF NEW.state IN('final','needs_review') AND NOT EXISTS(
    SELECT 1 FROM source_finalization_checkpoints c WHERE c.generation_id=NEW.id
    GROUP BY c.generation_id HAVING bool_and(c.passed) AND count(DISTINCT c.phase)=4) THEN
    RAISE EXCEPTION 'all source finalization checkpoints must pass';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER processing_generation_identity BEFORE UPDATE OR DELETE ON processing_generations
  FOR EACH ROW EXECUTE FUNCTION protect_processing_generation_identity();

CREATE FUNCTION protect_quality_attempt_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' OR (to_jsonb(OLD)-ARRAY['state','completed_at']) IS DISTINCT FROM
    (to_jsonb(NEW)-ARRAY['state','completed_at']) OR OLD.state<>'testing' OR
    NEW.state NOT IN('passed','failed','cancelled') OR NEW.completed_at IS NULL THEN
    RAISE EXCEPTION 'quality attempt identity or terminal state is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER quality_attempt_identity BEFORE UPDATE OR DELETE ON quality_attempts
  FOR EACH ROW EXECUTE FUNCTION protect_quality_attempt_identity();

CREATE FUNCTION validate_improvement_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE attempt quality_attempts%ROWTYPE; generation processing_generations%ROWTYPE;
BEGIN
  SELECT * INTO attempt FROM quality_attempts WHERE id=NEW.quality_attempt_id;
  SELECT * INTO generation FROM processing_generations WHERE id=NEW.generation_id;
  IF attempt.id IS NULL OR attempt.state<>'passed' OR attempt.generation_id<>NEW.generation_id
    OR generation.ocr_stack_sha256 IS DISTINCT FROM NEW.ocr_stack_sha256
    OR attempt.effective_input->'effectiveRecipe' IS DISTINCT FROM NEW.effective_recipe THEN
    RAISE EXCEPTION 'improvement receipt does not bind a passed exact attempt and OCR stack';
  END IF;
  IF EXISTS(SELECT 1 FROM unnest(NEW.expectation_ids) expected_id
    LEFT JOIN verified_extraction_expectations expected ON expected.id=expected_id
    WHERE expected.id IS NULL OR expected.generation_id<>NEW.generation_id
      OR expected.verification_state NOT IN('machine_verified','human_confirmed')) THEN
    RAISE EXCEPTION 'improvement receipt expectation is missing, ambiguous or belongs to another generation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER improvement_receipt_verified BEFORE INSERT ON ocr_improvement_receipts
  FOR EACH ROW EXECUTE FUNCTION validate_improvement_receipt();

CREATE FUNCTION enforce_quality_retry_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE receipt ocr_improvement_receipts%ROWTYPE; attempt quality_attempts%ROWTYPE;
BEGIN
  IF NEW.quality_attempt_id IS NULL THEN
    -- Rows predating this trigger remain readable; every new row is bound.
    RAISE EXCEPTION 'quality attempt binding required';
  END IF;
  SELECT * INTO attempt FROM quality_attempts WHERE id=NEW.quality_attempt_id;
  IF attempt.id IS NULL OR attempt.state<>'testing' THEN RAISE EXCEPTION 'quality attempt is not claimable'; END IF;
  IF NEW.improvement_receipt_id IS NOT NULL THEN
    SELECT * INTO receipt FROM ocr_improvement_receipts WHERE id=NEW.improvement_receipt_id;
    IF receipt.id IS NULL OR receipt.generation_id<>attempt.generation_id
      OR NOT (receipt.state='deployed' OR (receipt.state='tested' AND receipt.deployment_identity->>'reuse'='available_recipe'))
      OR receipt.effective_recipe IS DISTINCT FROM attempt.effective_input->'effectiveRecipe' THEN
      RAISE EXCEPTION 'improvement receipt is stale or unrelated';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER ocr_retry_requires_attempt BEFORE INSERT ON ocr_retry_jobs
  FOR EACH ROW EXECUTE FUNCTION enforce_quality_retry_receipt();

-- Final Stamp review hashes now include these rows through the API projection;
-- any generation/evidence mutation also advances the existing review epoch.
CREATE FUNCTION advance_generation_review_epoch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE document_id uuid;
BEGIN
  FOR document_id IN SELECT DISTINCT source_document_id FROM source_versions
    WHERE workspace_document_id=NEW.workspace_document_id LOOP
    INSERT INTO document_review_epochs(source_document_id,epoch) VALUES(document_id,1)
      ON CONFLICT(source_document_id) DO UPDATE SET epoch=document_review_epochs.epoch+1;
  END LOOP;
  RETURN NULL;
END $$;
CREATE TRIGGER document_review_generation_changed AFTER INSERT OR UPDATE ON processing_generations
  FOR EACH ROW EXECUTE FUNCTION advance_generation_review_epoch();

CREATE FUNCTION advance_generation_evidence_review_epoch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE document_id uuid; workspace_id uuid;
BEGIN
  SELECT workspace_document_id INTO workspace_id FROM processing_generations WHERE id=NEW.generation_id;
  FOR document_id IN SELECT DISTINCT source_document_id FROM source_versions
    WHERE workspace_document_id=workspace_id LOOP
    INSERT INTO document_review_epochs(source_document_id,epoch) VALUES(document_id,1)
      ON CONFLICT(source_document_id) DO UPDATE SET epoch=document_review_epochs.epoch+1;
  END LOOP;
  RETURN NULL;
END $$;
DO $$ DECLARE relation text; BEGIN
  FOREACH relation IN ARRAY ARRAY['verified_extraction_expectations','quality_attempts',
    'ocr_improvement_receipts','source_finalization_checkpoints'] LOOP
    EXECUTE format('CREATE TRIGGER document_review_generation_evidence_changed AFTER INSERT OR UPDATE ON %I
      FOR EACH ROW EXECUTE FUNCTION advance_generation_evidence_review_epoch()',relation);
  END LOOP;
END $$;
