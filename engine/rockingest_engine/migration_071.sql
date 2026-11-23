-- Current, nonblocking assembly findings. The table starts empty and is
-- updated only when a work item's findings change; historical candidates stay
-- immutable. The version index serves the source operator view without reading
-- large assembly candidates.
CREATE TABLE IF NOT EXISTS climb_work_findings (
 work_id uuid NOT NULL REFERENCES climb_work(id) ON DELETE CASCADE,
 version_id uuid NOT NULL REFERENCES versions(id),
 climb_id text NOT NULL,
 record_id text NOT NULL,
 code text NOT NULL CHECK(code IN ('rock_printed_label_conflict','rock_printed_label_invalid')),
 name text NOT NULL,
 labels jsonb NOT NULL,
 PRIMARY KEY(work_id,record_id)
);
CREATE INDEX IF NOT EXISTS climb_work_findings_version ON climb_work_findings(version_id,record_id,climb_id);
INSERT INTO engine_schema(version) SELECT 71 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=71);
