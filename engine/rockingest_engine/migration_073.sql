-- A busy page owes an identified assessment another turn. The assessment and
-- page identify the edition; a shared question also names its consumer.
CREATE TABLE IF NOT EXISTS climb_recovery_waits (
 root_id uuid NOT NULL REFERENCES interpretation_units(id),
 assessment_id uuid NOT NULL REFERENCES units(id),
 climb_id text NOT NULL, member text NOT NULL, kind text NOT NULL,
 request_id text NOT NULL, pending_key text NOT NULL,
 requested_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(root_id,assessment_id,climb_id,member,kind)
);

CREATE INDEX IF NOT EXISTS climb_recovery_waits_assessment ON climb_recovery_waits(assessment_id);

-- Small scheduling projection of independently agreed omissions. Assembly
-- alone can issue the requirement receipt after checking the current source.
CREATE TABLE IF NOT EXISTS climb_omission_answers (
 assessment_id uuid PRIMARY KEY REFERENCES units(id),
 verification_id uuid NOT NULL REFERENCES units(id),
 version_id uuid NOT NULL REFERENCES versions(id),
 dependency text NOT NULL, evidence text NOT NULL, answers jsonb NOT NULL,
 available_at timestamptz NOT NULL
);

-- Seed an indexed, restartable replay. Read the page-specific histories and
-- the retained verifier receipts in small transactions after startup.
CREATE TABLE IF NOT EXISTS climb_reading_backfill (
 kind text NOT NULL, reading_id uuid NOT NULL, PRIMARY KEY(kind,reading_id)
);
INSERT INTO climb_reading_backfill
 SELECT 'page',i.id FROM interpretation_units i JOIN versions v ON v.id=i.version_id AND v.current
 WHERE EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action='rocksuite.recheck_pending')
 ON CONFLICT DO NOTHING;
INSERT INTO climb_reading_backfill
 SELECT 'verifier',u.id FROM versions v JOIN units u ON u.version_id=v.id
 WHERE v.current AND u.kind='climb_verify_absence' AND u.completed_at IS NOT NULL AND u.error_code IS NULL
 ON CONFLICT DO NOTHING;
INSERT INTO engine_schema(version) SELECT 73 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=73);
