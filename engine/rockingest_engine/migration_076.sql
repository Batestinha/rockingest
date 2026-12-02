CREATE TABLE IF NOT EXISTS source_import_sections (
 version_id uuid NOT NULL REFERENCES versions(id),
 section text NOT NULL,
 inventory_id uuid NOT NULL REFERENCES units(id),
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(version_id,section)
);
CREATE TABLE IF NOT EXISTS source_import_runs (
 id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id),
 basis text NOT NULL, state text NOT NULL CHECK(state IN ('ready','running','waiting','blocked','completed','superseded')),
 input jsonb NOT NULL, outcome jsonb, attempts integer NOT NULL DEFAULT 0,
 due_at timestamptz, updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(version_id,basis)
);
CREATE INDEX IF NOT EXISTS source_import_due ON source_import_runs(due_at,id) WHERE state IN ('ready','waiting','running');
CREATE INDEX IF NOT EXISTS source_import_last_attempt ON source_import_runs(version_id,updated_at DESC)
 WHERE attempts>0 AND state<>'superseded' AND input->>'step'<>'discover';
INSERT INTO engine_schema(version) VALUES(76) ON CONFLICT DO NOTHING;
