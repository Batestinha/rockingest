\set ON_ERROR_STOP on
-- Execute only in the empty isolated QA database. Everything rolls back.
DO $$ BEGIN
  IF current_database()<>'rockingest_unattended_final' THEN RAISE EXCEPTION 'Wrong test database'; END IF;
END $$;
BEGIN;
SELECT gen_random_uuid() AS source,gen_random_uuid() AS kept_document,gen_random_uuid() AS purged_document,
  gen_random_uuid() AS kept_check,gen_random_uuid() AS purged_check,gen_random_uuid() AS running_check,
  gen_random_uuid() AS kept_snapshot,gen_random_uuid() AS purged_snapshot,gen_random_uuid() AS shared_version,
  gen_random_uuid() AS purged_version,gen_random_uuid() AS unreferenced_version \gset fixture_
INSERT INTO web_sources(id,display_name,start_url,normalized_url)
VALUES(:'fixture_source','Isolated backup fixture','https://backup.example.invalid','https://backup.example.invalid');
INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,metadata,status) VALUES
(:'fixture_kept_document','kept.zip','application/zip',repeat('1',64),'/var/lib/rockingest/evidence/fixture/kept.zip','{}','processed'),
(:'fixture_purged_document','purged.zip','application/zip',repeat('2',64),'/var/lib/rockingest/evidence/fixture/purged.zip','{"originalDeletedAt":"fixture"}','processed');
INSERT INTO source_purge_receipts(source_document_id,reason,deletion,actor_user_id)
VALUES(:'fixture_purged_document','admin_removed','{}',gen_random_uuid());
INSERT INTO source_assets(source_document_id,asset_type,media_type,storage_path) VALUES
(:'fixture_kept_document','image','image/png','/var/lib/rockingest/evidence/fixture/kept-image.png'),
(:'fixture_purged_document','image','image/png','/var/lib/rockingest/evidence/fixture/purged-image.png');
INSERT INTO web_source_checks(id,web_source_id,trigger_kind,status) VALUES
(:'fixture_kept_check',:'fixture_source','initial','completed'),
(:'fixture_purged_check',:'fixture_source','scheduled','completed'),
(:'fixture_running_check',:'fixture_source','scheduled','queued');
INSERT INTO web_page_versions(id,web_source_id,requested_url,normalized_url,final_url,http_status,
  content_sha256,semantic_sha256,change_fingerprint_sha256,content_storage_path,captured_at) VALUES
(:'fixture_shared_version',:'fixture_source','https://backup.example.invalid/a','https://backup.example.invalid/a',
  'https://backup.example.invalid/a',200,repeat('3',64),repeat('3',64),repeat('3',64),'/var/lib/rockingest/evidence/fixture/shared.html',now()),
(:'fixture_purged_version',:'fixture_source','https://backup.example.invalid/b','https://backup.example.invalid/b',
  'https://backup.example.invalid/b',200,repeat('4',64),repeat('4',64),repeat('4',64),'/var/lib/rockingest/evidence/fixture/purged.html',now()),
(:'fixture_unreferenced_version',:'fixture_source','https://backup.example.invalid/c','https://backup.example.invalid/c',
  'https://backup.example.invalid/c',200,repeat('5',64),repeat('5',64),repeat('5',64),'/var/lib/rockingest/evidence/fixture/unreferenced-not-purged.html',now());
INSERT INTO web_snapshots(id,web_source_id,web_source_check_id,source_document_id,status,manifest_sha256,manifest_storage_path,captured_at) VALUES
(:'fixture_kept_snapshot',:'fixture_source',:'fixture_kept_check',:'fixture_kept_document','completed',repeat('6',64),'/var/lib/rockingest/evidence/fixture/kept-manifest.json',now()),
(:'fixture_purged_snapshot',:'fixture_source',:'fixture_purged_check',:'fixture_purged_document','completed',repeat('7',64),'/var/lib/rockingest/evidence/fixture/purged-manifest.json',now());
INSERT INTO web_snapshot_pages(web_snapshot_id,web_page_version_id,page_number,page_key,source_url) VALUES
(:'fixture_kept_snapshot',:'fixture_shared_version',1,'a','https://backup.example.invalid/a'),
(:'fixture_purged_snapshot',:'fixture_shared_version',1,'a','https://backup.example.invalid/a'),
(:'fixture_purged_snapshot',:'fixture_purged_version',2,'b','https://backup.example.invalid/b');
INSERT INTO web_capture_checkpoints(check_id,settings_sha256,checkpoint_json) VALUES
(:'fixture_running_check',repeat('8',64),'{"pages":[{"raw_storage_path":"/var/lib/rockingest/evidence/fixture/inflight-raw.html", "normalized_storage_path":"/var/lib/rockingest/evidence/fixture/inflight-normalized.html", "relevant_assets":[{"storage_path":"/var/lib/rockingest/evidence/fixture/inflight.png"}]}]}');
CREATE TEMP TABLE expected_manifest(path text PRIMARY KEY);
-- Failure never authorizes discarding the captured checkpoint evidence.
UPDATE web_source_checks SET status='failed' WHERE id=:'fixture_running_check';
INSERT INTO expected_manifest(path) VALUES
('/var/lib/rockingest/evidence/fixture/kept.zip'),
('/var/lib/rockingest/evidence/fixture/kept-image.png'),
('/var/lib/rockingest/evidence/fixture/shared.html'),
('/var/lib/rockingest/evidence/fixture/unreferenced-not-purged.html'),
('/var/lib/rockingest/evidence/fixture/kept-manifest.json'),
('/var/lib/rockingest/evidence/fixture/inflight-raw.html'),
('/var/lib/rockingest/evidence/fixture/inflight-normalized.html'),
('/var/lib/rockingest/evidence/fixture/inflight.png');
CREATE TEMP TABLE actual_manifest(path text);
\o /tmp/unattended-reference-test.paths
\i /opt/rockingest/backup/evidence-reference-paths.sql
\o
\copy actual_manifest FROM '/tmp/unattended-reference-test.paths'
DO $$ BEGIN
  IF EXISTS(SELECT path FROM actual_manifest EXCEPT SELECT path FROM expected_manifest)
    OR EXISTS(SELECT path FROM expected_manifest EXCEPT SELECT path FROM actual_manifest) THEN
    RAISE EXCEPTION 'Backup does not retain exactly the unpurged and resumable capture evidence'; END IF;
END $$;
-- Prove the same consumer works before migration 054.
ALTER TABLE web_capture_checkpoints RENAME TO fixture_future_checkpoints;
DELETE FROM expected_manifest WHERE path LIKE '%/inflight%';
TRUNCATE actual_manifest;
\o /tmp/unattended-reference-test.paths
\i /opt/rockingest/backup/evidence-reference-paths.sql
\o
\copy actual_manifest FROM '/tmp/unattended-reference-test.paths'
DO $$ BEGIN
  IF EXISTS(SELECT path FROM actual_manifest EXCEPT SELECT path FROM expected_manifest)
    OR EXISTS(SELECT path FROM expected_manifest EXCEPT SELECT path FROM actual_manifest) THEN
    RAISE EXCEPTION 'Pre-054 recovery set compatibility failed'; END IF;
END $$;
ROLLBACK;
SELECT 'PASS: retained evidence, shared versions, unreceipted files, capture checkpoints, and pre-054 compatibility';
