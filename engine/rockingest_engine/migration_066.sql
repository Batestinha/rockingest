-- Two indexes built live on 2026-11-20 with CREATE INDEX CONCURRENTLY (audited rocksuite.schema_index_created),
-- so these statements do nothing there; a new database builds them here (both tables are small).
-- views.source_fingerprint_parts counts each source's decisions through decision_requests: for Cabo da Roca a seq scan
-- of decisions (494 ms, ~211 scans a minute); with this covering index an index-only scan (60 ms). (sidecar-31)
CREATE INDEX IF NOT EXISTS decisions_request_created ON decisions (request_id) INCLUDE (created_at);
-- The lapsed-reconfirmation reader keeps only people's decision requests: NOT (input ? 'system'). (ingestion quality)
CREATE INDEX IF NOT EXISTS decision_requests_human ON decision_requests (id) WHERE NOT (input ? 'system');

INSERT INTO engine_schema(version) SELECT 66 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=66);
