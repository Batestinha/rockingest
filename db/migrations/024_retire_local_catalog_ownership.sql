-- Rockingest owns source evidence, candidates, reviews, and sealed proposal
-- receipts. RockDB alone owns canonical Catalog entities. This migration is
-- intentionally fail-closed: a populated legacy Catalog table must be
-- exported and reconciled by the cutover owner before its schema is retired.

DO $$
DECLARE
  relation_name text;
  row_present boolean;
BEGIN
  -- Hold every legacy relation against concurrent reads/writes until this
  -- migration commits. A preflight SELECT followed by DROP is otherwise racy:
  -- a legacy writer can commit a new row while DROP waits for its row lock.
  -- Lock in one fixed order so independently started migration sessions cannot
  -- deadlock by acquiring the same set in a different sequence.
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
    'source_citations',
    'review_decisions',
    'codex_candidate_decision_proposals',
    'catalog_proposal_snapshots'
  ]
  LOOP
    IF to_regclass(format('public.%I', relation_name)) IS NOT NULL THEN
      EXECUTE format(
        'LOCK TABLE public.%I IN ACCESS EXCLUSIVE MODE',
        relation_name
      );
    END IF;
  END LOOP;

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

  IF EXISTS (
    SELECT 1
      FROM catalog_proposal_snapshots snapshot
      JOIN codex_candidate_decision_proposals proposal
        ON proposal.id = snapshot.final_stamp_proposal_id
     WHERE proposal.final_reviewer_id IS NULL
        OR proposal.final_reviewer_id IS DISTINCT FROM snapshot.submitted_by_topomare_user_id
  ) THEN
    RAISE EXCEPTION
      'Rockingest cutover refused: a sealed Catalog snapshot was not submitted by its Final Stamp reviewer';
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

-- PostGIS is retained for historical-chain continuity. Production bootstrap
-- creates extensions as the cluster bootstrap owner, while numbered migrations
-- run as the deliberately non-superuser climbing_migrator. That role cannot and
-- must not acquire cluster-owner authority merely to remove an extension. A
-- future clean bootstrap can remove PostGIS in a separately reviewed epoch.

CREATE OR REPLACE FUNCTION require_final_reviewer_catalog_submitter()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  final_reviewer uuid;
BEGIN
  SELECT proposal.final_reviewer_id
    INTO STRICT final_reviewer
    FROM codex_candidate_decision_proposals proposal
   WHERE proposal.id = NEW.final_stamp_proposal_id
   FOR SHARE;

  IF final_reviewer IS NULL
     OR final_reviewer IS DISTINCT FROM NEW.submitted_by_topomare_user_id THEN
    RAISE EXCEPTION 'Catalog proposal submitter must be the Final Stamp reviewer';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER catalog_proposal_snapshots_require_final_reviewer_submitter
BEFORE INSERT ON catalog_proposal_snapshots
FOR EACH ROW EXECUTE FUNCTION require_final_reviewer_catalog_submitter();
