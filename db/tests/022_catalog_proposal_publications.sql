BEGIN;

INSERT INTO source_documents (
  id, original_filename, media_type, sha256, storage_path,
  source_rights, source_kind, captured_at, created_at
) VALUES (
  '10000000-0000-4000-8000-000000000001',
  'catalog-boundary-web-snapshot.tar.zst',
  'application/vnd.topomare.web-snapshot+tar+zstd',
  repeat('a', 64),
  '/fixture/catalog-boundary-web-snapshot.tar.zst',
  'personal_use',
  'web_snapshot',
  '2026-08-14T10:11:12.123456Z',
  '2026-08-14T10:11:13.654321Z'
);

INSERT INTO web_sources (
  id, display_name, start_url, normalized_url, source_rights
) VALUES (
  '10000000-0000-4000-8000-00000000000a',
  'Catalog boundary web source',
  'https://example.test/serra-azul',
  'https://example.test/serra-azul',
  'personal_use'
);

INSERT INTO web_source_checks (
  id, web_source_id, trigger_kind, status, completed_at
) VALUES (
  '10000000-0000-4000-8000-00000000000b',
  '10000000-0000-4000-8000-00000000000a',
  'manual',
  'completed',
  '2026-08-14T10:11:12.123456Z'
);

INSERT INTO web_page_versions (
  id, web_source_id, requested_url, normalized_url, final_url,
  media_type, http_status, content_sha256, semantic_sha256,
  change_fingerprint_sha256, content_storage_path, captured_at
) VALUES (
  '10000000-0000-4000-8000-00000000000c',
  '10000000-0000-4000-8000-00000000000a',
  'https://example.test/serra-azul',
  'https://example.test/serra-azul',
  'https://example.test/serra-azul',
  'text/html',
  200,
  repeat('b', 64),
  repeat('c', 64),
  repeat('d', 64),
  '/fixture/web/serra-azul.html',
  '2026-08-14T10:11:12.123456Z'
);

INSERT INTO web_snapshots (
  id, web_source_id, web_source_check_id, source_document_id,
  status, manifest_sha256, manifest_storage_path,
  archive_sha256, archive_storage_path, page_count, change_count,
  captured_at, metadata_json
) VALUES (
  '10000000-0000-4000-8000-00000000000d',
  '10000000-0000-4000-8000-00000000000a',
  '10000000-0000-4000-8000-00000000000b',
  '10000000-0000-4000-8000-000000000001',
  'completed',
  repeat('e', 64),
  '/fixture/web/manifest.json',
  repeat('a', 64),
  '/fixture/catalog-boundary-web-snapshot.tar.zst',
  1,
  1,
  '2026-08-14T10:11:12.123456Z',
  '{"schemaVersion":"climbing-web-snapshot-v1","canonicalUrl":"https://example.test/serra-azul"}'
);

INSERT INTO web_snapshot_pages (
  id, web_snapshot_id, web_page_version_id, page_number,
  page_key, source_url, source_title
) VALUES (
  '10000000-0000-4000-8000-00000000000e',
  '10000000-0000-4000-8000-00000000000d',
  '10000000-0000-4000-8000-00000000000c',
  1,
  'https://example.test/serra-azul',
  'https://example.test/serra-azul',
  'Serra Azul'
);

INSERT INTO ingestion_runs (id, source_document_id, status)
VALUES (
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  'completed'
);

INSERT INTO source_pages (
  id, ingestion_run_id, source_document_id, web_snapshot_page_id,
  page_number, source_url, source_title, text_content
) VALUES (
  '10000000-0000-4000-8000-00000000000f',
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  '10000000-0000-4000-8000-00000000000e',
  1,
  'https://example.test/serra-azul',
  'Serra Azul',
  'Serra Azul bouldering'
);

INSERT INTO candidate_entities (
  id, ingestion_run_id, source_document_id, source_page_id, entity_type,
  raw_payload, normalized_payload, review_state
) VALUES (
  '10000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  '10000000-0000-4000-8000-00000000000f',
  'area',
  '{"entityType":"area","name":{"value":"Fixture Area"}}',
  '{"extractionSource":"deterministic","parserVersion":"fixture-v1"}',
  'approved'
);

INSERT INTO reviewers (id, display_name)
VALUES ('10000000-0000-4000-8000-000000000004', 'Fixture reviewer');

INSERT INTO review_decisions (
  id, candidate_entity_id, reviewer_id, decision, notes
) VALUES (
  '10000000-0000-4000-8000-000000000005',
  '10000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000004',
  'approved',
  'Explicit final stamp fixture'
);

