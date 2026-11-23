-- Categorisation: a person's choice, then structural rules, then AI (user, 2026-11-21). A category opts into the rule
-- that feeds it; code never selects a category by its name or ID. At most one category per signal.
ALTER TABLE source_categories ADD COLUMN IF NOT EXISTS signal text;
DO $$ BEGIN
  ALTER TABLE source_categories ADD CONSTRAINT source_categories_signal
    CHECK (signal IS NULL OR signal IN ('climbing_records','public_climbing_facility'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE UNIQUE INDEX IF NOT EXISTS source_categories_one_per_signal ON source_categories(signal) WHERE signal IS NOT NULL;

-- The two starter categories (schema 46) take the signals they describe, while no other category holds them. This data
-- step names them by ID once; nothing at run time does.
UPDATE source_categories SET signal='climbing_records'
  WHERE id='c1a5c7a0-9c01-4a8c-917c-4526e17da56e' AND signal IS NULL
  AND NOT EXISTS(SELECT 1 FROM source_categories o WHERE o.signal='climbing_records');
UPDATE source_categories SET signal='public_climbing_facility'
  WHERE id='7697cafa-145c-43c3-8120-90628d812aad' AND signal IS NULL
  AND NOT EXISTS(SELECT 1 FROM source_categories o WHERE o.signal='public_climbing_facility');

-- The user's rule (2026-11-21): "if it is publicly accessible, yes", so a sports complex or club with a climbing wall is
-- a gym when its wall is publicly accessible. Only the starter wording is replaced; a person's own wording stays.
WITH described AS (
  UPDATE source_categories SET revision=revision+1,
    description='Climbing gyms and other publicly accessible climbing walls, including in sports complexes and clubs: opening hours, prices, admission and services.'
  WHERE id='7697cafa-145c-43c3-8120-90628d812aad' AND description='Climbing facilities, opening hours, prices and services.'
  RETURNING id,revision)
INSERT INTO audit(actor_id,action,resource_id,details)
  SELECT NULL,'source_category.described',id,jsonb_build_object('revision',revision,
    'reason','user 2026-11-21: a sports complex or club counts as a gym when its climbing wall is publicly accessible')
  FROM described;

INSERT INTO engine_schema(version) SELECT 70 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=70);
