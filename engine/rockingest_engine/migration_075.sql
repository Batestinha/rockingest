ALTER TABLE climb_reconciliation ADD COLUMN IF NOT EXISTS publication_observation jsonb;
INSERT INTO engine_schema(version) VALUES(75) ON CONFLICT DO NOTHING;
