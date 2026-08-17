BEGIN;

INSERT INTO source_documents (
  id, original_filename, media_type, sha256, storage_path
) VALUES (
  '10000000-0000-4000-8000-000000000001',
  'catalog-boundary-fixture.pdf',
  'application/pdf',
  repeat('a', 64),
  '/fixture/catalog-boundary-fixture.pdf'
);

INSERT INTO ingestion_runs (id, source_document_id, status)
VALUES (
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  'completed'
);

INSERT INTO candidate_entities (
  id, ingestion_run_id, source_document_id, entity_type,
  raw_payload, normalized_payload, review_state
) VALUES (
  '10000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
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
  now()
);

INSERT INTO catalog_proposal_snapshots (
  id, final_stamp_proposal_id, final_decision_id, candidate_entity_id,
  submitted_by_topomare_user_id, source_version, idempotency_key,
  envelope_json, envelope_sha256, evidence_json, evidence_sha256
) VALUES (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000006',
  '10000000-0000-4000-8000-000000000005',
  '10000000-0000-4000-8000-000000000003',
  '10000000-0000-4000-8000-000000000008',
  'review:fixture:sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
  'climbing-ingest:final-stamp:10000000-0000-4000-8000-000000000006',
  '{"schemaVersion":1,"sourceSystem":"CLIMBING_INGEST"}',
  repeat('b', 64),
  '{"schemaVersion":"climbing-ingest-catalog-snapshot-v1"}',
  repeat('c', 64)
);

INSERT INTO catalog_proposal_submission_receipts (
  snapshot_id, central_proposal_id, central_state,
  central_payload_sha256, central_created
) VALUES (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000009',
  'SUBMITTED',
  repeat('b', 64),
  true
);

INSERT INTO catalog_proposal_audit_events (
  snapshot_id, actor_topomare_user_id, action
) VALUES (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000008',
  'catalog.snapshot.sealed'
), (
  '10000000-0000-4000-8000-000000000007',
  '10000000-0000-4000-8000-000000000008',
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
END;
$$;

ROLLBACK;
