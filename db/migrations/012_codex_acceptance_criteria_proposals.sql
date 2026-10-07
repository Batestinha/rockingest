CREATE TABLE IF NOT EXISTS codex_acceptance_criteria_proposals (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  campaign_id uuid NOT NULL REFERENCES training_campaigns(id) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('applied', 'blocked')),
  proposed_by text NOT NULL DEFAULT 'codex-local',
  rationale text NOT NULL,
  current_criteria_json jsonb NOT NULL,
  proposed_criteria_json jsonb NOT NULL,
  normalized_criteria_json jsonb NOT NULL,
  safety_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  applied_at timestamptz
);

CREATE INDEX IF NOT EXISTS codex_acceptance_criteria_proposals_campaign_idx
  ON codex_acceptance_criteria_proposals (campaign_id, created_at DESC);
