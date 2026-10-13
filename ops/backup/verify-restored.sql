\set ON_ERROR_STOP on

DO $verification$
DECLARE
  relation_name text;
  role_name text;
  retirement_applied boolean;
  subscription_applied boolean;
  immutability_applied boolean;
  evidence_review_applied boolean;
  qr_capture_applied boolean;
  scheduling_applied boolean;
  ocr_generations_applied boolean;
  topo_records_applied boolean;
  review_receipts_applied boolean;
  unattended_applied boolean;
  source_queue_applied boolean;
  adaptive_routing_applied boolean;
BEGIN
  FOREACH relation_name IN ARRAY ARRAY[
    'areas', 'crags', 'sectors', 'walls', 'routes', 'pitches',
    'route_aliases', 'topo_images', 'route_topo_links', 'approaches',
    'parking_locations', 'access_notes', 'hazard_notes', 'source_citations'
  ] LOOP
    IF to_regclass(format('public.%I', relation_name)) IS NOT NULL THEN
      RAISE EXCEPTION 'restored database contains retired Catalog relation %', relation_name;
    END IF;
  END LOOP;

  FOREACH relation_name IN ARRAY ARRAY[
    'schema_migrations', 'source_documents', 'source_pages', 'source_assets',
    'extraction_artifacts', 'rendered_page_tables', 'web_sources',
    'web_page_versions', 'web_snapshots', 'web_snapshot_pages',
    'heavy_job_attempts', 'backup_recovery_sets', 'restore_rehearsal_receipts',
    'deployment_receipts', 'catalog_proposal_snapshots',
    'catalog_proposal_submission_receipts'
  ] LOOP
    IF to_regclass(format('public.%I', relation_name)) IS NULL THEN
      RAISE EXCEPTION 'restored database is missing required Rockingest relation %', relation_name;
    END IF;
  END LOOP;

  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '027_workspace_and_codex_subscription.sql'
  ) INTO subscription_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '028_retire_model_api_control.sql'
  ) INTO retirement_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '029_immutable_source_artifacts.sql'
  ) INTO immutability_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations WHERE filename = '036_reconciliation_coordinator.sql'
  ) INTO evidence_review_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations WHERE filename='037_qr_capture_requests.sql'
  ) INTO qr_capture_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations WHERE filename='044_ocr_processing_generations.sql'
  ) INTO ocr_generations_applied;
  SELECT EXISTS (SELECT 1 FROM schema_migrations
    WHERE filename='047_source_record_exports.sql') INTO topo_records_applied;
  SELECT EXISTS (SELECT 1 FROM schema_migrations
    WHERE filename='053_ai_extraction_review_completion.sql') INTO review_receipts_applied;
  SELECT EXISTS (SELECT 1 FROM schema_migrations
    WHERE filename='054_unattended_agents_and_fact_decisions.sql') INTO unattended_applied;
  SELECT EXISTS (SELECT 1 FROM schema_migrations
    WHERE filename='045_source_queue_workflow.sql') INTO source_queue_applied;
  SELECT EXISTS (SELECT 1 FROM schema_migrations
    WHERE filename='062_adaptive_task_routing.sql') INTO adaptive_routing_applied;

  IF EXISTS(SELECT 1 FROM schema_migrations WHERE filename='063_native_task_configurations.sql') THEN
    IF NOT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='agent_calls' AND column_name='reasoning_settings')
      OR NOT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='agent_connection_tests' AND column_name='reasoning_settings')
      OR position('NEW.reasoning_settings' IN pg_get_functiondef('protect_agent_call'::regproc))=0
      OR EXISTS(SELECT 1 FROM processing_settings WHERE NOT (routing->'tasks' ?& ARRAY['topo_extraction','topo_verification','runtime_review','candidate_review','fact_correction','parser_repair','targeted_repair'])) THEN
      RAISE EXCEPTION 'restored native task configurations or immutable provider settings are incomplete';
    END IF;
  END IF;

  IF EXISTS(SELECT 1 FROM schema_migrations WHERE filename='066_agent_readiness.sql') THEN
    IF to_regprocedure('public.rockingest_task_readiness(text)') IS NULL
      OR to_regclass('public.one_running_agent_check_per_account') IS NULL
      OR NOT has_function_privilege('climbing_runtime','public.rockingest_task_readiness(text)','EXECUTE')
      OR NOT has_column_privilege('climbing_runtime','public.agent_connections','auth_blocked_revision','UPDATE') THEN
      RAISE EXCEPTION 'Restored account readiness or runtime authority is incomplete';
    END IF;
  END IF;
  IF EXISTS(SELECT 1 FROM schema_migrations WHERE filename='067_parser_fixture_readiness.sql') THEN
    IF NOT EXISTS(SELECT 1 FROM pg_index WHERE indexrelid=to_regclass('public.one_live_auto_patch_per_cluster')
        AND indisunique AND indisvalid)
      OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='parser_gap_fixture_changed' AND tgenabled='O')
      OR NOT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
        AND table_name='parser_gap_clusters' AND column_name='fixture_evidence_digest') THEN
      RAISE EXCEPTION 'Restored fixture readiness or repair uniqueness is incomplete';
    END IF;
  END IF;
  IF EXISTS(SELECT 1 FROM schema_migrations WHERE filename='065_source_page_presentation.sql') THEN
    IF to_regclass('public.source_page_presentation_jobs') IS NULL
      OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='immutable_page_presentation_job' AND tgenabled='O')
      OR has_table_privilege('climbing_api','public.source_page_presentation_jobs','INSERT') THEN
      RAISE EXCEPTION 'Page presentation storage or authority checks failed';
    END IF;
  END IF;
  IF EXISTS(SELECT 1 FROM schema_migrations WHERE filename='064_fact_feedback.sql') THEN
    IF to_regclass('public.fact_feedback_batches') IS NULL OR to_regclass('public.fact_repair_revisions') IS NULL
      OR to_regclass('public.fact_feedback_patches') IS NULL
      OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='immutable_fact_feedback' AND tgenabled='O')
      OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='fact_repair_receipts' AND tgenabled='O')
      OR has_table_privilege('climbing_runtime','public.fact_feedback_batches','INSERT') THEN
      RAISE EXCEPTION 'restored fact feedback authority is incomplete';
    END IF;
  END IF;
  IF adaptive_routing_applied THEN
    IF to_regclass('public.agent_task_assessments') IS NULL
      OR NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='immutable_agent_task_assessment' AND tgenabled='O' AND NOT tgisinternal)
      OR NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='validate_agent_task_assessment' AND tgenabled='O' AND NOT tgisinternal) THEN
      RAISE EXCEPTION 'restored adaptive task assessment boundary is incomplete';
    END IF;
    IF has_table_privilege('climbing_runtime','public.agent_task_assessments','UPDATE,DELETE,TRUNCATE')
      OR has_table_privilege('climbing_api','public.agent_task_assessments','UPDATE,DELETE,TRUNCATE')
      OR NOT has_table_privilege('climbing_runtime','public.agent_task_assessments','INSERT')
      OR NOT has_table_privilege('climbing_api','public.agent_task_assessments','INSERT')
      OR NOT has_table_privilege('climbing_backup','public.agent_task_assessments','SELECT')
      OR has_column_privilege('climbing_runtime','public.processing_settings','routing','UPDATE') THEN
      RAISE EXCEPTION 'restored adaptive routing assessment or assignment authority has drifted';
    END IF;
    IF EXISTS(SELECT 1 FROM processing_settings WHERE routing IS NULL OR routing->>'version' IS DISTINCT FROM CASE WHEN EXISTS(SELECT 1 FROM schema_migrations WHERE filename='063_native_task_configurations.sql') THEN '3' ELSE '2' END)
      OR EXISTS(SELECT 1 FROM agent_task_assessments a JOIN agent_calls c ON c.id=a.call_id
        WHERE c.state<>'succeeded' OR c.configuration_key IS NULL) THEN
      RAISE EXCEPTION 'restored adaptive routing policies or assessment bindings are invalid';
    END IF;
  END IF;

  IF topo_records_applied THEN
    FOREACH relation_name IN ARRAY ARRAY[
      'topo_record_revisions','topo_page_visual_checks','topo_export_approvals'
    ] LOOP
      IF to_regclass(format('public.%I',relation_name)) IS NULL THEN
        RAISE EXCEPTION 'restored topo evidence relation is missing: %',relation_name;
      END IF;
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY[
      'topo_record_revisions_append_only','topo_page_visual_checks_append_only','topo_export_approvals_append_only'
    ] LOOP
      IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname=relation_name AND tgenabled='O' AND NOT tgisinternal) THEN
        RAISE EXCEPTION 'restored topo evidence trigger is missing: %',relation_name;
      END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM topo_export_approvals approval
      JOIN topo_record_revisions revision ON revision.id=approval.revision_id
      WHERE approval.source_document_id IS DISTINCT FROM revision.source_document_id
        OR approval.artifact->>'revisionId' IS DISTINCT FROM revision.id::text
        OR approval.artifact#>>'{source,documentId}' IS DISTINCT FROM revision.source_document_id::text
        OR approval.artifact#>>'{source,sha256}' IS DISTINCT FROM revision.source_sha256
        OR approval.artifact#>>'{source,evidenceSha256}' IS DISTINCT FROM revision.source_evidence_sha256
        OR approval.artifact#>>'{run,id}' IS DISTINCT FROM revision.ingestion_run_id::text
        OR approval.artifact#>>'{run,sha256}' IS DISTINCT FROM revision.run_sha256
        OR approval.artifact->'records' IS DISTINCT FROM revision.records
        OR approval.artifact->>'recordsSha256' IS DISTINCT FROM revision.records_sha256
        OR approval.artifact#>>'{review,status}' IS DISTINCT FROM 'approved'
        OR approval.artifact#>>'{review,reviewSetSha256}' IS DISTINCT FROM approval.review_set_sha256
    ) THEN RAISE EXCEPTION 'restored topo approval differs from its retained source revision'; END IF;
  END IF;

  IF review_receipts_applied THEN
    IF to_regclass('public.runtime_review_completion_receipts') IS NULL
      OR NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='immutable_runtime_review_receipt' AND tgenabled='O' AND NOT tgisinternal)
      OR NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='validate_runtime_review_receipt' AND tgenabled='O' AND NOT tgisinternal) THEN
      RAISE EXCEPTION 'restored native review receipt boundary is incomplete';
    END IF;
  END IF;

  IF EXISTS(SELECT 1 FROM schema_migrations WHERE filename='074_runtime_review_units.sql') THEN
    IF to_regclass('public.runtime_review_unit_receipts') IS NULL
      OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='immutable_runtime_review_unit_receipts' AND tgenabled='O' AND NOT tgisinternal)
      OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='validate_runtime_review_unit_receipts' AND tgenabled='O' AND NOT tgisinternal) THEN
      RAISE EXCEPTION 'restored review unit receipt boundary is incomplete';
    END IF;
  END IF;

  IF unattended_applied THEN
    FOREACH relation_name IN ARRAY ARRAY[
      'agent_connections','processing_settings','agent_calls','agent_connection_tests',
      'agent_attempt_receipts','source_pipeline_progress','fact_decisions','fact_correction_jobs',
      'fact_correction_verifications','web_capture_checkpoints','source_labels','approved_delivery_outbox'
    ] LOOP
      IF to_regclass(format('public.%I',relation_name)) IS NULL THEN
        RAISE EXCEPTION 'restored unattended processing relation is missing: %',relation_name;
      END IF;
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY[
      'immutable_agent_attempt_receipt','immutable_agent_call','immutable_fact_decision',
      'immutable_fact_correction_verification','immutable_approved_delivery_payload',
      'topo_agent_call_receipt','correction_agent_call_receipt','fact_decision_epoch'
    ] LOOP
      IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname=relation_name AND tgenabled='O' AND NOT tgisinternal) THEN
        RAISE EXCEPTION 'restored unattended processing trigger is missing: %',relation_name;
      END IF;
    END LOOP;
    IF has_any_column_privilege('climbing_runtime','public.fact_decisions','INSERT,UPDATE')
      OR has_table_privilege('climbing_runtime','public.fact_decisions','DELETE,TRUNCATE')
      OR NOT has_table_privilege('climbing_api','public.fact_decisions','INSERT')
      OR has_any_column_privilege('climbing_api','public.fact_decisions','UPDATE')
      OR has_table_privilege('climbing_api','public.fact_decisions','DELETE,TRUNCATE')
      OR has_any_column_privilege('climbing_runtime','public.approved_delivery_outbox','INSERT,UPDATE')
      OR has_table_privilege('climbing_runtime','public.approved_delivery_outbox','DELETE,TRUNCATE')
      OR has_any_column_privilege('climbing_api','public.agent_attempt_receipts','INSERT')
      OR has_column_privilege('climbing_runtime','public.processing_settings','assignments','UPDATE')
      OR has_column_privilege('climbing_runtime','public.processing_settings','fallbacks','UPDATE')
      OR has_column_privilege('climbing_runtime','public.processing_settings','monthly_api_budget_usd','UPDATE') THEN
      RAISE EXCEPTION 'restored unattended processing retained human approval or assignment authority';
    END IF;
    IF EXISTS (SELECT 1 FROM fact_decisions decision JOIN ingestion_runs run ON run.id=decision.ingestion_run_id
      WHERE run.source_document_id IS DISTINCT FROM decision.source_document_id)
      OR EXISTS (SELECT 1 FROM approved_delivery_outbox delivery JOIN source_documents document ON document.id=delivery.source_document_id
        JOIN ingestion_runs run ON run.id=delivery.ingestion_run_id
        WHERE run.source_document_id IS DISTINCT FROM delivery.source_document_id
          OR delivery.payload_json->>'submittedByUserId' IS DISTINCT FROM delivery.approving_user_id::text
          OR delivery.payload_json->>'sourceDocumentId' IS DISTINCT FROM delivery.source_document_id::text
          OR delivery.payload_json->>'ingestionRunId' IS DISTINCT FROM delivery.ingestion_run_id::text
          OR delivery.payload_json->>'sourceSha256' IS DISTINCT FROM document.sha256
          OR delivery.payload_json->>'idempotencyKey' IS DISTINCT FROM delivery.idempotency_key::text
          OR (delivery.state='delivered' AND (delivery.receipt->>'payloadSha256' IS DISTINCT FROM delivery.payload_sha256
            OR delivery.receipt->>'idempotencyKey' IS DISTINCT FROM delivery.idempotency_key::text))) THEN
      RAISE EXCEPTION 'restored fact decision or approved delivery lost its source or human binding';
    END IF;
    IF EXISTS (SELECT 1 FROM approved_delivery_outbox delivery
      CROSS JOIN LATERAL jsonb_array_elements(delivery.payload_json->'facts') fact
      LEFT JOIN fact_decisions decision ON decision.id::text=fact#>>'{approval,id}'
      LEFT JOIN topo_export_approvals legacy ON legacy.id::text=fact#>>'{approval,id}'
      LEFT JOIN source_pages page ON page.id::text=fact#>>'{citation,pageId}'
      WHERE page.id IS NULL OR page.source_document_id::text IS DISTINCT FROM fact#>>'{citation,sourceDocumentId}'
        OR fact#>>'{approval,kind}' NOT IN('fact_decision','topo_export')
        OR (fact#>>'{approval,kind}'='fact_decision' AND (
          decision.id IS NULL OR decision.decision<>'approved'
          OR decision.source_document_id::text IS DISTINCT FROM fact#>>'{approval,documentId}'
          OR decision.reviewer_user_id::text IS DISTINCT FROM fact#>>'{approval,actorUserId}'
          OR decision.fact_sha256 IS DISTINCT FROM fact#>>'{approval,factSha256}'
          OR decision.evidence_sha256 IS DISTINCT FROM fact#>>'{approval,evidenceSha256}'
          OR decision.subject_key IS DISTINCT FROM fact->>'subjectKey'
          OR decision.field_name IS DISTINCT FROM fact->>'field'
          OR decision.value_json IS DISTINCT FROM fact->'value'))
        OR (fact#>>'{approval,kind}'='topo_export' AND (
          legacy.id IS NULL OR legacy.source_document_id::text IS DISTINCT FROM fact#>>'{approval,documentId}'
          OR legacy.approved_by_user_id::text IS DISTINCT FROM fact#>>'{approval,actorUserId}')))
    THEN RAISE EXCEPTION 'restored delivery fact differs from its original human approval or citation'; END IF;
  END IF;

  IF ocr_generations_applied THEN
    FOREACH relation_name IN ARRAY ARRAY[
      'ocr_stack_manifests','processing_generations','processing_generation_revisions',
      'verified_extraction_expectations','quality_attempts','ocr_improvement_receipts',
      'source_finalization_checkpoints'
    ] LOOP
      IF to_regclass(format('public.%I',relation_name)) IS NULL THEN
        RAISE EXCEPTION 'restored OCR generation relation is missing: %',relation_name;
      END IF;
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY[
      'processing_generation_identity','quality_attempt_identity','improvement_receipt_verified',
      'ocr_retry_requires_attempt','document_review_generation_changed'
    ] LOOP
      IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname=relation_name AND tgenabled='O' AND NOT tgisinternal) THEN
        RAISE EXCEPTION 'restored OCR generation trigger is missing: %',relation_name;
      END IF;
    END LOOP;
    IF EXISTS(SELECT 1 FROM processing_generations generation
      WHERE NOT generation.legacy AND generation.state IN('final','needs_review') AND (
        generation.final_source_document_id IS NULL OR generation.finalized_at IS NULL OR
        (SELECT count(*) FROM source_finalization_checkpoints checkpoint
          WHERE checkpoint.generation_id=generation.id AND checkpoint.passed)<>4
      )) THEN
      RAISE EXCEPTION 'restored finalized OCR generation is incomplete';
    END IF;
  END IF;

  IF qr_capture_applied THEN
    FOREACH relation_name IN ARRAY ARRAY['qr_capture_requests','qr_capture_attempts'] LOOP
      IF to_regclass(format('public.%I',relation_name)) IS NULL THEN
        RAISE EXCEPTION 'restored QR capture relation is missing: %',relation_name;
      END IF;
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY['qr_capture_requests_source_binding','qr_capture_requests_identity_immutable','qr_capture_attempts_immutable','qr_capture_attempts_source_binding'] LOOP
      IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname=relation_name AND tgenabled='O' AND NOT tgisinternal) THEN
        RAISE EXCEPTION 'restored QR capture trigger is missing: %',relation_name;
      END IF;
    END LOOP;
    IF EXISTS(SELECT 1 FROM qr_capture_attempts attempt LEFT JOIN qr_capture_requests request ON request.id=attempt.request_id
      WHERE request.id IS NULL) THEN RAISE EXCEPTION 'restored QR capture attempt has lost its source request'; END IF;
  END IF;

  IF evidence_review_applied THEN
    FOREACH relation_name IN ARRAY ARRAY[
      'source_works', 'source_edition_assertions', 'source_bibliography_observations',
      'source_priority_policy_versions', 'candidate_identity_contexts', 'evidence_citations',
      'review_subjects', 'review_subject_revisions', 'review_subject_stamps', 'evidence_review_operations',
      'reconciliation_clusters', 'reconciliation_membership_events', 'reconciliation_field_observations',
      'reconciliation_match_decisions', 'reconciliation_lineage_events',
      'source_asset_evidence', 'source_asset_pixel_attestations', 'ocr_adjudications', 'ocr_retry_jobs',
      'place_evidence_items', 'place_interpretation_revision_items', 'evidence_computation_jobs',
      'source_upload_sessions', 'catalog_subject_publication_snapshots', 'catalog_subject_publication_receipts',
      'source_asset_crop_requests', 'reconciliation_run_receipts', 'reconciliation_candidate_match_inputs',
      'reconciliation_coordinator_state', 'reconciliation_source_index_state'
    ] LOOP
      IF to_regclass(format('public.%I', relation_name)) IS NULL THEN
        RAISE EXCEPTION 'restored evidence review relation is missing: %', relation_name;
      END IF;
    END LOOP;
    IF EXISTS (
      SELECT 1 FROM catalog_subject_publication_snapshots snapshot
      LEFT JOIN review_subject_stamps stamp ON stamp.id=snapshot.final_stamp_id
      LEFT JOIN review_subject_revisions revision ON revision.subject_id=snapshot.subject_id AND revision.revision=snapshot.subject_revision
      WHERE stamp.id IS NULL OR revision.subject_id IS NULL OR stamp.decision IS DISTINCT FROM 'approve'
        OR stamp.subject_id IS DISTINCT FROM snapshot.subject_id OR stamp.revision IS DISTINCT FROM snapshot.subject_revision
        OR stamp.reviewer_topomare_user_id IS DISTINCT FROM snapshot.submitted_by_user_id
        OR snapshot.envelope->>'submittedByUserId' IS DISTINCT FROM snapshot.submitted_by_user_id::text
        OR snapshot.envelope->>'idempotencyKey' IS DISTINCT FROM snapshot.id::text
        OR snapshot.evidence->'subject'->'payload' IS DISTINCT FROM revision.payload_json
        OR snapshot.evidence->'subject'->'stamp'->>'id' IS DISTINCT FROM stamp.id::text
        OR snapshot.envelope_canonical_json::jsonb IS DISTINCT FROM snapshot.envelope
        OR snapshot.evidence_canonical_json::jsonb IS DISTINCT FROM snapshot.evidence
        OR encode(digest(convert_to(snapshot.envelope_canonical_json,'UTF8'),'sha256'),'hex') IS DISTINCT FROM snapshot.envelope_sha256
        OR encode(digest(convert_to(snapshot.evidence_canonical_json,'UTF8'),'sha256'),'hex') IS DISTINCT FROM snapshot.evidence_sha256
    ) THEN RAISE EXCEPTION 'restored subject publication violates its immutable human stamp or evidence digest'; END IF;
    IF EXISTS (
      SELECT 1 FROM catalog_subject_publication_receipts receipt
      LEFT JOIN catalog_subject_publication_snapshots snapshot ON snapshot.id=receipt.snapshot_id
      WHERE snapshot.id IS NULL OR receipt.central_payload_sha256 IS DISTINCT FROM snapshot.envelope_sha256
    ) OR EXISTS (
      SELECT 1 FROM catalog_subject_publication_receipts GROUP BY snapshot_id HAVING count(DISTINCT central_proposal_id)>1
    ) OR EXISTS (
      SELECT 1 FROM catalog_subject_publication_receipts GROUP BY central_proposal_id HAVING count(DISTINCT snapshot_id)>1
    ) THEN RAISE EXCEPTION 'restored subject receipt does not bind exactly one immutable publication'; END IF;
    FOREACH relation_name IN ARRAY ARRAY[
      'source_works', 'evidence_citations', 'source_bibliography_observations', 'source_edition_assertions',
      'source_priority_policy_versions', 'candidate_identity_contexts',
      'review_subjects', 'review_subject_revisions', 'review_subject_stamps', 'evidence_review_operations',
      'reconciliation_clusters', 'reconciliation_membership_events', 'reconciliation_field_observations',
      'reconciliation_match_decisions', 'reconciliation_lineage_events', 'source_asset_pixel_attestations',
      'catalog_subject_publication_snapshots', 'catalog_subject_publication_receipts', 'source_asset_crop_requests',
      'place_evidence_items', 'place_interpretation_revision_items', 'reconciliation_run_receipts', 'reconciliation_candidate_match_inputs'
    ] LOOP
      IF NOT has_table_privilege('climbing_api', format('public.%I',relation_name), 'SELECT')
        OR NOT has_table_privilege('climbing_api', format('public.%I',relation_name), 'INSERT')
        OR has_any_column_privilege('climbing_api', format('public.%I',relation_name), 'UPDATE')
        OR has_table_privilege('climbing_api', format('public.%I',relation_name), 'DELETE,TRUNCATE')
        OR NOT has_table_privilege('climbing_runtime', format('public.%I',relation_name), 'SELECT')
        OR has_any_column_privilege('climbing_runtime', format('public.%I',relation_name), 'INSERT')
        OR has_any_column_privilege('climbing_runtime', format('public.%I',relation_name), 'UPDATE')
        OR has_table_privilege('climbing_runtime', format('public.%I',relation_name), 'DELETE,TRUNCATE') THEN
        RAISE EXCEPTION 'restored human evidence privileges are invalid: %', relation_name;
      END IF;
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY[
      'review_subject_revisions_immutable', 'review_subject_stamps_immutable',
      'source_asset_evidence_immutable', 'source_asset_pixel_attestations_immutable', 'ocr_adjudications_immutable',
      'place_evidence_items_immutable', 'place_interpretation_revision_items_immutable',
      'catalog_subject_snapshot_valid', 'catalog_subject_receipt_valid', 'catalog_subject_snapshots_immutable',
      'catalog_subject_receipts_immutable', 'catalog_subject_snapshots_no_truncate', 'catalog_subject_receipts_no_truncate',
      'source_asset_crop_requests_immutable', 'source_asset_crop_requests_no_truncate',
      'reconciliation_run_receipts_immutable', 'reconciliation_match_inputs_immutable'
    ] LOOP
      IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname=relation_name AND tgenabled='O' AND NOT tgisinternal) THEN
        RAISE EXCEPTION 'restored evidence review trigger is missing: %', relation_name;
      END IF;
    END LOOP;
    IF to_regprocedure('public.rockingest_page_adjudications_complete(uuid)') IS NULL
      OR NOT has_function_privilege('climbing_api','public.rockingest_page_adjudications_complete(uuid)','EXECUTE')
      OR NOT has_function_privilege('climbing_runtime','public.rockingest_page_adjudications_complete(uuid)','EXECUTE') THEN
      RAISE EXCEPTION 'restored OCR readiness helper permission is missing';
    END IF;
  END IF;

  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '039_codex_account_login.sql'
  ) INTO scheduling_applied;

  IF scheduling_applied THEN
    IF NOT EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'ingestion_runs'
        AND column_name = 'service_class'
    ) OR NOT EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'ingestion_runs'
        AND column_name = 'next_page_number'
    ) THEN
      RAISE EXCEPTION 'restored ingestion scheduling checkpoints are incomplete';
    END IF;
  END IF;

  IF subscription_applied THEN
    IF to_regclass('public.workspace_audit_events') IS NULL
       OR to_regclass('public.codex_jobs') IS NULL
       OR to_regclass('public.codex_runtime_events') IS NULL THEN
      RAISE EXCEPTION 'restored subscription job and audit relations are incomplete';
    END IF;
  END IF;

  FOREACH relation_name IN ARRAY ARRAY[
    'model_provider_state', 'model_credential_versions',
    'model_credential_audit_events', 'model_workload_assignments',
    'model_budget_ledgers', 'model_usage_reservations',
    'codex_usage_cross_checks', 'llm_usage_events'
  ] LOOP
    IF retirement_applied
       AND to_regclass(format('public.%I', relation_name)) IS NOT NULL THEN
      RAISE EXCEPTION 'restored database retained retired API-control relation %', relation_name;
    ELSIF NOT retirement_applied
       AND to_regclass(format('public.%I', relation_name)) IS NULL THEN
      RAISE EXCEPTION 'pre-retirement restore is missing rollback relation %', relation_name;
    END IF;
  END LOOP;

  IF retirement_applied AND NOT EXISTS (
    SELECT 1
    FROM pg_proc procedure
    JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'public'
      AND procedure.proname = 'reject_runtime_provider_secret'
      AND NOT procedure.prosecdef
  ) THEN
    RAISE EXCEPTION 'retired provider-secret runtime-setting guard is missing';
  END IF;

  IF EXISTS (
    SELECT 1 FROM catalog_proposal_snapshots snapshot
    JOIN codex_candidate_decision_proposals proposal
      ON proposal.id = snapshot.final_stamp_proposal_id
    WHERE proposal.final_reviewer_id IS NULL
       OR proposal.final_reviewer_id IS DISTINCT FROM snapshot.submitted_by_topomare_user_id
  ) THEN
    RAISE EXCEPTION 'restored sealed proposal violates the Final Stamp identity invariant';
  END IF;
  IF EXISTS (
    SELECT 1 FROM catalog_proposal_submission_receipts receipt
    JOIN catalog_proposal_snapshots snapshot ON snapshot.id = receipt.snapshot_id
    WHERE receipt.central_payload_sha256 IS DISTINCT FROM snapshot.envelope_sha256
  ) THEN
    RAISE EXCEPTION 'restored proposal receipt does not bind its sealed envelope';
  END IF;

  FOREACH role_name IN ARRAY ARRAY['climbing_runtime', 'climbing_backup', 'climbing_api']
  LOOP
    IF NOT EXISTS (
      SELECT 1 FROM pg_roles
      WHERE rolname = role_name
        AND rolcanlogin = false
        AND NOT rolsuper
        AND NOT rolcreatedb
        AND NOT rolcreaterole
        AND NOT rolreplication
        AND NOT rolbypassrls
    ) THEN
      RAISE EXCEPTION 'isolated restored role % is absent or overprivileged', role_name;
    END IF;
  END LOOP;

  IF has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'INSERT')
     OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'INSERT')
     OR NOT has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'DELETE') THEN
    RAISE EXCEPTION 'restored runtime ACLs grant forbidden mutation or migration access';
  END IF;

  IF EXISTS (
    SELECT 1
    FROM pg_proc procedure
    JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'public'
      AND procedure.prokind IN ('f', 'p')
      AND NOT EXISTS (
        SELECT 1
        FROM pg_depend dependency
        WHERE dependency.classid = 'pg_proc'::regclass
          AND dependency.objid = procedure.oid
          AND dependency.deptype = 'e'
      )
      AND (
        has_function_privilege('climbing_backup', procedure.oid, 'EXECUTE')
        OR EXISTS (SELECT 1 FROM aclexplode(COALESCE(procedure.proacl,acldefault('f',procedure.proowner))) acl
          WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE')
        OR (procedure.oid <> ALL(ARRAY[COALESCE(to_regprocedure('public.rockingest_page_adjudications_complete(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_document_prerequisites(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_cycle_allowed(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_automation_allowed()')::oid,0),COALESCE(to_regprocedure('public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)')::oid,0),COALESCE(to_regprocedure('public.rockingest_register_due_web_work()')::oid,0),COALESCE(to_regprocedure('public.rockingest_workflow(text,jsonb)')::oid,0),COALESCE(to_regprocedure('public.rockingest_workflow_claim_live(uuid,timestamptz)')::oid,0),COALESCE(to_regprocedure('public.rockingest_workflow_replacements(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_record_capacity_waits(jsonb)')::oid,0),COALESCE(to_regprocedure('public.rockingest_review_input_sha256(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_page_review_complete(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_review_completion(uuid)')::oid,0),COALESCE(to_regprocedure('public.rockingest_review_recovery_candidates()')::oid,0),COALESCE(to_regprocedure('public.rockingest_review_recovery_burst_candidates()')::oid,0),COALESCE(to_regprocedure('public.rockingest_account_ready(agent_connections)')::oid,0),COALESCE(to_regprocedure('public.rockingest_task_accounts(text)')::oid,0),COALESCE(to_regprocedure('public.rockingest_task_readiness(text)')::oid,0)]) AND (
          has_function_privilege('climbing_runtime', procedure.oid, 'EXECUTE')
          OR has_function_privilege('climbing_api', procedure.oid, 'EXECUTE')))
      )
  ) THEN
    RAISE EXCEPTION 'restored application routines expose unreviewed execution privileges';
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_trigger trigger_record
    JOIN pg_proc procedure ON procedure.oid = trigger_record.tgfoid
    JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
    WHERE trigger_record.tgrelid = 'public.auto_patch_runs'::regclass
      AND trigger_record.tgname = 'auto_patch_runs_require_deployment_receipt'
      AND trigger_record.tgenabled = 'O'
      AND NOT trigger_record.tgisinternal
      AND procedure.proname = 'require_auto_patch_deployment_receipt'
      AND namespace.nspname = 'public'
      AND NOT procedure.prosecdef
      AND pg_get_functiondef(procedure.oid) LIKE
        '%NEW.commit_sha IS DISTINCT FROM receipt_source_commit%'
      AND pg_get_functiondef(procedure.oid) LIKE
        '%NEW.deployment_commit_sha IS DISTINCT FROM receipt_source_commit%'
      AND pg_get_functiondef(procedure.oid) LIKE
        '%Deployed parser patch receipt binding is immutable%'
  ) THEN
    RAISE EXCEPTION 'restored parser deployment receipt binding invariant is incomplete';
  END IF;

  IF immutability_applied THEN
    FOREACH relation_name IN ARRAY ARRAY[
      'source_documents_original_immutable',
      CASE WHEN source_queue_applied THEN 'source_pages_receipted_purge' ELSE 'source_pages_immutable' END,
      'source_assets_immutable',
      CASE WHEN source_queue_applied THEN 'extraction_artifacts_receipted_purge' ELSE 'extraction_artifacts_immutable' END,
      CASE WHEN source_queue_applied THEN 'rendered_page_tables_receipted_purge' ELSE 'rendered_page_tables_immutable' END,
      'web_snapshots_immutable',
      'web_snapshot_pages_immutable', 'web_page_versions_immutable',
      'web_sources_identity_immutable'
    ] LOOP
      IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = relation_name
          AND tgenabled = 'O'
          AND NOT tgisinternal
      ) THEN
        RAISE EXCEPTION 'restored immutable evidence trigger is missing: %', relation_name;
      END IF;
    END LOOP;
  END IF;
