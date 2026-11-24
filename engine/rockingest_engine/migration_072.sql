-- One clock per piece of work (progress.py). Parents stay as they are.
-- Written once: the first kind and subject keep their clock.
CREATE TABLE IF NOT EXISTS progress_marks (
  kind text NOT NULL,
  subject text NOT NULL,
  occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (kind, subject)
);
CREATE INDEX IF NOT EXISTS progress_marks_kind_time ON progress_marks(kind, occurred_at);

-- A climb's state change is its own piece. One entry per work item, generation and state.
CREATE OR REPLACE FUNCTION progress_mark_climb_state() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.state IS NOT DISTINCT FROM OLD.state THEN
    RETURN NEW;
  END IF;
  INSERT INTO progress_marks(kind, subject)
  VALUES ('climb_' || NEW.state, NEW.id::text || ':' || NEW.generation::text || ':' || NEW.state)
  ON CONFLICT (kind, subject) DO NOTHING;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS progress_mark_climb_state ON climb_work;
CREATE TRIGGER progress_mark_climb_state
  AFTER INSERT OR UPDATE OF state ON climb_work
  FOR EACH ROW EXECUTE FUNCTION progress_mark_climb_state();

-- Sectors, lines and the accepted reading already have clocks on the small parent tables.
INSERT INTO progress_marks(kind, subject, occurred_at)
SELECT 'sector_named', g.version_id::text || ':' || node.key, g.created_at
FROM guide_outlines g
CROSS JOIN LATERAL jsonb_each(g.structure->'nodes') AS node
WHERE g.structure ? 'nodes' AND node.value->>'kind' = 'SECTOR'
ON CONFLICT (kind, subject) DO NOTHING;

INSERT INTO progress_marks(kind, subject, occurred_at)
SELECT 'sector_adopted', i.version_id::text || ':' || i.sector_subject_id::text, i.created_at
FROM climb_inventories i
ON CONFLICT (kind, subject) DO NOTHING;

INSERT INTO progress_marks(kind, subject, occurred_at)
SELECT 'line_found', i.version_id::text || ':' || i.sector_subject_id::text || ':' || (item->>'id'), i.created_at
FROM climb_inventories i
CROSS JOIN LATERAL jsonb_array_elements(i.inventory->'climbs') AS climb(item)
WHERE i.inventory ? 'climbs' AND item->>'id' IS NOT NULL
ON CONFLICT (kind, subject) DO NOTHING;

INSERT INTO progress_marks(kind, subject, occurred_at)
SELECT CASE (item->>'disposition')
         WHEN 'SAME_CLIMB' THEN 'line_same_climb'
         WHEN 'DUPLICATE' THEN 'line_duplicate'
         WHEN 'NOT_A_CLIMB' THEN 'line_not_a_climb'
         WHEN 'OUTSIDE_SECTOR' THEN 'line_outside_sector'
         WHEN 'UNRESOLVED' THEN 'line_unresolved'
       END,
       i.version_id::text || ':' || i.sector_subject_id::text || ':' || (item->>'subjectId'),
       i.created_at
FROM climb_inventories i
CROSS JOIN LATERAL jsonb_array_elements(i.inventory->'readings') AS reading(item)
WHERE i.inventory ? 'readings'
  AND item->>'disposition' IN ('SAME_CLIMB','DUPLICATE','NOT_A_CLIMB','OUTSIDE_SECTOR','UNRESOLVED')
  AND item->>'subjectId' IS NOT NULL
ON CONFLICT (kind, subject) DO NOTHING;

INSERT INTO progress_marks(kind, subject, occurred_at)
SELECT 'sector_reading', i.read_unit_id::text, u.completed_at
FROM climb_inventories i JOIN units u ON u.id = i.read_unit_id
WHERE u.completed_at IS NOT NULL
ON CONFLICT (kind, subject) DO NOTHING;

INSERT INTO progress_marks(kind, subject, occurred_at)
SELECT 'sector_check_accepted', i.verify_unit_id::text, u.completed_at
FROM climb_inventories i JOIN units u ON u.id = i.verify_unit_id
WHERE u.completed_at IS NOT NULL
ON CONFLICT (kind, subject) DO NOTHING;

INSERT INTO engine_schema(version) SELECT 72 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=72);
