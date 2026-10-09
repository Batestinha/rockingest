CREATE TABLE runtime_review_unit_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  input_sha256 text NOT NULL CHECK(input_sha256 ~ '^[a-f0-9]{64}$'),
  manifest_sha256 text NOT NULL CHECK(manifest_sha256 ~ '^[a-f0-9]{64}$'),
  unit_id text NOT NULL CHECK(unit_id ~ '^[a-f0-9]{64}$'),
  job_id uuid NOT NULL REFERENCES codex_jobs(id),
  result_json jsonb NOT NULL CHECK(octet_length(result_json::text)<=2097152),
  context_sha256 text NOT NULL CHECK(context_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_page_id,input_sha256,manifest_sha256,unit_id)
);
CREATE TRIGGER immutable_runtime_review_unit_receipts BEFORE UPDATE OR DELETE ON runtime_review_unit_receipts
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
CREATE FUNCTION validate_runtime_review_unit_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.result_json->>'sourcePageId' IS DISTINCT FROM NEW.source_page_id::text OR NOT EXISTS(
    SELECT 1 FROM codex_jobs j WHERE j.id=NEW.job_id AND j.workload='runtime_review'
      AND j.resource_type='source_page' AND j.resource_id=NEW.source_page_id AND j.state='running'
      AND j.input_json->>'reviewUnitId'=NEW.unit_id
      AND j.input_json->>'reviewUnitManifest'=NEW.manifest_sha256
      AND j.input_json->>'reviewInputSha256'=NEW.input_sha256
      AND rockingest_review_input_sha256(NEW.source_page_id)=NEW.input_sha256
  ) THEN RAISE EXCEPTION 'review unit receipt is not bound to the active source review'; END IF;
  RETURN NEW;
END; $$;
CREATE TRIGGER validate_runtime_review_unit_receipts BEFORE INSERT ON runtime_review_unit_receipts
  FOR EACH ROW EXECUTE FUNCTION validate_runtime_review_unit_receipt();
CREATE INDEX codex_review_arrival_idx ON codex_jobs(resource_id,created_at,available_at)
  WHERE workload='runtime_review' AND resource_type='source_page';
ALTER TABLE codex_runtime_events DROP CONSTRAINT codex_runtime_events_event_type_check;
ALTER TABLE codex_runtime_events ADD CONSTRAINT codex_runtime_events_event_type_check CHECK(event_type IN (
  'readiness','start','success','failure','auth_failure','rate_limited','next_retry','host_pressure_pause','checkpoint'
));