END;
$verification$;

SELECT count(*) >= 26
  AND count(*) <= 91
  AND count(*) IN (26,27,28,29,30,36,37,38,39,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,60,61,62,63,64,65,66,67,68,69,70,71,72,73,74,75,76,77,78,79,80,81,82,83,84,85,86,87,88,89,90,91)
  AND (count(*) < 30 OR bool_or(filename='030_local_parser_releases.sql'))
  AND (count(*) < 36 OR bool_or(filename='036_reconciliation_coordinator.sql'))
  AND (count(*) < 37 OR bool_or(filename='037_qr_capture_requests.sql'))
  AND (count(*) < 39 OR bool_or(filename='039_codex_account_login.sql'))
  AND (count(*) < 42 OR bool_or(filename='042_review_revision_fences.sql'))
  AND (count(*) < 43 OR bool_or(filename='043_required_document_review.sql'))
  AND (count(*) < 44 OR bool_or(filename='044_ocr_processing_generations.sql'))
  AND (count(*) < 45 OR bool_or(filename='045_source_queue_workflow.sql'))
  AND (count(*) < 47 OR bool_or(filename='047_source_record_exports.sql'))
  AND (count(*) < 48 OR bool_or(filename='048_topo_source_jobs.sql'))
  AND (count(*) < 52 OR bool_or(filename='052_partial_snapshot_maintenance.sql'))
  AND (count(*) < 53 OR bool_or(filename='053_ai_extraction_review_completion.sql'))
  AND (count(*) < 54 OR bool_or(filename='054_unattended_agents_and_fact_decisions.sql'))
  AND (count(*) < 55 OR bool_or(filename='055_provider_neutral_topo_model.sql'))
  AND (count(*) < 56 OR bool_or(filename='056_native_parser_release_receipts.sql'))
  AND (count(*) < 57 OR bool_or(filename='057_source_bound_unlinked_image_labels.sql'))
  AND (count(*) < 58 OR bool_or(filename='058_provider_neutral_review_recovery.sql'))
  AND (count(*) < 59 OR bool_or(filename='059_provider_accounts_and_optional_routing.sql'))
  AND (count(*) < 60 OR bool_or(filename='060_explicit_model_account_routing.sql'))
  AND (count(*) < 61 OR bool_or(filename='061_account_configuration_checks.sql'))
  AND (count(*) < 62 OR bool_or(filename='062_adaptive_task_routing.sql'))
  AND (count(*) < 63 OR bool_or(filename='063_native_task_configurations.sql'))
  AND (count(*) < 64 OR bool_or(filename='064_fact_feedback.sql'))
  AND (count(*) < 65 OR bool_or(filename='065_source_page_presentation.sql'))
  AND (count(*) < 66 OR bool_or(filename='066_agent_readiness.sql'))
  AND (count(*) < 67 OR bool_or(filename='067_parser_fixture_readiness.sql'))
  AND (count(*) < 68 OR bool_or(filename='068_legacy_check_readiness.sql'))
  AND (count(*) < 69 OR bool_or(filename='069_review_readiness_indexes.sql'))
  AND (count(*) < 70 OR bool_or(filename='070_bounded_review_readiness.sql'))
  AND (count(*) < 71 OR bool_or(filename='071_review_receipt_readiness_gate.sql'))
  AND (count(*) < 72 OR bool_or(filename='072_fair_stage_dispatch.sql'))
  AND (count(*) < 73 OR bool_or(filename='073_processing_stage_receipts.sql'))
  AND (count(*) < 74 OR bool_or(filename='074_runtime_review_units.sql'))
  AND (count(*) < 75 OR bool_or(filename='075_preparation_claim_ownership.sql'))
  AND (count(*) < 76 OR bool_or(filename='076_durable_workflows.sql'))
  AND (count(*) < 77 OR bool_or(filename='077_capture_workflows.sql'))
  AND (count(*) < 78 OR bool_or(filename='078_page_workflows.sql'))
  AND (count(*) < 79 OR bool_or(filename='079_web_workflows.sql'))
  AND (count(*) < 80 OR bool_or(filename='080_review_workflows.sql'))
  AND (count(*) < 81 OR bool_or(filename='081_evidence_workflows.sql'))
  AND (count(*) < 82 OR bool_or(filename='082_workflow_completion.sql'))
  AND (count(*) < 83 OR bool_or(filename='083_topo_workflows.sql'))
  AND (count(*) < 84 OR bool_or(filename='084_auxiliary_workflows.sql'))
  AND (count(*) < 85 OR bool_or(filename='085_workflow_registry.sql'))
  AND (count(*) < 86 OR bool_or(filename='086_workflow_dispatch.sql'))
  AND (count(*) < 87 OR bool_or(filename='087_workflow_stage_fairness.sql'))
  AND (count(*) < 88 OR bool_or(filename='088_workflow_empty_allocation_turns.sql'))
  AND (count(*) < 89 OR bool_or(filename='089_workflow_replacements.sql'))
  AND (count(*) < 90 OR bool_or(filename='090_native_job_registration.sql'))
  AND (count(*) < 91 OR bool_or(filename='091_workflow_runtime_accounting.sql'))
  AND count(sha256) = count(*) AS migration_ledger_supported
FROM schema_migrations \gset
\if :migration_ledger_supported
\else
  \quit 1
\endif
