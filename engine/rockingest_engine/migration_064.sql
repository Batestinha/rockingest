-- Withdrawn approvals (2026-11-20): an automatic approval that brought back a reading a person had
-- rejected or corrected for the same statement. Withdrawing one restores the person's answer: the
-- approval is history, like a retired reviewer's (retired_reviewers.lapsed), and the decision,
-- request and delivery stay exactly as they were. approval_withdrawal.py is the only writer.
CREATE TABLE IF NOT EXISTS withdrawn_approvals(
  decision_id uuid PRIMARY KEY REFERENCES decisions(id),
  reason text NOT NULL CHECK (length(btrim(reason))>0),
  evidence jsonb NOT NULL DEFAULT '{}',
  request_id text NOT NULL CHECK (length(btrim(request_id))>0),
  created_at timestamptz NOT NULL DEFAULT now());

INSERT INTO engine_schema(version) SELECT 64 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=64);