INSERT INTO codex_candidate_decision_proposals (
  id, candidate_entity_id, status, requested_decision, applied_decision,
  proposed_decision_json, rationale, checked_citations, reviewer_name,
  final_reviewer_id, final_decision_id, finalized_at
) VALUES (
  '10000000-0000-4000-8000-000000000006',
  '10000000-0000-4000-8000-000000000003',
  'applied',
  'approved',
  'approved',
  '{"candidateId":"10000000-0000-4000-8000-000000000003","decision":"approved"}',
  'Fixture source evidence checked',
  true,
  'Fixture reviewer',
  '10000000-0000-4000-8000-000000000004',
  '10000000-0000-4000-8000-000000000005',
  '2026-08-14T10:20:00.000Z'
);

-- Independently valid rows used to prove that the snapshot trigger rejects
-- crossed foreign-key tuples instead of accepting each FK in isolation.
INSERT INTO source_documents (
  id, original_filename, media_type, sha256, storage_path,
  source_rights, source_kind, captured_at, created_at
) VALUES (
  '20000000-0000-4000-8000-000000000001',
  'crossed-web-snapshot.tar.zst',
  'application/vnd.topomare.web-snapshot+tar+zstd',
  repeat('f', 64),
  '/fixture/crossed-web-snapshot.tar.zst',
  'personal_use',
  'web_snapshot',
  '2026-08-14T10:11:12.123456Z',
  '2026-08-14T10:11:13.654321Z'
);

INSERT INTO source_pages (
  id, ingestion_run_id, source_document_id, page_number, text_content
) VALUES (
  '20000000-0000-4000-8000-00000000000f',
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  2,
  'Crossed page'
);

INSERT INTO candidate_entities (
  id, ingestion_run_id, source_document_id, source_page_id, entity_type,
  raw_payload, normalized_payload, review_state
) VALUES (
  '20000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  '10000000-0000-4000-8000-00000000000f',
  'area',
  '{"entityType":"area","name":{"value":"Crossed Area"}}',
  '{}',
  'approved'
);

INSERT INTO review_decisions (
  id, candidate_entity_id, reviewer_id, decision, notes
) VALUES (
  '20000000-0000-4000-8000-000000000005',
  '10000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000004',
  'approved',
  'Crossed decision'
);

CREATE TEMP TABLE catalog_fixture_snapshot
  (LIKE catalog_proposal_snapshots INCLUDING ALL);

