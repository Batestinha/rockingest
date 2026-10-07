\set ON_ERROR_STOP on

DO $$
DECLARE
  bad bigint;
  fixture_snapshot_id uuid;
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '024_retire_local_catalog_ownership.sql'
  ) THEN
    RAISE EXCEPTION 'migration 024 receipt is absent; Catalog boundary invariants cannot be classified safely';
  END IF;

  SELECT count(*) INTO bad
  FROM catalog_proposal_snapshots snapshot
  LEFT JOIN codex_candidate_decision_proposals proposal
    ON proposal.id = snapshot.final_stamp_proposal_id
  LEFT JOIN review_decisions decision ON decision.id = snapshot.final_decision_id
  LEFT JOIN candidate_entities candidate ON candidate.id = snapshot.candidate_entity_id
  LEFT JOIN ingestion_runs run ON run.id = snapshot.ingestion_run_id
  LEFT JOIN source_documents document ON document.id = snapshot.source_document_id
  LEFT JOIN source_pages source_page ON source_page.id = snapshot.source_page_id
  LEFT JOIN web_snapshots web_snapshot ON web_snapshot.id = snapshot.web_snapshot_id
  LEFT JOIN web_snapshot_pages web_snapshot_page
    ON web_snapshot_page.id = snapshot.web_snapshot_page_id
  LEFT JOIN web_page_versions web_page_version
    ON web_page_version.id = snapshot.web_page_version_id
  WHERE snapshot.envelope_canonical_json::jsonb IS DISTINCT FROM snapshot.envelope_json
     OR snapshot.evidence_canonical_json::jsonb IS DISTINCT FROM snapshot.evidence_json
     OR encode(digest(convert_to(snapshot.envelope_canonical_json, 'UTF8'), 'sha256'), 'hex')
          IS DISTINCT FROM snapshot.envelope_sha256
     OR encode(digest(convert_to(snapshot.evidence_canonical_json, 'UTF8'), 'sha256'), 'hex')
          IS DISTINCT FROM snapshot.evidence_sha256
     OR snapshot.source_version IS DISTINCT FROM snapshot.envelope_json ->> 'sourceVersion'
     OR snapshot.idempotency_key IS DISTINCT FROM snapshot.envelope_json ->> 'idempotencyKey'
     OR snapshot.envelope_json ->> 'submittedByUserId'
          IS DISTINCT FROM snapshot.submitted_by_topomare_user_id::text
     OR proposal.final_reviewer_id IS DISTINCT FROM snapshot.submitted_by_topomare_user_id
     OR decision.reviewer_id IS DISTINCT FROM snapshot.submitted_by_topomare_user_id
     OR snapshot.evidence_json #>> '{finalStamp,finalReviewerId}'
          IS DISTINCT FROM snapshot.submitted_by_topomare_user_id::text
     OR snapshot.envelope_json ->> 'sourceRecordId'
          IS DISTINCT FROM 'candidate:' || snapshot.candidate_entity_id::text
     OR snapshot.envelope_json #>> '{provenance,0,reference}'
          IS DISTINCT FROM 'sha256:' || snapshot.source_document_sha256
     OR snapshot.evidence_json #>> '{sourceDocument,id}'
          IS DISTINCT FROM snapshot.source_document_id::text
     OR snapshot.evidence_json #>> '{sourceDocument,sha256}'
          IS DISTINCT FROM snapshot.source_document_sha256
     OR snapshot.evidence_json #>> '{sourceDocument,sourceKind}'
          IS DISTINCT FROM snapshot.source_document_kind
     OR proposal.id IS NULL
     OR decision.id IS NULL
     OR candidate.id IS NULL
     OR run.id IS NULL
     OR document.id IS NULL
     OR proposal.candidate_entity_id IS DISTINCT FROM snapshot.candidate_entity_id
     OR proposal.final_decision_id IS DISTINCT FROM snapshot.final_decision_id
     OR decision.candidate_entity_id IS DISTINCT FROM snapshot.candidate_entity_id
     OR candidate.ingestion_run_id IS DISTINCT FROM snapshot.ingestion_run_id
     OR candidate.source_document_id IS DISTINCT FROM snapshot.source_document_id
     OR candidate.source_page_id IS DISTINCT FROM snapshot.source_page_id
     OR run.source_document_id IS DISTINCT FROM snapshot.source_document_id
     OR document.source_kind IS DISTINCT FROM snapshot.source_document_kind
     OR document.sha256 IS DISTINCT FROM snapshot.source_document_sha256
     OR document.captured_at IS DISTINCT FROM snapshot.source_document_captured_at
     OR (
       snapshot.source_page_id IS NOT NULL
       AND (
         source_page.id IS NULL
         OR source_page.source_document_id IS DISTINCT FROM snapshot.source_document_id
         OR source_page.ingestion_run_id IS DISTINCT FROM snapshot.ingestion_run_id
       )
     )
     OR (
       snapshot.source_document_kind = 'file_upload'
       AND (
         snapshot.web_snapshot_id IS NOT NULL
         OR snapshot.web_snapshot_page_id IS NOT NULL
         OR snapshot.web_page_version_id IS NOT NULL
       )
     )
     OR (
       snapshot.source_document_kind = 'web_snapshot'
       AND (
         web_snapshot.id IS NULL
         OR web_snapshot.source_document_id IS DISTINCT FROM snapshot.source_document_id
         OR web_snapshot.manifest_sha256 IS DISTINCT FROM snapshot.web_snapshot_manifest_sha256
         OR web_snapshot.archive_sha256 IS DISTINCT FROM snapshot.web_snapshot_archive_sha256
         OR web_snapshot.captured_at IS DISTINCT FROM snapshot.source_document_captured_at
         OR (
           snapshot.source_page_id IS NOT NULL
           AND (
             web_snapshot_page.id IS NULL
             OR web_page_version.id IS NULL
             OR web_snapshot_page.web_snapshot_id IS DISTINCT FROM snapshot.web_snapshot_id
             OR web_snapshot_page.web_page_version_id IS DISTINCT FROM snapshot.web_page_version_id
           )
         )
       )
     );
  IF bad <> 0 THEN
    RAISE EXCEPTION 'Catalog restored snapshot invariant failures: %', bad;
  END IF;

  SELECT count(*) INTO bad
  FROM catalog_proposal_submission_receipts receipt
  JOIN catalog_proposal_snapshots snapshot ON snapshot.id = receipt.snapshot_id
  WHERE receipt.central_payload_sha256 IS DISTINCT FROM snapshot.envelope_sha256;
  IF bad <> 0 THEN
    RAISE EXCEPTION 'Catalog restored receipt digest failures: %', bad;
  END IF;

  SELECT count(*) INTO bad
  FROM catalog_proposal_snapshots snapshot
  WHERE (
    SELECT count(*) FROM catalog_proposal_audit_events audit
    WHERE audit.snapshot_id = snapshot.id AND audit.action = 'catalog.snapshot.sealed'
  ) <> 1
  OR (
    (SELECT count(*) FROM catalog_proposal_submission_receipts receipt
     WHERE receipt.snapshot_id = snapshot.id) = 1
  ) IS DISTINCT FROM (
    (SELECT count(*) FROM catalog_proposal_audit_events audit
     WHERE audit.snapshot_id = snapshot.id AND audit.action = 'catalog.proposal.submitted') = 1
  );
  IF bad <> 0 THEN
    RAISE EXCEPTION 'Catalog restored audit/receipt cardinality failures: %', bad;
  END IF;

  SELECT id INTO STRICT fixture_snapshot_id
  FROM catalog_proposal_snapshots
  WHERE final_stamp_proposal_id = '10000000-0000-4000-8000-000000000008'::uuid;

  IF (SELECT count(*) FROM catalog_proposal_snapshots) <> 1
     OR (SELECT count(*) FROM catalog_proposal_submission_receipts) <> 1
     OR (SELECT count(*) FROM catalog_proposal_audit_events) <> 2
     OR (SELECT count(*) FROM catalog_proposal_submission_receipts
         WHERE snapshot_id = fixture_snapshot_id) <> 1
     OR (SELECT count(*) FROM catalog_proposal_audit_events
         WHERE snapshot_id = fixture_snapshot_id) <> 2 THEN
    RAISE EXCEPTION 'rehearsal Catalog fixture counts are not exactly 1 snapshot / 1 receipt / 2 audits';
  END IF;

  IF (SELECT value_json FROM runtime_settings
      WHERE key = 'backup_restore_rehearsal_sentinel')
       IS DISTINCT FROM '{"schemaVersion":1,"value":"retained"}'::jsonb THEN
    RAISE EXCEPTION 'backup/restore runtime sentinel is missing or changed';
  END IF;
END;
$$;

SELECT 'restored Catalog evidence verified' AS result;
