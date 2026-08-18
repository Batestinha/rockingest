-- Migration 022 may already have been applied by an earlier backend-only
-- release. Its immutable rows did not contain enough structural web-capture
-- evidence or exact JSON bytes to reconstruct these bindings safely, so this
-- upgrade refuses to guess. An operator must inventory/replay any such rows
-- before retrying.
LOCK TABLE catalog_proposal_snapshots IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM catalog_proposal_snapshots) THEN
    RAISE EXCEPTION
      'Cannot add structural Catalog source evidence while legacy proposal snapshots exist; inventory and replay them through the reviewed cutover procedure';
  END IF;
END;
$$;

CREATE EXTENSION IF NOT EXISTS pgcrypto;

ALTER TABLE catalog_proposal_snapshots
  ADD COLUMN ingestion_run_id uuid NOT NULL
    REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  ADD COLUMN source_page_id uuid
    REFERENCES source_pages(id) ON DELETE RESTRICT,
  ADD COLUMN source_document_id uuid NOT NULL
    REFERENCES source_documents(id) ON DELETE RESTRICT,
  ADD COLUMN source_document_kind text NOT NULL
    CHECK (source_document_kind IN ('file_upload', 'web_snapshot')),
  ADD COLUMN source_document_sha256 text NOT NULL
    CHECK (source_document_sha256 ~ '^[a-f0-9]{64}$'),
  ADD COLUMN source_document_captured_at timestamptz NOT NULL,
  ADD COLUMN web_snapshot_id uuid
    REFERENCES web_snapshots(id) ON DELETE RESTRICT,
  ADD COLUMN web_snapshot_manifest_sha256 text
    CHECK (web_snapshot_manifest_sha256 IS NULL OR web_snapshot_manifest_sha256 ~ '^[a-f0-9]{64}$'),
  ADD COLUMN web_snapshot_archive_sha256 text
    CHECK (web_snapshot_archive_sha256 IS NULL OR web_snapshot_archive_sha256 ~ '^[a-f0-9]{64}$'),
  ADD COLUMN web_snapshot_page_id uuid
    REFERENCES web_snapshot_pages(id) ON DELETE RESTRICT,
  ADD COLUMN web_page_version_id uuid
    REFERENCES web_page_versions(id) ON DELETE RESTRICT,
  ADD COLUMN envelope_canonical_json text NOT NULL,
  ADD COLUMN evidence_canonical_json text NOT NULL,
  ADD CONSTRAINT catalog_proposal_snapshots_source_tuple_check CHECK (
    (
      source_document_kind = 'file_upload'
      AND web_snapshot_id IS NULL
      AND web_snapshot_manifest_sha256 IS NULL
      AND web_snapshot_archive_sha256 IS NULL
      AND web_snapshot_page_id IS NULL
      AND web_page_version_id IS NULL
    )
    OR (
      source_document_kind = 'web_snapshot'
      AND web_snapshot_id IS NOT NULL
      AND web_snapshot_manifest_sha256 IS NOT NULL
      AND web_snapshot_archive_sha256 = source_document_sha256
      AND (
        (web_snapshot_page_id IS NULL AND web_page_version_id IS NULL)
        OR (web_snapshot_page_id IS NOT NULL AND web_page_version_id IS NOT NULL)
      )
    )
  );

CREATE OR REPLACE FUNCTION validate_catalog_proposal_snapshot_source_evidence()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  proposal_record codex_candidate_decision_proposals%ROWTYPE;
  decision_record review_decisions%ROWTYPE;
  candidate_record candidate_entities%ROWTYPE;
  ingestion_record ingestion_runs%ROWTYPE;
  document_record source_documents%ROWTYPE;
  source_page_record source_pages%ROWTYPE;
  snapshot_record web_snapshots%ROWTYPE;
  snapshot_page_record web_snapshot_pages%ROWTYPE;
  page_version_record web_page_versions%ROWTYPE;
  reviewed_payload jsonb;
  selection_record jsonb;
  expected_change jsonb;
  expected_citation jsonb;
  artifact_record record;
  artifact_evidence jsonb;
  artifact_index integer := 0;
  expected_local_ref text;
  expected_idempotency_key text;
  expected_source_version text;
