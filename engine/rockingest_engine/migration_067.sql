-- facts(subject_key) over ALL facts. The partial facts_subject_current (NOT superseded) and facts_active_subject_field
-- (NOT superseded AND NOT removed) serve no read without those predicates. place_positions._approved (then an approved
-- decision on any fact of a subject) fell into the LIMIT-1 trap, a seq scan of the whole facts heap (118k rows, 191 MB,
-- ~30 ms) whenever the subject had none, ~180 a minute while the 2026-11-22 deploy re-judge wave ran derive() per climb;
-- it now reads current facts only, but subject-only reads remain (source_map_figures' EXISTS(... f.subject_key=e.key)).
-- Built live with CREATE INDEX CONCURRENTLY (audited rocksuite.schema_index_created), so this statement does nothing
-- there; a new database builds it here (facts is small then). (sidecar-31)
CREATE INDEX IF NOT EXISTS facts_subject ON facts (subject_key);

INSERT INTO engine_schema(version) SELECT 67 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=67);
