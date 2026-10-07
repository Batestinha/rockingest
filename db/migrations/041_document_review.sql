CREATE TABLE document_issue_resolutions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  issue_id uuid NOT NULL,
  issue_sha256 text NOT NULL CHECK(issue_sha256 ~ '^[a-f0-9]{64}$'),
  request_id uuid NOT NULL UNIQUE,
  action text NOT NULL CHECK(action IN ('use_suggestion','keep_extracted','edit_value')),
  value_json jsonb,
  reason text NOT NULL CHECK(length(btrim(reason)) BETWEEN 1 AND 4000),
  reviewer_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE document_mapping_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  revision integer NOT NULL CHECK(revision>0),
  mappings jsonb NOT NULL CHECK(jsonb_typeof(mappings)='array'),
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_document_id,ingestion_run_id,revision)
);
CREATE TABLE document_final_stamps (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_document_id uuid REFERENCES workspace_documents(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  review_set_sha256 text NOT NULL CHECK(review_set_sha256 ~ '^[a-f0-9]{64}$'),
  approved_set_sha256 text NOT NULL CHECK(approved_set_sha256 ~ '^[a-f0-9]{64}$'),
  review_set jsonb NOT NULL,
  outcome text NOT NULL CHECK(outcome IN ('approved','reviewed_empty')),
  reviewer_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE document_final_stamp_members (
  document_stamp_id uuid NOT NULL REFERENCES document_final_stamps(id),
  member_kind text NOT NULL CHECK(member_kind IN ('candidate','subject')),
  member_id uuid NOT NULL,
  member_stamp_id uuid NOT NULL,
  publishable boolean NOT NULL,
  PRIMARY KEY(document_stamp_id,member_kind,member_id)
);
CREATE TABLE parser_feedback_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  source_page_id uuid NOT NULL REFERENCES source_pages(id),
  component text NOT NULL CHECK(component IN ('cleanup','ocr_text','table_reconstruction','normalization','route_parsing')),
  expected_fact jsonb NOT NULL CHECK(jsonb_typeof(expected_fact)='object' AND expected_fact<>'{}'::jsonb),
  problem text NOT NULL CHECK(length(btrim(problem)) BETWEEN 1 AND 4000),
  cluster_id uuid REFERENCES parser_gap_clusters(id),
  actor_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE submission_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_stamp_id uuid NOT NULL UNIQUE REFERENCES document_final_stamps(id),
  submitting_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  sealed_members jsonb NOT NULL CHECK(jsonb_typeof(sealed_members)='array'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE submission_batch_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL REFERENCES submission_batches(id),
  member_kind text NOT NULL,
  member_id uuid NOT NULL,
  state text NOT NULL CHECK(state IN ('succeeded','failed')),
  receipt jsonb,
  error_code text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((state='succeeded')=(receipt IS NOT NULL))
);
DO $$ DECLARE relation text; BEGIN
  FOREACH relation IN ARRAY ARRAY['document_issue_resolutions','document_mapping_revisions','document_final_stamps',
    'document_final_stamp_members','parser_feedback_links','submission_batches','submission_batch_attempts'] LOOP
    EXECUTE format('CREATE TRIGGER immutable_document_history BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION protect_preparation_history()', relation);
  END LOOP;
END $$;
ALTER TABLE parser_gap_clusters DROP CONSTRAINT parser_gap_clusters_status_check;
ALTER TABLE parser_gap_clusters ADD CONSTRAINT parser_gap_clusters_status_check CHECK
  (status IN ('collecting','eligible','patching','pr_opened','merged','rejected','superseded','blocked'));
-- Interrupted or deterministically failed patches are actionable issues.
UPDATE parser_gap_clusters c SET status='blocked',updated_at=now(),
  eligibility_json=eligibility_json||'{"blockedReason":"repair_has_no_active_run"}'::jsonb
WHERE c.status='patching' AND NOT EXISTS (SELECT 1 FROM auto_patch_runs r WHERE r.cluster_id=c.id
  AND r.status IN ('queued','claimed','fixtures_generated','verifying','patch_required','patched','verified',
    'promotion_queued','promotion_verifying','promotion_committing','deploying','pr_opened','auto_merge_queued','rollback_queued'));