BEGIN
  -- Recompute both receipts from the exact bytes retained for retry. The JSONB
  -- projections must parse to those same bytes semantically; later API replay
  -- additionally requires these bytes to equal its canonical serializer.
  IF NEW.envelope_canonical_json::jsonb IS DISTINCT FROM NEW.envelope_json
     OR NEW.evidence_canonical_json::jsonb IS DISTINCT FROM NEW.evidence_json
     OR encode(digest(convert_to(NEW.envelope_canonical_json, 'UTF8'), 'sha256'), 'hex')
          IS DISTINCT FROM NEW.envelope_sha256
     OR encode(digest(convert_to(NEW.evidence_canonical_json, 'UTF8'), 'sha256'), 'hex')
          IS DISTINCT FROM NEW.evidence_sha256 THEN
    RAISE EXCEPTION 'catalog proposal exact JSON bytes or digest mismatch';
  END IF;

  IF jsonb_typeof(NEW.envelope_json) IS DISTINCT FROM 'object'
     OR NOT (NEW.envelope_json ?& ARRAY[
       'schemaVersion', 'sourceSystem', 'sourceRecordId', 'sourceVersion',
       'idempotencyKey', 'submittedByUserId', 'changes', 'provenance'
     ])
     OR NEW.envelope_json - ARRAY[
       'schemaVersion', 'sourceSystem', 'sourceRecordId', 'sourceVersion',
       'idempotencyKey', 'submittedByUserId', 'changes', 'provenance'
     ] <> '{}'::jsonb
     OR jsonb_typeof(NEW.evidence_json) IS DISTINCT FROM 'object'
     OR NOT (NEW.evidence_json ?& ARRAY[
       'schemaVersion', 'finalStamp', 'candidate', 'sourceDocument',
       'webSnapshot', 'webSnapshotPage', 'sourcePage',
       'extractionArtifacts', 'selection'
     ])
     OR NEW.evidence_json - ARRAY[
       'schemaVersion', 'finalStamp', 'candidate', 'sourceDocument',
       'webSnapshot', 'webSnapshotPage', 'sourcePage',
       'extractionArtifacts', 'selection'
     ] <> '{}'::jsonb THEN
    RAISE EXCEPTION 'catalog proposal envelope or evidence key set mismatch';
  END IF;

  -- Lock the entire reviewed relation in the same order as the API. This both
  -- rejects crossed-but-valid foreign keys and gives every value below one
  -- coherent snapshot.
  SELECT * INTO STRICT proposal_record
  FROM codex_candidate_decision_proposals
  WHERE id = NEW.final_stamp_proposal_id
  FOR SHARE;

  SELECT * INTO STRICT decision_record
  FROM review_decisions
  WHERE id = NEW.final_decision_id
  FOR SHARE;

  SELECT * INTO STRICT candidate_record
  FROM candidate_entities
  WHERE id = NEW.candidate_entity_id
  FOR SHARE;

  SELECT * INTO STRICT ingestion_record
  FROM ingestion_runs
  WHERE id = candidate_record.ingestion_run_id
  FOR SHARE;

  SELECT * INTO STRICT document_record
  FROM source_documents
  WHERE id = NEW.source_document_id
  FOR SHARE;

  IF proposal_record.status IS DISTINCT FROM 'applied'
     OR proposal_record.finalized_at IS NULL
     OR proposal_record.final_reviewer_id IS NULL
     OR proposal_record.candidate_entity_id IS DISTINCT FROM NEW.candidate_entity_id
     OR proposal_record.final_decision_id IS DISTINCT FROM NEW.final_decision_id
     OR proposal_record.applied_decision IS DISTINCT FROM decision_record.decision::text
     OR decision_record.candidate_entity_id IS DISTINCT FROM NEW.candidate_entity_id
     OR decision_record.reviewer_id IS DISTINCT FROM proposal_record.final_reviewer_id
     OR decision_record.decision::text NOT IN ('approved', 'edited')
     OR candidate_record.review_state IS DISTINCT FROM decision_record.decision::text
     OR candidate_record.ingestion_run_id IS DISTINCT FROM NEW.ingestion_run_id
     OR candidate_record.source_page_id IS DISTINCT FROM NEW.source_page_id
     OR candidate_record.source_document_id IS DISTINCT FROM NEW.source_document_id
     OR ingestion_record.source_document_id IS DISTINCT FROM NEW.source_document_id THEN
    RAISE EXCEPTION 'catalog proposal final-stamp relation mismatch';
  END IF;

  reviewed_payload := CASE
    WHEN decision_record.decision::text = 'edited' THEN decision_record.edited_payload
    ELSE candidate_record.raw_payload
  END;
  IF reviewed_payload IS NULL
     OR reviewed_payload ->> 'entityType' IS DISTINCT FROM candidate_record.entity_type::text THEN
    RAISE EXCEPTION 'catalog proposal reviewed candidate payload mismatch';
  END IF;

  IF NEW.evidence_json #>> '{schemaVersion}' IS DISTINCT FROM 'climbing-ingest-catalog-snapshot-v1' THEN
    RAISE EXCEPTION 'catalog proposal evidence schema mismatch';
  END IF;

  IF NEW.evidence_json #>> '{finalStamp,proposalId}' IS DISTINCT FROM NEW.final_stamp_proposal_id::text
     OR (NEW.evidence_json #>> '{finalStamp,finalizedAt}')::timestamptz
          IS DISTINCT FROM proposal_record.finalized_at
     OR NEW.evidence_json #>> '{finalStamp,finalReviewerId}'
          IS DISTINCT FROM proposal_record.final_reviewer_id::text
     OR NEW.evidence_json #>> '{finalStamp,finalDecisionId}' IS DISTINCT FROM NEW.final_decision_id::text
     OR NEW.evidence_json #>> '{finalStamp,finalDecision}' IS DISTINCT FROM decision_record.decision::text
     OR NEW.evidence_json #> '{finalStamp,notes}'
          IS DISTINCT FROM COALESCE(to_jsonb(decision_record.notes), 'null'::jsonb)
     OR NEW.evidence_json #> '{finalStamp,proposedDecision}'
          IS DISTINCT FROM proposal_record.proposed_decision_json
     OR NEW.evidence_json #> '{finalStamp,safetyReport}'
          IS DISTINCT FROM proposal_record.safety_report_json THEN
    RAISE EXCEPTION 'catalog proposal final-stamp evidence mismatch';
  END IF;

  IF NEW.evidence_json #>> '{candidate,id}' IS DISTINCT FROM NEW.candidate_entity_id::text
     OR NEW.evidence_json #>> '{candidate,ingestionRunId}'
          IS DISTINCT FROM candidate_record.ingestion_run_id::text
     OR NEW.evidence_json #>> '{candidate,entityType}' IS DISTINCT FROM candidate_record.entity_type::text
     OR NEW.evidence_json #> '{candidate,reviewedPayload}' IS DISTINCT FROM reviewed_payload
     OR NEW.evidence_json #> '{candidate,rawPayload}' IS DISTINCT FROM candidate_record.raw_payload
     OR NEW.evidence_json #> '{candidate,normalizedPayload}' IS DISTINCT FROM candidate_record.normalized_payload
     OR NEW.evidence_json #> '{candidate,sourceCitations}' IS DISTINCT FROM candidate_record.source_citations THEN
    RAISE EXCEPTION 'catalog proposal candidate evidence mismatch';
  END IF;

  IF NOT ((NEW.evidence_json -> 'finalStamp') ?& ARRAY[
       'proposalId', 'finalizedAt', 'finalReviewerId', 'finalDecisionId',
       'finalDecision', 'notes', 'proposedDecision', 'safetyReport'
     ])
     OR (NEW.evidence_json -> 'finalStamp') - ARRAY[
       'proposalId', 'finalizedAt', 'finalReviewerId', 'finalDecisionId',
       'finalDecision', 'notes', 'proposedDecision', 'safetyReport'
     ] <> '{}'::jsonb
     OR NOT ((NEW.evidence_json -> 'candidate') ?& ARRAY[
       'id', 'ingestionRunId', 'entityType', 'reviewedPayload',
       'rawPayload', 'normalizedPayload', 'sourceCitations'
     ])
     OR (NEW.evidence_json -> 'candidate') - ARRAY[
       'id', 'ingestionRunId', 'entityType', 'reviewedPayload',
       'rawPayload', 'normalizedPayload', 'sourceCitations'
     ] <> '{}'::jsonb
     OR NOT ((NEW.evidence_json -> 'sourceDocument') ?& ARRAY[
       'id', 'filename', 'mediaType', 'sha256', 'storagePath',
       'sourceRights', 'sourceKind', 'capturedAt', 'createdAt'
     ])
     OR (NEW.evidence_json -> 'sourceDocument') - ARRAY[
       'id', 'filename', 'mediaType', 'sha256', 'storagePath',
       'sourceRights', 'sourceKind', 'capturedAt', 'createdAt'
     ] <> '{}'::jsonb THEN
    RAISE EXCEPTION 'catalog proposal nested evidence key set mismatch';
  END IF;

  -- These row locks close the otherwise possible UPDATE-vs-INSERT race: an
  -- evidence mutation waits until this snapshot is visible, then its own
  -- immutability trigger rejects the change.
  IF document_record.metadata ? 'originalDeletedAt'
     OR document_record.source_kind IS DISTINCT FROM NEW.source_document_kind
     OR document_record.sha256 IS DISTINCT FROM NEW.source_document_sha256
     OR document_record.captured_at IS DISTINCT FROM NEW.source_document_captured_at
     OR NEW.evidence_json #>> '{sourceDocument,id}' IS DISTINCT FROM NEW.source_document_id::text
     OR NEW.evidence_json #>> '{sourceDocument,filename}' IS DISTINCT FROM document_record.original_filename
     OR NEW.evidence_json #>> '{sourceDocument,mediaType}' IS DISTINCT FROM document_record.media_type
     OR NEW.evidence_json #>> '{sourceDocument,storagePath}' IS DISTINCT FROM document_record.storage_path
     OR NEW.evidence_json #>> '{sourceDocument,sourceRights}' IS DISTINCT FROM document_record.source_rights
     OR NEW.evidence_json #>> '{sourceDocument,sourceKind}' IS DISTINCT FROM NEW.source_document_kind
     OR NEW.evidence_json #>> '{sourceDocument,sha256}' IS DISTINCT FROM NEW.source_document_sha256
     OR NEW.evidence_json #>> '{sourceDocument,capturedAt}' IS DISTINCT FROM
          to_char(document_record.captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
     OR NEW.evidence_json #>> '{sourceDocument,createdAt}' IS DISTINCT FROM
          to_char(document_record.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') THEN
    RAISE EXCEPTION 'catalog proposal source-document evidence mismatch';
  END IF;

  IF NEW.source_page_id IS NULL THEN
    IF COALESCE(NEW.evidence_json #> '{sourcePage}', 'null'::jsonb) <> 'null'::jsonb
       OR NEW.web_snapshot_page_id IS NOT NULL
       OR NEW.web_page_version_id IS NOT NULL THEN
      RAISE EXCEPTION 'catalog proposal has source-page evidence without a reviewed source page';
    END IF;
  ELSE
    SELECT * INTO STRICT source_page_record
    FROM source_pages
    WHERE id = NEW.source_page_id
    FOR SHARE;

    IF source_page_record.source_document_id IS DISTINCT FROM NEW.source_document_id
       OR source_page_record.ingestion_run_id IS DISTINCT FROM candidate_record.ingestion_run_id
       OR NEW.evidence_json #>> '{sourcePage,id}' IS DISTINCT FROM source_page_record.id::text
       OR (NEW.evidence_json #>> '{sourcePage,pageNumber}')::integer
            IS DISTINCT FROM source_page_record.page_number
       OR NEW.evidence_json #>> '{sourcePage,textSha256}' IS DISTINCT FROM
            encode(digest(
              convert_to(to_jsonb(COALESCE(source_page_record.text_content, ''))::text, 'UTF8'),
              'sha256'
            ), 'hex')
       OR NEW.evidence_json #> '{sourcePage,artifact}' IS DISTINCT FROM source_page_record.artifact
       OR NOT ((NEW.evidence_json -> 'sourcePage') ?& ARRAY[
            'id', 'pageNumber', 'textSha256', 'artifact'
          ])
       OR (NEW.evidence_json -> 'sourcePage') - ARRAY[
            'id', 'pageNumber', 'textSha256', 'artifact'
          ] <> '{}'::jsonb THEN
      RAISE EXCEPTION 'catalog proposal source-page evidence mismatch';
    END IF;
  END IF;

  IF NEW.source_document_kind = 'file_upload' THEN
    IF COALESCE(NEW.evidence_json #> '{webSnapshot}', 'null'::jsonb) <> 'null'::jsonb
       OR COALESCE(NEW.evidence_json #> '{webSnapshotPage}', 'null'::jsonb) <> 'null'::jsonb
       OR (NEW.source_page_id IS NOT NULL AND source_page_record.web_snapshot_page_id IS NOT NULL) THEN
      RAISE EXCEPTION 'file-upload Catalog evidence contains a web snapshot';
    END IF;
  ELSE
    SELECT * INTO STRICT snapshot_record
    FROM web_snapshots
    WHERE id = NEW.web_snapshot_id
    FOR SHARE;

    IF snapshot_record.source_document_id IS DISTINCT FROM NEW.source_document_id
       OR snapshot_record.manifest_sha256 IS DISTINCT FROM NEW.web_snapshot_manifest_sha256
       OR snapshot_record.archive_sha256 IS DISTINCT FROM NEW.web_snapshot_archive_sha256
       OR snapshot_record.captured_at IS DISTINCT FROM NEW.source_document_captured_at
       OR NEW.evidence_json #>> '{webSnapshot,id}' IS DISTINCT FROM NEW.web_snapshot_id::text
       OR NEW.evidence_json #>> '{webSnapshot,webSourceId}'
            IS DISTINCT FROM snapshot_record.web_source_id::text
       OR NEW.evidence_json #>> '{webSnapshot,webSourceCheckId}'
            IS DISTINCT FROM snapshot_record.web_source_check_id::text
       OR NEW.evidence_json #>> '{webSnapshot,status}' IS DISTINCT FROM snapshot_record.status
       OR NEW.evidence_json #>> '{webSnapshot,manifestSha256}'
            IS DISTINCT FROM NEW.web_snapshot_manifest_sha256
       OR NEW.evidence_json #>> '{webSnapshot,archiveSha256}'
            IS DISTINCT FROM NEW.web_snapshot_archive_sha256
       OR NEW.evidence_json #>> '{webSnapshot,capturedAt}' IS DISTINCT FROM
            to_char(snapshot_record.captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
       OR NEW.evidence_json #> '{webSnapshot,metadata}' IS DISTINCT FROM snapshot_record.metadata_json
       OR NOT ((NEW.evidence_json -> 'webSnapshot') ?& ARRAY[
            'id', 'webSourceId', 'webSourceCheckId', 'status',
            'manifestSha256', 'archiveSha256', 'capturedAt', 'metadata'
          ])
       OR (NEW.evidence_json -> 'webSnapshot') - ARRAY[
            'id', 'webSourceId', 'webSourceCheckId', 'status',
            'manifestSha256', 'archiveSha256', 'capturedAt', 'metadata'
          ] <> '{}'::jsonb THEN
      RAISE EXCEPTION 'catalog proposal web-snapshot evidence mismatch';
    END IF;

    IF NEW.source_page_id IS NOT NULL THEN
      IF source_page_record.web_snapshot_page_id IS DISTINCT FROM NEW.web_snapshot_page_id THEN
        RAISE EXCEPTION 'catalog proposal reviewed page is not bound to the web snapshot page';
      END IF;

      SELECT * INTO STRICT snapshot_page_record
      FROM web_snapshot_pages
      WHERE id = NEW.web_snapshot_page_id
      FOR SHARE;

      SELECT * INTO STRICT page_version_record
      FROM web_page_versions
      WHERE id = NEW.web_page_version_id
      FOR SHARE;

      IF snapshot_page_record.web_snapshot_id IS DISTINCT FROM NEW.web_snapshot_id
         OR snapshot_page_record.web_page_version_id IS DISTINCT FROM NEW.web_page_version_id
         OR page_version_record.web_source_id IS DISTINCT FROM snapshot_record.web_source_id
         OR NEW.evidence_json #>> '{webSnapshotPage,id}' IS DISTINCT FROM NEW.web_snapshot_page_id::text
         OR NEW.evidence_json #>> '{webSnapshotPage,webPageVersionId}'
              IS DISTINCT FROM NEW.web_page_version_id::text
         OR NEW.evidence_json #>> '{webSnapshotPage,pageKey}' IS DISTINCT FROM snapshot_page_record.page_key
         OR NEW.evidence_json #>> '{webSnapshotPage,sourceUrl}' IS DISTINCT FROM snapshot_page_record.source_url
         OR NEW.evidence_json #> '{webSnapshotPage,sourceTitle}'
              IS DISTINCT FROM COALESCE(to_jsonb(snapshot_page_record.source_title), 'null'::jsonb)
         OR NEW.evidence_json #>> '{webSnapshotPage,contentSha256}' IS DISTINCT FROM page_version_record.content_sha256
         OR NEW.evidence_json #>> '{webSnapshotPage,semanticSha256}' IS DISTINCT FROM page_version_record.semantic_sha256
         OR NEW.evidence_json #>> '{webSnapshotPage,changeFingerprintSha256}'
              IS DISTINCT FROM page_version_record.change_fingerprint_sha256
         OR NEW.evidence_json #>> '{webSnapshotPage,capturedAt}' IS DISTINCT FROM
              to_char(page_version_record.captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
         OR NOT ((NEW.evidence_json -> 'webSnapshotPage') ?& ARRAY[
              'id', 'webPageVersionId', 'pageKey', 'sourceUrl', 'sourceTitle',
              'contentSha256', 'semanticSha256', 'changeFingerprintSha256', 'capturedAt'
            ])
         OR (NEW.evidence_json -> 'webSnapshotPage') - ARRAY[
              'id', 'webPageVersionId', 'pageKey', 'sourceUrl', 'sourceTitle',
              'contentSha256', 'semanticSha256', 'changeFingerprintSha256', 'capturedAt'
            ] <> '{}'::jsonb THEN
        RAISE EXCEPTION 'catalog proposal web-page evidence mismatch';
      END IF;
    ELSIF COALESCE(NEW.evidence_json #> '{webSnapshotPage}', 'null'::jsonb) <> 'null'::jsonb THEN
      RAISE EXCEPTION 'catalog proposal has unbound web-page evidence';
    END IF;
  END IF;

  IF jsonb_typeof(NEW.evidence_json -> 'extractionArtifacts') IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'catalog proposal extraction-artifact evidence is not an array';
  END IF;
  FOR artifact_record IN
    SELECT ea.*
    FROM extraction_artifacts ea
    WHERE ea.ingestion_run_id = candidate_record.ingestion_run_id
      AND (ea.source_page_id = NEW.source_page_id OR ea.source_page_id IS NULL)
    ORDER BY ea.created_at, ea.id
  LOOP
    artifact_evidence := NEW.evidence_json #> ARRAY['extractionArtifacts', artifact_index::text];
    IF artifact_evidence IS NULL
       OR artifact_evidence ->> 'id' IS DISTINCT FROM artifact_record.id::text
       OR artifact_evidence ->> 'artifactType' IS DISTINCT FROM artifact_record.artifact_type
       OR artifact_evidence ->> 'extractorName' IS DISTINCT FROM artifact_record.extractor_name
       OR artifact_evidence -> 'extractorVersion'
            IS DISTINCT FROM COALESCE(to_jsonb(artifact_record.extractor_version), 'null'::jsonb)
       OR artifact_evidence -> 'payload' IS DISTINCT FROM artifact_record.payload
       OR artifact_evidence -> 'confidence'
            IS DISTINCT FROM COALESCE(to_jsonb(artifact_record.confidence::double precision), 'null'::jsonb)
       OR artifact_evidence ->> 'createdAt' IS DISTINCT FROM
            to_char(artifact_record.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
       OR artifact_evidence - ARRAY[
            'id', 'artifactType', 'extractorName', 'extractorVersion',
            'payload', 'confidence', 'createdAt'
          ] <> '{}'::jsonb THEN
      RAISE EXCEPTION 'catalog proposal extraction-artifact evidence mismatch';
    END IF;
    artifact_index := artifact_index + 1;
  END LOOP;
  IF jsonb_array_length(NEW.evidence_json -> 'extractionArtifacts') IS DISTINCT FROM artifact_index THEN
    RAISE EXCEPTION 'catalog proposal extraction-artifact count mismatch';
  END IF;

  selection_record := NEW.evidence_json -> 'selection';
  IF jsonb_typeof(selection_record) IS DISTINCT FROM 'object'
     OR NOT (selection_record ? 'visibility')
     OR selection_record - ARRAY[
       'visibility', 'targetCatalogEntityId', 'baseCatalogVersion',
       'parentCatalogEntityId', 'boulderCatalogEntityId'
     ] <> '{}'::jsonb
     OR (selection_record ->> 'visibility') NOT IN ('PRIVATE', 'MEMBERS', 'PUBLIC')
     OR (selection_record ? 'targetCatalogEntityId') IS DISTINCT FROM
          (selection_record ? 'baseCatalogVersion') THEN
    RAISE EXCEPTION 'catalog proposal selection mismatch';
  END IF;

  expected_local_ref := 'candidate:' || NEW.candidate_entity_id::text;
  expected_idempotency_key := 'climbing-ingest:final-stamp:' || NEW.final_stamp_proposal_id::text;
  expected_source_version := 'review:' || NEW.final_stamp_proposal_id::text
    || ':sha256:' || NEW.evidence_sha256;
  expected_change := jsonb_build_object(
    'localRef', expected_local_ref,
    'visibility', selection_record ->> 'visibility'
  );
  IF selection_record ? 'targetCatalogEntityId' THEN
    PERFORM (selection_record ->> 'targetCatalogEntityId')::uuid;
    expected_change := expected_change || jsonb_build_object(
      'targetCatalogEntityId', selection_record ->> 'targetCatalogEntityId',
      'baseCatalogVersion', (selection_record ->> 'baseCatalogVersion')::integer
    );
  END IF;

  IF candidate_record.entity_type::text = 'area' THEN
    IF selection_record ? 'boulderCatalogEntityId' THEN
      RAISE EXCEPTION 'Catalog area selection contains a boulder mapping';
    END IF;
    expected_change := expected_change || jsonb_build_object(
      'entityKind', 'PLACE',
      'placeKind', 'AREA',
      'name', btrim(reviewed_payload #>> '{name,value}'),
      'aliases', '[]'::jsonb
    );
    IF selection_record ? 'parentCatalogEntityId' THEN
      PERFORM (selection_record ->> 'parentCatalogEntityId')::uuid;
      expected_change := expected_change || jsonb_build_object(
        'parent', jsonb_build_object(
          'kind', 'CATALOG',
          'catalogEntityId', selection_record ->> 'parentCatalogEntityId'
        )
      );
    END IF;
  ELSIF candidate_record.entity_type::text IN ('crag', 'sector') THEN
    IF NOT (selection_record ? 'parentCatalogEntityId')
       OR selection_record ? 'boulderCatalogEntityId' THEN
      RAISE EXCEPTION 'Catalog place selection hierarchy mismatch';
    END IF;
    PERFORM (selection_record ->> 'parentCatalogEntityId')::uuid;
    expected_change := expected_change || jsonb_build_object(
      'entityKind', 'PLACE',
      'placeKind', CASE candidate_record.entity_type::text WHEN 'crag' THEN 'CRAG' ELSE 'SECTOR' END,
      'parent', jsonb_build_object(
        'kind', 'CATALOG',
        'catalogEntityId', selection_record ->> 'parentCatalogEntityId'
      ),
      'name', btrim(reviewed_payload #>> '{name,value}'),
      'aliases', '[]'::jsonb
    );
  ELSIF candidate_record.entity_type::text = 'boulder_problem' THEN
    IF NOT (selection_record ? 'boulderCatalogEntityId')
       OR selection_record ? 'parentCatalogEntityId' THEN
      RAISE EXCEPTION 'Catalog boulder-problem selection hierarchy mismatch';
    END IF;
    PERFORM (selection_record ->> 'boulderCatalogEntityId')::uuid;
    expected_change := expected_change || jsonb_build_object(
      'entityKind', 'PROBLEM',
      'boulder', jsonb_build_object(
        'kind', 'CATALOG',
        'catalogEntityId', selection_record ->> 'boulderCatalogEntityId'
      ),
      'name', btrim(reviewed_payload #>> '{name,value}'),
      'gradeSystem', reviewed_payload ->> 'gradeSystem'
    );
    IF NULLIF(btrim(reviewed_payload #>> '{grade,value}'), '') IS NOT NULL THEN
      expected_change := expected_change || jsonb_build_object(
        'gradeValue', btrim(reviewed_payload #>> '{grade,value}')
      );
    END IF;
    IF NULLIF(btrim(reviewed_payload #>> '{description,value}'), '') IS NOT NULL THEN
      expected_change := expected_change || jsonb_build_object(
        'description', btrim(reviewed_payload #>> '{description,value}')
      );
    END IF;
  ELSE
    RAISE EXCEPTION 'reviewed candidate type cannot be represented by Catalog proposal schema version 1';
  END IF;

  expected_citation := jsonb_build_object(
    'candidateId', NEW.candidate_entity_id::text,
    'finalStampProposalId', NEW.final_stamp_proposal_id::text,
    'sourceDocumentId', NEW.source_document_id::text,
    'sourceKind', NEW.source_document_kind,
    'sourceCapturedAt', to_char(
      NEW.source_document_captured_at AT TIME ZONE 'UTC',
      'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
    ),
    'sourcePageId', CASE
      WHEN NEW.source_page_id IS NULL THEN NULL
      ELSE NEW.source_page_id::text
    END,
    'pageNumber', CASE
      WHEN candidate_record.source_page_id IS NULL THEN NULL
      ELSE source_page_record.page_number
    END,
    'webSnapshotId', CASE WHEN NEW.web_snapshot_id IS NULL THEN NULL ELSE NEW.web_snapshot_id::text END,
    'webSnapshotManifestSha256', NEW.web_snapshot_manifest_sha256,
    'webSnapshotArchiveSha256', NEW.web_snapshot_archive_sha256,
    'webSnapshotPageId', CASE
      WHEN NEW.web_snapshot_page_id IS NULL THEN NULL ELSE NEW.web_snapshot_page_id::text
    END,
    'webPageVersionId', CASE
      WHEN NEW.web_page_version_id IS NULL THEN NULL ELSE NEW.web_page_version_id::text
    END,
    'evidenceSha256', NEW.evidence_sha256
  );

  IF NEW.source_version IS DISTINCT FROM expected_source_version
     OR NEW.idempotency_key IS DISTINCT FROM expected_idempotency_key
     OR NEW.envelope_json #>> '{schemaVersion}' IS DISTINCT FROM '1'
     OR NEW.envelope_json #>> '{sourceSystem}' IS DISTINCT FROM 'CLIMBING_INGEST'
     OR NEW.envelope_json #>> '{sourceRecordId}' IS DISTINCT FROM expected_local_ref
     OR NEW.envelope_json #>> '{sourceVersion}' IS DISTINCT FROM expected_source_version
     OR NEW.envelope_json #>> '{idempotencyKey}' IS DISTINCT FROM expected_idempotency_key
     OR NEW.envelope_json #>> '{submittedByUserId}'
          IS DISTINCT FROM NEW.submitted_by_topomare_user_id::text
     OR jsonb_typeof(NEW.envelope_json -> 'changes') IS DISTINCT FROM 'array'
     OR jsonb_array_length(NEW.envelope_json -> 'changes') IS DISTINCT FROM 1
     OR NEW.envelope_json #> '{changes,0}' IS DISTINCT FROM expected_change
     OR jsonb_typeof(NEW.envelope_json -> 'provenance') IS DISTINCT FROM 'array'
     OR jsonb_array_length(NEW.envelope_json -> 'provenance') IS DISTINCT FROM 1
     OR NEW.envelope_json #>> '{provenance,0,kind}' IS DISTINCT FROM 'SOURCE_DOCUMENT'
     OR NOT ((NEW.envelope_json #> '{provenance,0}') ?& ARRAY[
          'kind', 'reference', 'citation', 'observedAt'
        ])
     OR (NEW.envelope_json #> '{provenance,0}') - ARRAY[
          'kind', 'reference', 'citation', 'observedAt'
        ] <> '{}'::jsonb
     OR NEW.envelope_json #>> '{provenance,0,reference}'
          IS DISTINCT FROM 'sha256:' || NEW.source_document_sha256
     OR NEW.envelope_json #>> '{provenance,0,observedAt}' IS DISTINCT FROM
          to_char(NEW.source_document_captured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
     OR (NEW.envelope_json #>> '{provenance,0,citation}')::jsonb
          IS DISTINCT FROM expected_citation THEN
    RAISE EXCEPTION 'catalog proposal envelope binding mismatch';
  END IF;

  RETURN NEW;
END;
$$;

CREATE TRIGGER catalog_proposal_snapshots_source_evidence
BEFORE INSERT ON catalog_proposal_snapshots
FOR EACH ROW EXECUTE FUNCTION validate_catalog_proposal_snapshot_source_evidence();

CREATE OR REPLACE FUNCTION prevent_sealed_catalog_source_evidence_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_TABLE_NAME = 'source_documents' THEN
    IF EXISTS (SELECT 1 FROM catalog_proposal_snapshots WHERE source_document_id = OLD.id) THEN
      IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'sealed Catalog source evidence is immutable';
      END IF;
      IF OLD.original_filename IS DISTINCT FROM NEW.original_filename
         OR OLD.media_type IS DISTINCT FROM NEW.media_type
         OR OLD.sha256 IS DISTINCT FROM NEW.sha256
         OR OLD.storage_path IS DISTINCT FROM NEW.storage_path
         OR OLD.source_rights IS DISTINCT FROM NEW.source_rights
         OR OLD.source_kind IS DISTINCT FROM NEW.source_kind
         OR OLD.captured_at IS DISTINCT FROM NEW.captured_at
         OR OLD.created_at IS DISTINCT FROM NEW.created_at
         OR OLD.metadata -> 'originalDeletedAt'
              IS DISTINCT FROM NEW.metadata -> 'originalDeletedAt' THEN
        RAISE EXCEPTION 'sealed Catalog source evidence is immutable';
      END IF;
    END IF;
  ELSIF (TG_TABLE_NAME = 'web_snapshots' AND EXISTS (
          SELECT 1 FROM catalog_proposal_snapshots WHERE web_snapshot_id = OLD.id
        ))
     OR (TG_TABLE_NAME = 'web_snapshot_pages' AND EXISTS (
          SELECT 1 FROM catalog_proposal_snapshots WHERE web_snapshot_page_id = OLD.id
        ))
     OR (TG_TABLE_NAME = 'web_page_versions' AND EXISTS (
          SELECT 1 FROM catalog_proposal_snapshots WHERE web_page_version_id = OLD.id
        )) THEN
    RAISE EXCEPTION 'sealed Catalog source evidence is immutable';
  END IF;

  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER source_documents_catalog_evidence_immutable
BEFORE UPDATE OR DELETE ON source_documents
FOR EACH ROW EXECUTE FUNCTION prevent_sealed_catalog_source_evidence_mutation();

CREATE TRIGGER web_snapshots_catalog_evidence_immutable
BEFORE UPDATE OR DELETE ON web_snapshots
FOR EACH ROW EXECUTE FUNCTION prevent_sealed_catalog_source_evidence_mutation();

CREATE TRIGGER web_snapshot_pages_catalog_evidence_immutable
BEFORE UPDATE OR DELETE ON web_snapshot_pages
FOR EACH ROW EXECUTE FUNCTION prevent_sealed_catalog_source_evidence_mutation();

CREATE TRIGGER web_page_versions_catalog_evidence_immutable
BEFORE UPDATE OR DELETE ON web_page_versions
FOR EACH ROW EXECUTE FUNCTION prevent_sealed_catalog_source_evidence_mutation();

COMMENT ON COLUMN catalog_proposal_snapshots.source_document_id IS
  'Direct immutable binding to the reviewed source document; introduced append-only after migration 022.';

COMMENT ON COLUMN catalog_proposal_snapshots.source_page_id IS
  'Direct immutable binding to the reviewed source page, when the candidate is page-scoped.';

COMMENT ON COLUMN catalog_proposal_snapshots.envelope_canonical_json IS
  'Exact canonical UTF-8 JSON bytes hashed by envelope_sha256 and revalidated before every replay.';

COMMENT ON COLUMN catalog_proposal_snapshots.evidence_canonical_json IS
  'Exact canonical UTF-8 JSON bytes hashed by evidence_sha256 and revalidated before every replay.';
