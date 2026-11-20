-- A climb's readers (climb_assembly.approved_rows, climb_proposals.proposed_rows) find its facts from its subjects'
-- bindings (climb_assembly.SUBJECT_SCOPE) instead of reading every fact of the source. The approved read keeps removed
-- facts, which facts_active_subject_field leaves out (2026-11-20). Live, this index was built first with
-- CREATE INDEX CONCURRENTLY (19:00Z, audited rocksuite.schema_index_created), so the statement does nothing there; a new
-- database builds it here.
CREATE INDEX IF NOT EXISTS facts_subject_current ON facts(subject_key) WHERE NOT superseded;

INSERT INTO engine_schema(version) SELECT 65 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=65);
