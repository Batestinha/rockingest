-- Operation modes (user decision 2026-11-20): how much of Rockingest's work waits for a person.
-- operation_modes.py is the only reader. review_doubts is how Rockingest worked until now:
-- a person reviews the climbs with readings the checks could not settle, and every climb of a
-- source whose automatic approval is off. review_all gates every climb on a person;
-- automatic imports every climb without human review.
ALTER TABLE settings ADD COLUMN IF NOT EXISTS operation_mode text NOT NULL DEFAULT 'review_doubts';
ALTER TABLE settings DROP CONSTRAINT IF EXISTS settings_operation_mode_check;
ALTER TABLE settings ADD CONSTRAINT settings_operation_mode_check
  CHECK (operation_mode IN ('review_all','review_doubts','automatic'));

INSERT INTO engine_schema(version) SELECT 63 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=63);
