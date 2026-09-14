-- Keep historical PR/approval fields and deployed receipt bindings intact.
ALTER TABLE auto_patch_runs
  ADD COLUMN candidate_tree text CHECK (candidate_tree IS NULL OR candidate_tree ~ '^[a-f0-9]{40}$'),
  ADD COLUMN promotion_bundle_sha256 text CHECK (promotion_bundle_sha256 IS NULL OR promotion_bundle_sha256 ~ '^[a-f0-9]{64}$'),
  ADD COLUMN local_release_id text,
  ADD COLUMN local_eligibility_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN local_release_report_json jsonb NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE auto_patch_runs DROP CONSTRAINT auto_patch_runs_status_check;
ALTER TABLE auto_patch_runs ADD CONSTRAINT auto_patch_runs_status_check CHECK (status IN (
  'queued', 'claimed', 'fixtures_generated', 'verifying', 'patch_required', 'patched',
  'verified', 'pr_opened', 'merged', 'auto_merge_queued', 'rollback_queued',
  'rolled_back', 'failed', 'cancelled', 'promotion_queued', 'promotion_verifying', 'promotion_committing'
));
CREATE INDEX auto_patch_runs_local_promotion_idx ON auto_patch_runs (created_at, id)
  WHERE status IN ('promotion_queued', 'promotion_verifying', 'promotion_committing');

-- Human code approvals are no longer a scheduling input. Reverify unfinished
-- historical PR work against the canonical local source; never contact GitHub.
UPDATE auto_patch_runs SET status = 'queued', updated_at = now(),
  error_message = 'Requeued for local parser verification after GitHub retirement.'
WHERE status IN ('pr_opened', 'auto_merge_queued') AND deployment_status <> 'deployed';

DELETE FROM runtime_settings WHERE key = 'autoPatch.openPr';

CREATE TABLE parser_release_rollbacks (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  patch_run_id uuid NOT NULL REFERENCES auto_patch_runs(id),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
  report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  requested_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz
);
CREATE UNIQUE INDEX parser_release_rollbacks_pending_idx ON parser_release_rollbacks (patch_run_id)
  WHERE status IN ('queued', 'running');
