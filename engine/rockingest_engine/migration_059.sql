-- The last contribution revision the owner accepted for each record. The owner leaves a record out of the
-- assembly snapshot once this source's contribution on it is withdrawn, and a withdrawal raises that
-- contribution's revision by one, so a producer that only knows its own last revision re-sends one the owner
-- refuses (Cabo, 2026-11-19). Every revision assembled before this column existed may have been accepted:
-- over-estimating only raises the next revision sent, which the owner accepts.
ALTER TABLE climb_record_revisions ADD COLUMN IF NOT EXISTS accepted_revision bigint CHECK(accepted_revision>0);
UPDATE climb_record_revisions SET accepted_revision=revision WHERE accepted_revision IS NULL;
INSERT INTO engine_schema(version) SELECT 59 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=59);
