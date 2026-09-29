-- Capture frequency remains configurable per source. Preserve existing choices;
-- new sources use a 30-day interval unless the operator supplies another value.
ALTER TABLE web_sources ALTER COLUMN check_interval_minutes SET DEFAULT 43200;
