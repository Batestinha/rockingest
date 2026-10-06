-- Display-only work has no review, extraction or human-decision authority.
CREATE TABLE source_page_presentation_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[a-f0-9]{64}$'),
  recipe_version text NOT NULL CHECK(recipe_version='review-page-presentation-v1'),
  state text NOT NULL DEFAULT 'queued' CHECK(state IN('queued','running','succeeded','failed')),
  attempt_count integer NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 3),
  available_at timestamptz NOT NULL DEFAULT now(),
  lease_expires_at timestamptz,
  artifact_id uuid REFERENCES extraction_artifacts(id),
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  UNIQUE(source_page_id,source_sha256,recipe_version),
  CHECK(state<>'succeeded' OR (artifact_id IS NOT NULL AND completed_at IS NOT NULL))
);
CREATE INDEX source_page_presentation_pending ON source_page_presentation_jobs(available_at,created_at) WHERE state IN('queued','running');
CREATE FUNCTION protect_page_presentation_job() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' OR (NEW.id,NEW.source_page_id,NEW.source_sha256,NEW.recipe_version,NEW.created_at)
    IS DISTINCT FROM (OLD.id,OLD.source_page_id,OLD.source_sha256,OLD.recipe_version,OLD.created_at)
    OR (OLD.state IN('succeeded','failed') AND OLD IS DISTINCT FROM NEW) THEN
    RAISE EXCEPTION 'Page presentation inputs and terminal results are immutable';
  END IF;
  IF NEW.state='succeeded' AND NOT EXISTS(
    SELECT 1 FROM extraction_artifacts a JOIN source_pages p ON p.id=a.source_page_id
    WHERE a.id=NEW.artifact_id AND p.id=NEW.source_page_id AND a.ingestion_run_id=p.ingestion_run_id
      AND a.artifact_type=NEW.recipe_version AND a.payload->>'sourceSha256'=NEW.source_sha256
      AND a.payload->>'jobId'=NEW.id::text) THEN
    RAISE EXCEPTION 'Page presentation result is not bound to its input';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER immutable_page_presentation_job BEFORE UPDATE OR DELETE ON source_page_presentation_jobs
  FOR EACH ROW EXECUTE FUNCTION protect_page_presentation_job();
GRANT SELECT ON source_page_presentation_jobs TO climbing_api;
GRANT SELECT,INSERT ON source_page_presentation_jobs TO climbing_runtime;
GRANT UPDATE(state,attempt_count,available_at,lease_expires_at,artifact_id,error_code,completed_at) ON source_page_presentation_jobs TO climbing_runtime;
