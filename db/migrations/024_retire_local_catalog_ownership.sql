-- Rockingest owns source evidence, candidates, reviews, and sealed proposal
-- receipts. RockDB alone owns canonical Catalog entities. This migration is
-- intentionally fail-closed: a populated legacy Catalog table must be
-- exported and reconciled by the cutover owner before its schema is retired.

DO $$
DECLARE
  relation_name text;
  row_present boolean;
BEGIN
  FOREACH relation_name IN ARRAY ARRAY[
    'areas',
    'crags',
    'sectors',
    'walls',
    'routes',
    'pitches',
    'route_aliases',
    'topo_images',
    'route_topo_links',
    'approaches',
    'parking_locations',
    'access_notes',
    'hazard_notes',
    'source_citations'
  ]
  LOOP
    IF to_regclass(format('public.%I', relation_name)) IS NOT NULL THEN
      EXECUTE format('SELECT EXISTS (SELECT 1 FROM public.%I LIMIT 1)', relation_name)
        INTO row_present;
      IF row_present THEN
        RAISE EXCEPTION
          'Rockingest cutover refused: legacy canonical table public.% contains data; export and reconcile it into RockDB before retrying',
          relation_name;
      END IF;
    END IF;
  END LOOP;

  IF EXISTS (
    SELECT 1
      FROM review_decisions
     WHERE canonical_table IS NOT NULL OR canonical_id IS NOT NULL
  ) THEN
    RAISE EXCEPTION
      'Rockingest cutover refused: review_decisions retains legacy canonical pointers; export and reconcile them before retrying';
  END IF;
END;
$$;

DROP TABLE IF EXISTS source_citations;
DROP TABLE IF EXISTS route_topo_links;
DROP TABLE IF EXISTS hazard_notes;
DROP TABLE IF EXISTS access_notes;
DROP TABLE IF EXISTS parking_locations;
DROP TABLE IF EXISTS approaches;
DROP TABLE IF EXISTS route_aliases;
DROP TABLE IF EXISTS pitches;
DROP TABLE IF EXISTS topo_images;
DROP TABLE IF EXISTS routes;
DROP TABLE IF EXISTS walls;
DROP TABLE IF EXISTS sectors;
DROP TABLE IF EXISTS crags;
DROP TABLE IF EXISTS areas;

ALTER TABLE review_decisions
  DROP COLUMN IF EXISTS canonical_table,
  DROP COLUMN IF EXISTS canonical_id;

-- PostGIS was introduced solely for the retired local Catalog tables. Do not
-- use CASCADE: any unexpected dependency is ownership drift and must stop the
-- migration for explicit review.
DROP EXTENSION IF EXISTS postgis;
