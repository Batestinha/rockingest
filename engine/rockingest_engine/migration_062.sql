-- Human review of climb import proposals (user decision 2026-11-19). Numbered 062 after train 2's
-- 060 (legacy retirement part 2) and 061 (gym feed); rebase adds those two first in migrate().
-- A person reviews what will be imported: one assembled climb with its rock, sector,
-- area, region, media, approach and omissions. Raw Facts remain the evidence behind it.
-- `proposal_review` ships off; turning it on moves human review from facts to proposals.
ALTER TABLE settings ADD COLUMN IF NOT EXISTS proposal_review boolean NOT NULL DEFAULT false;

-- One reviewable proposal per climb work item and reviewed content. A proposal exists
-- only while human review is the climb's sole remaining blocker; later work supersedes it.
CREATE TABLE IF NOT EXISTS climb_proposals (
  id uuid PRIMARY KEY,
  source_id uuid NOT NULL REFERENCES sources(id),
  version_id uuid NOT NULL REFERENCES versions(id),
  work_id uuid NOT NULL REFERENCES climb_work(id),
  climb_id text NOT NULL,
  assembly_id uuid NOT NULL,
  sector_id text,
  review_sha256 text NOT NULL CHECK(review_sha256 ~ '^[a-f0-9]{64}$'),
  summary jsonb NOT NULL,
  state text NOT NULL DEFAULT 'awaiting_review'
    CHECK(state IN ('awaiting_review','approved','sent_back','superseded')),
  request_id uuid REFERENCES decision_requests(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS climb_proposals_one_open ON climb_proposals(work_id) WHERE state='awaiting_review';
CREATE INDEX IF NOT EXISTS climb_proposals_by_sector ON climb_proposals(version_id,state,sector_id);

-- Records a person approved as part of a proposal, by their reviewed content. Shared
-- context reviewed with one climb covers the same content in its neighbours' deliveries.
CREATE TABLE IF NOT EXISTS climb_record_reviews (
  source_id uuid NOT NULL REFERENCES sources(id),
  record_id text NOT NULL,
  review_sha256 text NOT NULL CHECK(review_sha256 ~ '^[a-f0-9]{64}$'),
  request_id uuid NOT NULL REFERENCES decision_requests(id),
  proposal_id uuid NOT NULL REFERENCES climb_proposals(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(source_id,record_id,review_sha256,request_id)
);

INSERT INTO engine_schema(version) SELECT 62 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=62);
