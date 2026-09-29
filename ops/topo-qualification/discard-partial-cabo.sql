-- Fixed, root-operated maintenance; no browser identity or human decision.
-- Run only after 052 through the direct release migration procedure.
BEGIN;
SET LOCAL statement_timeout='10s';
SET LOCAL lock_timeout='5s';
SELECT pg_advisory_xact_lock(hashtext('document-review'),
  hashtext('95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb'));
SELECT id FROM source_documents WHERE id IN('95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb',
  '862f3dfa-b0c0-4d60-9716-3f63a608f3ad') ORDER BY id FOR UPDATE;
SELECT source_document_id FROM document_review_epochs
  WHERE source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb' FOR UPDATE;
SELECT id FROM codex_jobs WHERE resource_type='source_page' AND resource_id IN(
  SELECT id FROM source_pages WHERE source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb') FOR UPDATE;
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM codex_jobs WHERE state='running' AND resource_type='source_page' AND resource_id IN(
    SELECT id FROM source_pages WHERE source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb'))
    OR EXISTS(SELECT 1 FROM ingestion_runs WHERE source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb'
      AND status IN('queued','processing'))
  THEN RAISE EXCEPTION 'partial capture has active work; wait before cleanup'; END IF;
END $$;
INSERT INTO source_snapshot_maintenance_discards(web_source_id,snapshot_id,source_document_id,
  source_sha256,retained_snapshot_id,retained_document_id,retained_sha256,operation_ref,reason)
VALUES('dc6996da-9767-4c42-a62e-4ff7fb78e6e3','58701b9a-1163-4526-bc9c-9c2ba31a2367',
  '95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb','17ff13db3642f7ff057436a0e04474674e734e019a8e0bcc171888ad0e2c755b',
  '0587ff71-3153-45eb-b1f2-ca70e419a07e','862f3dfa-b0c0-4d60-9716-3f63a608f3ad',
  'c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3',
  'user-request-20260929-delete-partial-retain-successful','user_requested_partial_cleanup')
ON CONFLICT(snapshot_id) DO NOTHING;
WITH ended AS(UPDATE source_cycles SET state='ended',ended_at=GREATEST(clock_timestamp(),created_at+interval '1 microsecond')
  WHERE source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb' AND state<>'ended' RETURNING id)
INSERT INTO source_cycle_events(cycle_id,event_kind,details)
SELECT id,'snapshot_discarded',jsonb_build_object('actorKind','machine',
  'operationRef','user-request-20260929-delete-partial-retain-successful',
  'snapshotId','58701b9a-1163-4526-bc9c-9c2ba31a2367',
  'retainedSnapshotId','0587ff71-3153-45eb-b1f2-ca70e419a07e') FROM ended;
UPDATE codex_jobs SET state='cancelled',finished_at=now(),updated_at=now()
WHERE state IN('queued','rate_limited') AND (resource_type='source_page' AND resource_id IN(
  SELECT id FROM source_pages WHERE source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb'));
INSERT INTO source_purge_intents(source_document_id,reason)
VALUES('95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb','maintenance_discarded')
ON CONFLICT(source_document_id) DO NOTHING;
COMMIT;
