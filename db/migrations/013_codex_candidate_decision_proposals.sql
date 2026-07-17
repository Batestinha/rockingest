CREATE TABLE IF NOT EXISTS codex_candidate_decision_proposals (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  candidate_entity_id uuid NOT NULL REFERENCES candidate_entities(id) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('proposed', 'applied', 'refused', 'blocked')),
  requested_decision text NOT NULL CHECK (requested_decision IN ('approved', 'edited', 'rejected', 'needs_more_context')),
  applied_decision text NOT NULL CHECK (applied_decision IN ('approved', 'edited', 'rejected', 'needs_more_context')),
  proposed_decision_json jsonb NOT NULL,
  edited_payload jsonb,
  rationale text NOT NULL,
  checked_citations boolean NOT NULL DEFAULT false,
  risk_class text NOT NULL DEFAULT 'medium' CHECK (risk_class IN ('low', 'medium', 'high')),
  requires_human boolean NOT NULL DEFAULT false,
  confidence numeric,
  safety_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  reviewer_name text NOT NULL DEFAULT 'Codex autonomous reviewer',
  reviewer_email text,
  final_reviewer_id uuid REFERENCES reviewers(id) ON DELETE SET NULL,
  final_decision_id uuid REFERENCES review_decisions(id) ON DELETE SET NULL,
  refusal_action text CHECK (refusal_action IN ('abort', 'send_back_to_campaign')),
  refusal_prompt text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finalized_at timestamptz
);

CREATE INDEX IF NOT EXISTS codex_candidate_decision_proposals_status_idx
  ON codex_candidate_decision_proposals (status, created_at ASC);

CREATE INDEX IF NOT EXISTS codex_candidate_decision_proposals_candidate_idx
  ON codex_candidate_decision_proposals (candidate_entity_id, created_at DESC);
