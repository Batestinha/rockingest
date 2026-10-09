-- One reference set for capture and restore. Exclude bytes only when their
-- deletion has a native purge receipt; missing unreceipted bytes must fail.
WITH retained_snapshots AS (
  SELECT snapshot.* FROM web_snapshots snapshot
  LEFT JOIN source_snapshot_maintenance_discards discarded ON discarded.snapshot_id=snapshot.id
  WHERE NOT EXISTS(SELECT 1 FROM source_purge_receipts receipt
    WHERE receipt.source_document_id=COALESCE(snapshot.source_document_id,discarded.source_document_id))
), retained_versions AS (
  SELECT version.id AS web_page_version_id FROM web_page_versions version
  WHERE NOT EXISTS(SELECT 1 FROM web_snapshot_pages page WHERE page.web_page_version_id=version.id)
    OR EXISTS(SELECT 1 FROM web_snapshot_pages page JOIN retained_snapshots snapshot ON snapshot.id=page.web_snapshot_id
      WHERE page.web_page_version_id=version.id)
)
SELECT DISTINCT storage_path FROM (
  SELECT storage_path FROM source_documents WHERE NOT (metadata ? 'originalDeletedAt')
  UNION ALL SELECT image_storage_path FROM source_pages WHERE image_storage_path IS NOT NULL
  UNION ALL SELECT asset.storage_path FROM source_assets asset WHERE NOT EXISTS(
    SELECT 1 FROM source_purge_receipts receipt WHERE receipt.source_document_id=asset.source_document_id)
  UNION ALL SELECT storage_path FROM extraction_artifacts WHERE storage_path IS NOT NULL
  UNION ALL SELECT version.content_storage_path FROM web_page_versions version
    JOIN retained_versions retained ON retained.web_page_version_id=version.id
  UNION ALL SELECT version.screenshot_storage_path FROM web_page_versions version
    JOIN retained_versions retained ON retained.web_page_version_id=version.id WHERE version.screenshot_storage_path IS NOT NULL
  UNION ALL SELECT manifest_storage_path FROM retained_snapshots
  UNION ALL SELECT archive_storage_path FROM retained_snapshots WHERE archive_storage_path IS NOT NULL
) referenced(storage_path) ORDER BY storage_path;

-- A recovery set must be possible before migration 054 as well as after it.
SELECT to_regclass('public.web_capture_checkpoints') IS NOT NULL AS checkpoint_table_present \gset
\if :checkpoint_table_present
WITH retained_checkpoint_pages AS (
  SELECT page FROM web_capture_checkpoints checkpoint
  JOIN web_source_checks check_row ON check_row.id=checkpoint.check_id
  CROSS JOIN LATERAL jsonb_array_elements(checkpoint.checkpoint_json->'pages') page
)
SELECT DISTINCT storage_path FROM (
  SELECT page->>'raw_storage_path' FROM retained_checkpoint_pages
  UNION ALL SELECT page->>'normalized_storage_path' FROM retained_checkpoint_pages
  UNION ALL SELECT page->>'screenshot_storage_path' FROM retained_checkpoint_pages
  UNION ALL SELECT asset->>'storage_path' FROM retained_checkpoint_pages
    CROSS JOIN LATERAL jsonb_array_elements(page->'relevant_assets') asset
) referenced(storage_path) WHERE storage_path IS NOT NULL ORDER BY storage_path;
\endif

-- A yielded PDF can have durable model output before source_pages is written.
-- Retain both the stage JSON and its rendered page across backup and restore.
SELECT to_regclass('public.processing_checkpoints') IS NOT NULL AS stages_table_present \gset
\if :stages_table_present
SELECT DISTINCT path FROM processing_checkpoints checkpoint
  JOIN ingestion_runs run ON run.id=checkpoint.resource_id
  CROSS JOIN LATERAL (VALUES(checkpoint.evidence#>>'{result,storagePath}'),
    (checkpoint.evidence#>>'{result,imageStoragePath}')) referenced(path)
  WHERE checkpoint.resource_type='ingestion' AND checkpoint.state='verified'
    AND checkpoint.evidence->>'stage' IN('pdf_layout','pdf_tables','pdf_ocr')
    AND path IS NOT NULL AND NOT EXISTS(SELECT 1 FROM source_purge_receipts receipt
      WHERE receipt.source_document_id=run.source_document_id)
  ORDER BY path;
\endif