WITH canonical AS (
  SELECT
    $envelope${"changes":[{"aliases":[],"entityKind":"PLACE","localRef":"candidate:10000000-0000-4000-8000-000000000003","name":"Fixture Area","placeKind":"AREA","visibility":"MEMBERS"}],"idempotencyKey":"climbing-ingest:final-stamp:10000000-0000-4000-8000-000000000006","provenance":[{"citation":"{\"candidateId\":\"10000000-0000-4000-8000-000000000003\",\"evidenceSha256\":\"2d4fee3edd9e68e5513a6d427b2b902f986a69485a7d3e2864b518c61b5a38b7\",\"finalStampProposalId\":\"10000000-0000-4000-8000-000000000006\",\"pageNumber\":1,\"sourceCapturedAt\":\"2026-08-14T10:11:12.123456Z\",\"sourceDocumentId\":\"10000000-0000-4000-8000-000000000001\",\"sourceKind\":\"web_snapshot\",\"sourcePageId\":\"10000000-0000-4000-8000-00000000000f\",\"webPageVersionId\":\"10000000-0000-4000-8000-00000000000c\",\"webSnapshotArchiveSha256\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"webSnapshotId\":\"10000000-0000-4000-8000-00000000000d\",\"webSnapshotManifestSha256\":\"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee\",\"webSnapshotPageId\":\"10000000-0000-4000-8000-00000000000e\"}","kind":"SOURCE_DOCUMENT","observedAt":"2026-08-14T10:11:12.123456Z","reference":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}],"schemaVersion":1,"sourceRecordId":"candidate:10000000-0000-4000-8000-000000000003","sourceSystem":"CLIMBING_INGEST","sourceVersion":"review:10000000-0000-4000-8000-000000000006:sha256:2d4fee3edd9e68e5513a6d427b2b902f986a69485a7d3e2864b518c61b5a38b7","submittedByUserId":"10000000-0000-4000-8000-000000000004"}$envelope$::text AS envelope_text,
    $evidence${"candidate":{"entityType":"area","id":"10000000-0000-4000-8000-000000000003","ingestionRunId":"10000000-0000-4000-8000-000000000002","normalizedPayload":{"extractionSource":"deterministic","parserVersion":"fixture-v1"},"rawPayload":{"entityType":"area","name":{"value":"Fixture Area"}},"reviewedPayload":{"entityType":"area","name":{"value":"Fixture Area"}},"sourceCitations":[]},"extractionArtifacts":[],"finalStamp":{"finalDecision":"approved","finalDecisionId":"10000000-0000-4000-8000-000000000005","finalReviewerId":"10000000-0000-4000-8000-000000000004","finalizedAt":"2026-08-14T10:20:00.000Z","notes":"Explicit final stamp fixture","proposalId":"10000000-0000-4000-8000-000000000006","proposedDecision":{"candidateId":"10000000-0000-4000-8000-000000000003","decision":"approved"},"safetyReport":{}},"schemaVersion":"climbing-ingest-catalog-snapshot-v1","selection":{"visibility":"MEMBERS"},"sourceDocument":{"capturedAt":"2026-08-14T10:11:12.123456Z","createdAt":"2026-08-14T10:11:13.654321Z","filename":"catalog-boundary-web-snapshot.tar.zst","id":"10000000-0000-4000-8000-000000000001","mediaType":"application/vnd.topomare.web-snapshot+tar+zstd","sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","sourceKind":"web_snapshot","sourceRights":"personal_use","storagePath":"/fixture/catalog-boundary-web-snapshot.tar.zst"},"sourcePage":{"artifact":{},"id":"10000000-0000-4000-8000-00000000000f","pageNumber":1,"textSha256":"d6ecd1459ff0bc25fee6b373dd84812f37ac4cc3cfa5ea3fb529adc463ad5096"},"webSnapshot":{"archiveSha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","capturedAt":"2026-08-14T10:11:12.123456Z","id":"10000000-0000-4000-8000-00000000000d","manifestSha256":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee","metadata":{"canonicalUrl":"https://example.test/serra-azul","schemaVersion":"climbing-web-snapshot-v1"},"status":"completed","webSourceCheckId":"10000000-0000-4000-8000-00000000000b","webSourceId":"10000000-0000-4000-8000-00000000000a"},"webSnapshotPage":{"capturedAt":"2026-08-14T10:11:12.123456Z","changeFingerprintSha256":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd","contentSha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","id":"10000000-0000-4000-8000-00000000000e","pageKey":"https://example.test/serra-azul","semanticSha256":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","sourceTitle":"Serra Azul","sourceUrl":"https://example.test/serra-azul","webPageVersionId":"10000000-0000-4000-8000-00000000000c"}}$evidence$::text AS evidence_text
), digests AS (
  SELECT
    envelope_text,
    evidence_text,
    encode(digest(convert_to(envelope_text, 'UTF8'), 'sha256'), 'hex') AS envelope_sha256,
    encode(digest(convert_to(evidence_text, 'UTF8'), 'sha256'), 'hex') AS evidence_sha256
  FROM canonical
)
INSERT INTO catalog_fixture_snapshot (
  id, final_stamp_proposal_id, final_decision_id, candidate_entity_id,
  ingestion_run_id, source_page_id,
  source_document_id, source_document_kind, source_document_sha256,
  source_document_captured_at, web_snapshot_id,
  web_snapshot_manifest_sha256, web_snapshot_archive_sha256,
  web_snapshot_page_id, web_page_version_id,
  submitted_by_topomare_user_id, source_version, idempotency_key,
  envelope_json, envelope_canonical_json, envelope_sha256,
  evidence_json, evidence_canonical_json, evidence_sha256
)
SELECT
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000006',
  '10000000-0000-4000-8000-000000000005',
  '10000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-00000000000f',
  '10000000-0000-4000-8000-000000000001',
  'web_snapshot',
  repeat('a', 64),
  '2026-08-14T10:11:12.123456Z',
  '10000000-0000-4000-8000-00000000000d',
  repeat('e', 64),
  repeat('a', 64),
  '10000000-0000-4000-8000-00000000000e',
  '10000000-0000-4000-8000-00000000000c',
  '10000000-0000-4000-8000-000000000004',
  'review:10000000-0000-4000-8000-000000000006:sha256:' || evidence_sha256,
  'climbing-ingest:final-stamp:10000000-0000-4000-8000-000000000006',
  envelope_text::jsonb,
  envelope_text,
  envelope_sha256,
  evidence_text::jsonb,
  evidence_text,
  evidence_sha256
FROM digests;

UPDATE source_documents
SET metadata = jsonb_build_object('originalDeletedAt', '2026-08-14T10:19:00.000Z')
WHERE id = '10000000-0000-4000-8000-000000000001';

DO $$
DECLARE
  fixture_row catalog_proposal_snapshots%ROWTYPE;
BEGIN
  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected pre-seal deleted-source rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected pre-seal deleted-source rejection' THEN
      RAISE;
    END IF;
    IF SQLERRM <> 'catalog proposal source-document evidence mismatch' THEN
      RAISE EXCEPTION 'unexpected pre-seal deleted-source error: %', SQLERRM;
    END IF;
  END;
END;
$$;

UPDATE source_documents
SET metadata = '{}'::jsonb
WHERE id = '10000000-0000-4000-8000-000000000001';

DO $$
DECLARE
  fixture_row catalog_proposal_snapshots%ROWTYPE;
BEGIN
  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000009';
  fixture_row.submitted_by_topomare_user_id := '10000000-0000-4000-8000-000000000008';
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected Final Stamp submitter rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected Final Stamp submitter rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'Catalog proposal submitter must be the Final Stamp reviewer' THEN
      RAISE EXCEPTION 'unexpected Final Stamp submitter error: %', SQLERRM;
    END IF;
  END;
END;
$$;

INSERT INTO catalog_proposal_snapshots
SELECT * FROM catalog_fixture_snapshot;

DO $$
DECLARE
  fixture_row catalog_proposal_snapshots%ROWTYPE;
BEGIN
  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000001';
  fixture_row.candidate_entity_id := '20000000-0000-4000-8000-000000000003';
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected crossed-candidate rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected crossed-candidate rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal final-stamp relation mismatch' THEN
      RAISE EXCEPTION 'unexpected crossed-candidate error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000002';
  fixture_row.final_decision_id := '20000000-0000-4000-8000-000000000005';
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected crossed-decision rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected crossed-decision rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal final-stamp relation mismatch' THEN
      RAISE EXCEPTION 'unexpected crossed-decision error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000003';
  fixture_row.source_document_id := '20000000-0000-4000-8000-000000000001';
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected crossed-document rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected crossed-document rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal final-stamp relation mismatch' THEN
      RAISE EXCEPTION 'unexpected crossed-document error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000004';
  fixture_row.source_page_id := '20000000-0000-4000-8000-00000000000f';
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected crossed-page rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected crossed-page rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal final-stamp relation mismatch' THEN
      RAISE EXCEPTION 'unexpected crossed-page error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000005';
  fixture_row.envelope_sha256 := repeat('f', 64);
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected exact-byte digest rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected exact-byte digest rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal exact JSON bytes or digest mismatch' THEN
      RAISE EXCEPTION 'unexpected exact-byte digest error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000006';
  fixture_row.envelope_json := jsonb_set(
    fixture_row.envelope_json,
    '{sourceRecordId}',
    to_jsonb('candidate:20000000-0000-4000-8000-000000000003'::text)
  );
  fixture_row.envelope_canonical_json := fixture_row.envelope_json::text;
  fixture_row.envelope_sha256 := encode(
    digest(convert_to(fixture_row.envelope_canonical_json, 'UTF8'), 'sha256'),
    'hex'
  );
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected envelope-binding rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected envelope-binding rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal envelope binding mismatch' THEN
      RAISE EXCEPTION 'unexpected envelope-binding error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000007';
  fixture_row.evidence_json := jsonb_set(
    fixture_row.evidence_json,
    '{candidate,id}',
    to_jsonb('20000000-0000-4000-8000-000000000003'::text)
  );
  fixture_row.evidence_canonical_json := fixture_row.evidence_json::text;
  fixture_row.evidence_sha256 := encode(
    digest(convert_to(fixture_row.evidence_canonical_json, 'UTF8'), 'sha256'),
    'hex'
  );
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected candidate-evidence rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected candidate-evidence rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal candidate evidence mismatch' THEN
      RAISE EXCEPTION 'unexpected candidate-evidence error: %', SQLERRM;
    END IF;
  END;

  SELECT * INTO STRICT fixture_row FROM catalog_fixture_snapshot;
  fixture_row.id := '30000000-0000-4000-8000-000000000008';
  fixture_row.source_version := 'review:wrong:sha256:' || fixture_row.evidence_sha256;
  BEGIN
    INSERT INTO catalog_proposal_snapshots SELECT fixture_row.*;
    RAISE EXCEPTION 'expected source-version rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected source-version rejection' THEN RAISE; END IF;
    IF SQLERRM <> 'catalog proposal envelope binding mismatch' THEN
      RAISE EXCEPTION 'unexpected source-version error: %', SQLERRM;
    END IF;
  END;
END;
$$;

INSERT INTO catalog_proposal_submission_receipts (
  snapshot_id, central_proposal_id, central_state,
  central_payload_sha256, central_created
) VALUES (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000009',
  'SUBMITTED',
  (SELECT envelope_sha256 FROM catalog_proposal_snapshots
    WHERE id = '10000000-0000-4000-8000-000000000007'),
  true
);

INSERT INTO catalog_proposal_audit_events (
  snapshot_id, actor_topomare_user_id, action
) VALUES (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000004',
  'catalog.snapshot.sealed'
), (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000004',
  'catalog.proposal.submitted'
);

DO $$
BEGIN
  BEGIN
    UPDATE catalog_proposal_snapshots
    SET source_version = source_version || ':mutated'
    WHERE id = '10000000-0000-4000-8000-000000000007';
    RAISE EXCEPTION 'expected snapshot mutation rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected snapshot mutation rejection' THEN
      RAISE;
    END IF;
  END;

  BEGIN
    DELETE FROM catalog_proposal_submission_receipts
    WHERE snapshot_id = '10000000-0000-4000-8000-000000000007';
    RAISE EXCEPTION 'expected receipt deletion rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected receipt deletion rejection' THEN
      RAISE;
    END IF;
  END;

  BEGIN
    UPDATE catalog_proposal_audit_events
    SET detail_json = '{"mutated":true}'
    WHERE snapshot_id = '10000000-0000-4000-8000-000000000007';
    RAISE EXCEPTION 'expected audit mutation rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected audit mutation rejection' THEN
      RAISE;
    END IF;
  END;

  BEGIN
    UPDATE source_documents
    SET status = 'processed',
        metadata = jsonb_build_object('operationalState', 'allowed'),
        updated_at = now()
    WHERE id = '10000000-0000-4000-8000-000000000001';
    IF NOT EXISTS (
      SELECT 1 FROM source_documents
      WHERE id = '10000000-0000-4000-8000-000000000001'
        AND status = 'processed'
        AND metadata->>'operationalState' = 'allowed'
    ) THEN
      RAISE EXCEPTION 'operational source-document update was not preserved';
    END IF;
  END;

  BEGIN
    UPDATE source_documents
    SET source_rights = 'mutated'
    WHERE id = '10000000-0000-4000-8000-000000000001';
    RAISE EXCEPTION 'expected source-document mutation rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected source-document mutation rejection' THEN
      RAISE;
    END IF;
  END;

  BEGIN
    UPDATE source_documents
    SET metadata = metadata || jsonb_build_object(
      'originalDeletedAt',
      '2026-08-14T10:30:00.000Z'
    )
    WHERE id = '10000000-0000-4000-8000-000000000001';
    RAISE EXCEPTION 'expected sealed deletion-marker rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected sealed deletion-marker rejection' THEN
      RAISE;
    END IF;
    IF SQLERRM <> 'sealed Catalog source evidence is immutable' THEN
      RAISE EXCEPTION 'unexpected sealed deletion-marker error: %', SQLERRM;
    END IF;
  END;

  BEGIN
    UPDATE web_snapshots
    SET metadata_json = '{"mutated":true}'
    WHERE id = '10000000-0000-4000-8000-00000000000d';
    RAISE EXCEPTION 'expected web-snapshot mutation rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected web-snapshot mutation rejection' THEN
      RAISE;
    END IF;
  END;

  BEGIN
    UPDATE web_snapshot_pages
    SET source_title = 'Mutated'
    WHERE id = '10000000-0000-4000-8000-00000000000e';
    RAISE EXCEPTION 'expected web-snapshot-page mutation rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected web-snapshot-page mutation rejection' THEN
      RAISE;
    END IF;
  END;

  BEGIN
    UPDATE web_page_versions
    SET title = 'Mutated'
    WHERE id = '10000000-0000-4000-8000-00000000000c';
    RAISE EXCEPTION 'expected web-page-version mutation rejection';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'expected web-page-version mutation rejection' THEN
      RAISE;
    END IF;
  END;
END;
$$;

ROLLBACK;
