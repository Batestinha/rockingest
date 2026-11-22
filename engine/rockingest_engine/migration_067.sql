-- facts(subject_key) over ALL facts. The partial facts_subject_current (NOT superseded) and facts_active_subject_field
-- (NOT superseded AND NOT removed) serve no read without those predicates. place_positions._approved (then an approved
-- decision on any fact of a subject) fell into the LIMIT-1 trap, a seq scan of the whole facts heap (118k rows, 191 MB,
-- ~30 ms) whenever the subject had none, ~180 a minute while the 2026-11-22 deploy re-judge wave ran derive() per climb;
-- it now reads current facts only, but subject-only reads remain (source_map_figures' EXISTS(... f.subject_key=e.key)).
-- Built live with CREATE INDEX CONCURRENTLY (audited rocksuite.schema_index_created), so this statement does nothing
-- there; a new database builds it here (facts is small then). (sidecar-31)
CREATE INDEX IF NOT EXISTS facts_subject ON facts (subject_key);

-- climb_dependencies keeps only what a reader can reach. Every reader pins current_generation_sql (the newest generation
-- BETWEEN completed_generation AND greatest(completed, queued)) or the generation being judged, so rows below a work's
-- completed_generation are never read; kept, they were 88% of 1.56M rows on 2026-11-22 (pruned by hand, 1,377,813 rows).
-- When a completion advances completed_generation, the work's rows below it go in the same transaction. A bump moves
-- generation / queued_generation only, so the previous generation stays the fallback until assembly attaches new edges.
CREATE OR REPLACE FUNCTION climb_dependencies_prune_completed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  DELETE FROM climb_dependencies WHERE work_id=NEW.id AND generation<NEW.completed_generation;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS climb_work_prune_completed ON climb_work;
CREATE TRIGGER climb_work_prune_completed AFTER UPDATE OF completed_generation ON climb_work
  FOR EACH ROW WHEN (NEW.completed_generation > OLD.completed_generation) EXECUTE FUNCTION climb_dependencies_prune_completed();

INSERT INTO engine_schema(version) SELECT 67 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=67);
