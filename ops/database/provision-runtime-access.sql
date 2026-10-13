DO $$
DECLARE
  role_name text;
  attributes record;
BEGIN
  IF current_database() <> 'climbing_guide_ingest' THEN
    RAISE EXCEPTION 'runtime access must be reconciled only in climbing_guide_ingest';
  END IF;
  IF current_user <> 'climbing_migrator' THEN
    RAISE EXCEPTION 'runtime access must be reconciled by climbing_migrator';
  END IF;

  FOREACH role_name IN ARRAY ARRAY['climbing_runtime', 'climbing_backup', 'climbing_api']
  LOOP
    SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
      INTO attributes
      FROM pg_roles
     WHERE rolname = role_name;
    IF NOT FOUND
       OR NOT attributes.rolcanlogin
       OR attributes.rolsuper
       OR attributes.rolcreatedb
       OR attributes.rolcreaterole
       OR attributes.rolreplication
       OR attributes.rolbypassrls THEN
      RAISE EXCEPTION '% is absent or overprivileged', role_name;
    END IF;
    IF NOT has_database_privilege(role_name, current_database(), 'CONNECT')
       OR has_database_privilege(role_name, current_database(), 'CREATE')
       OR has_database_privilege(role_name, current_database(), 'TEMPORARY')
       OR NOT has_schema_privilege(role_name, 'public', 'USAGE')
       OR has_schema_privilege(role_name, 'public', 'CREATE') THEN
      RAISE EXCEPTION '% database or schema privileges have drifted', role_name;
    END IF;
  END LOOP;

  IF current_setting('rockingest.cutover_phase') IN ('api_control_retirement', 'local_parser_releases', 'evidence_review')
     AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy') THEN
    RAISE EXCEPTION 'retired climbing_model_proxy role still exists';
  END IF;

  IF EXISTS (
    SELECT 1
      FROM pg_database database_record
      CROSS JOIN LATERAL aclexplode(COALESCE(
        database_record.datacl,
        acldefault('d', database_record.datdba)
      )) acl
     WHERE database_record.datname = current_database()
       AND acl.grantee = 0
       AND acl.privilege_type IN ('CONNECT', 'CREATE', 'TEMPORARY')
  ) OR EXISTS (
    SELECT 1
      FROM pg_namespace namespace
      CROSS JOIN LATERAL aclexplode(COALESCE(
        namespace.nspacl,
        acldefault('n', namespace.nspowner)
      )) acl
     WHERE namespace.nspname = 'public'
       AND acl.grantee = 0
  ) THEN
    RAISE EXCEPTION 'PUBLIC database or public-schema privileges have drifted';
  END IF;

  IF EXISTS (
    SELECT 1
      FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
     WHERE namespace.nspname = 'public'
       AND relation.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
       AND relation.relowner <> (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
  ) THEN
    RAISE EXCEPTION 'public contains a non-extension application relation not owned by climbing_migrator';
  END IF;
END;
$$;

DO $$
DECLARE
  legacy_relation text;
BEGIN
  FOREACH legacy_relation IN ARRAY ARRAY[
    'areas', 'crags', 'sectors', 'walls', 'routes', 'pitches',
    'route_aliases', 'topo_images', 'route_topo_links', 'approaches',
    'parking_locations', 'access_notes', 'hazard_notes', 'source_citations'
  ]
  LOOP
    IF to_regclass(format('public.%I', legacy_relation)) IS NOT NULL THEN
      RAISE EXCEPTION 'Rockingest runtime refused legacy canonical relation public.%', legacy_relation;
    END IF;
  END LOOP;

  IF EXISTS (
    SELECT 1 FROM information_schema.columns
     WHERE table_schema = 'public'
       AND table_name = 'review_decisions'
       AND column_name IN ('canonical_table', 'canonical_id')
  ) THEN
    RAISE EXCEPTION 'Rockingest runtime refused legacy canonical review pointers';
  END IF;

  IF NOT EXISTS (
    SELECT 1
      FROM pg_extension extension_record
      JOIN pg_namespace namespace ON namespace.oid = extension_record.extnamespace
     WHERE extension_record.extname = 'postgis'
       AND pg_get_userbyid(extension_record.extowner) = 'climbing'
       AND namespace.nspname = 'public'
  ) THEN
    RAISE EXCEPTION 'Rockingest historical migration chain requires the bootstrap-owned public PostGIS extension';
  END IF;

  IF NOT EXISTS (
    SELECT 1
      FROM pg_trigger trigger_record
      JOIN pg_proc function_record ON function_record.oid = trigger_record.tgfoid
      JOIN pg_namespace namespace ON namespace.oid = function_record.pronamespace
      JOIN pg_language language ON language.oid = function_record.prolang
     WHERE trigger_record.tgrelid = 'public.catalog_proposal_snapshots'::regclass
       AND trigger_record.tgname = 'catalog_proposal_snapshots_require_final_reviewer_submitter'
       AND trigger_record.tgenabled = 'O'
       AND trigger_record.tgtype = 7
       AND NOT trigger_record.tgisinternal
       AND function_record.proname = 'require_final_reviewer_catalog_submitter'
       AND namespace.nspname = 'public'
       AND language.lanname = 'plpgsql'
       AND NOT function_record.prosecdef
  ) THEN
    RAISE EXCEPTION 'Catalog Final Stamp submitter trigger is missing or invalid';
  END IF;
END;
$$;

BEGIN;

DO $$
DECLARE
  application_object record;
  application_columns text;
BEGIN
  FOR application_object IN
    SELECT namespace.nspname AS schema_name, relation.relname AS object_name, relation.relkind
      FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
     WHERE namespace.nspname = 'public'
       AND relation.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND relation.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY relation.relkind, relation.relname
  LOOP
    IF application_object.relkind <> 'S' THEN
      SELECT string_agg(format('%I', attname), ', ' ORDER BY attnum) INTO application_columns
        FROM pg_attribute WHERE attrelid = format('%I.%I', application_object.schema_name, application_object.object_name)::regclass
          AND attnum > 0 AND NOT attisdropped;
      IF application_columns IS NOT NULL THEN
        EXECUTE format('REVOKE ALL (%s) ON TABLE %I.%I FROM PUBLIC, climbing_runtime, climbing_api, climbing_backup',
          application_columns, application_object.schema_name, application_object.object_name);
      END IF;
    END IF;
    IF application_object.relkind = 'S' THEN
      EXECUTE format('REVOKE ALL ON SEQUENCE %I.%I FROM PUBLIC, climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %I.%I TO climbing_runtime, climbing_api',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT ON SEQUENCE %I.%I TO climbing_backup',
        application_object.schema_name, application_object.object_name);
    ELSIF application_object.relkind IN ('v', 'm') THEN
      EXECUTE format('REVOKE ALL ON TABLE %I.%I FROM PUBLIC, climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT ON TABLE %I.%I TO climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
    ELSE
      EXECUTE format('REVOKE ALL ON TABLE %I.%I FROM PUBLIC, climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO climbing_runtime, climbing_api',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT ON TABLE %I.%I TO climbing_backup',
        application_object.schema_name, application_object.object_name);
    END IF;
  END LOOP;
END;
$$;

DO $$
DECLARE
  protected_relation text;
BEGIN
  FOREACH protected_relation IN ARRAY ARRAY[
    'public.schema_migrations',
    'public.schema_migration_adoptions'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_backup', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_backup', protected_relation);
    END IF;
  END LOOP;

  FOREACH protected_relation IN ARRAY ARRAY[
    'public.catalog_proposal_snapshots',
    'public.catalog_proposal_submission_receipts',
    'public.catalog_proposal_audit_events'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_runtime', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_api', protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.workspace_audit_events') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.workspace_audit_events FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.workspace_audit_events TO climbing_api;
  END IF;

  -- Human source assertions, stamps, identity lineage, and sealed publication
  -- receipts are append-only and can be written only through the browser API.
  FOREACH protected_relation IN ARRAY ARRAY[
    'public.source_works', 'public.evidence_citations', 'public.source_bibliography_observations',
    'public.source_edition_assertions', 'public.source_priority_policy_versions',
    'public.candidate_identity_contexts', 'public.review_subjects', 'public.review_subject_revisions',
    'public.review_subject_stamps', 'public.evidence_review_operations', 'public.reconciliation_clusters',
    'public.reconciliation_membership_events', 'public.reconciliation_field_observations',
    'public.reconciliation_match_decisions', 'public.reconciliation_lineage_events',
    'public.place_evidence_items', 'public.place_interpretation_revision_items',
    'public.source_asset_pixel_attestations', 'public.source_asset_crop_requests',
    'public.catalog_subject_publication_snapshots', 'public.catalog_subject_publication_receipts',
    'public.reconciliation_run_receipts', 'public.reconciliation_candidate_match_inputs',
    'public.source_page_decisions', 'public.source_batch_grouping_revisions',
    'public.source_batch_retry_requests', 'public.source_batch_abandonments',
    'public.source_group_batches', 'public.source_group_attempts', 'public.source_group_retry_requests',
    'public.source_group_abandonments',
    'public.source_copy_receipts',
    'public.source_purge_receipts', 'public.source_purge_intents',
    'public.source_retirements', 'public.source_capture_removal_intents',
    'public.source_capture_removal_receipts', 'public.source_monitor_events',
    'public.source_automation_events',
    'public.topo_record_revisions', 'public.topo_page_visual_checks',
    'public.topo_export_approvals', 'public.topo_source_checks',
    'public.topo_image_assessments', 'public.topo_record_corrections',
    'public.topo_image_corrections'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_runtime', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_api', protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.topo_model_passes') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.topo_model_passes FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.topo_model_passes TO climbing_runtime;
    GRANT SELECT ON TABLE public.topo_model_passes TO climbing_api;
  END IF;
  IF to_regclass('public.topo_record_jobs') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.topo_record_jobs FROM climbing_runtime, climbing_api;
    GRANT SELECT, UPDATE (state, attempt_count, completed_pages, lease_expires_at,
      next_retry_at, error_code, revision_id, updated_at) ON TABLE public.topo_record_jobs TO climbing_runtime;
    GRANT SELECT, INSERT, UPDATE (state, revision_id, lease_expires_at, error_code,
      discrepancy_retry_count, input_json, next_retry_at, updated_at)
      ON TABLE public.topo_record_jobs TO climbing_api;
  END IF;

  FOREACH protected_relation IN ARRAY ARRAY['public.source_cycle_events', 'public.source_refusal_diagnoses']
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_runtime, climbing_api', protected_relation);
    END IF;
  END LOOP;
  IF to_regclass('public.source_automation_controls') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.source_automation_controls FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.source_automation_controls TO climbing_runtime;
    GRANT SELECT, UPDATE ON TABLE public.source_automation_controls TO climbing_api;
  END IF;

  FOREACH protected_relation IN ARRAY ARRAY['public.source_assets', 'public.source_asset_evidence']
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_runtime, climbing_api', protected_relation);
    END IF;
  END LOOP;
  IF to_regclass('public.ocr_adjudications') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.ocr_adjudications FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.ocr_adjudications TO climbing_runtime;
    GRANT SELECT ON TABLE public.ocr_adjudications TO climbing_api;
  END IF;
  IF to_regclass('public.ocr_retry_jobs') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.ocr_retry_jobs FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.ocr_retry_jobs TO climbing_runtime;
    GRANT UPDATE (state, attempt_count, artifact_id, error_code, started_at, completed_at)
      ON TABLE public.ocr_retry_jobs TO climbing_runtime;
    GRANT SELECT ON TABLE public.ocr_retry_jobs TO climbing_api;
  END IF;
  IF to_regclass('public.evidence_computation_jobs') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.evidence_computation_jobs FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.evidence_computation_jobs TO climbing_api;
    GRANT SELECT ON TABLE public.evidence_computation_jobs TO climbing_runtime;
    GRANT UPDATE (state, error_code, artifact_id, attempt_count, started_at, completed_at)
      ON TABLE public.evidence_computation_jobs TO climbing_runtime;
  END IF;
  IF to_regclass('public.qr_capture_requests') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.qr_capture_requests FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.qr_capture_requests TO climbing_runtime;
    GRANT UPDATE (state, attempt_count, available_at, claim_token, lease_expires_at, result_artifact_id, error_code, updated_at)
      ON TABLE public.qr_capture_requests TO climbing_runtime;
    GRANT SELECT ON TABLE public.qr_capture_requests TO climbing_api;
  END IF;
  IF to_regclass('public.qr_capture_attempts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.qr_capture_attempts FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.qr_capture_attempts TO climbing_runtime;
    GRANT SELECT ON TABLE public.qr_capture_attempts TO climbing_api;
  END IF;
  IF to_regclass('public.source_upload_sessions') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.source_upload_sessions FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT, UPDATE ON TABLE public.source_upload_sessions TO climbing_api;
  END IF;
  FOREACH protected_relation IN ARRAY ARRAY['public.reconciliation_coordinator_state', 'public.reconciliation_source_index_state']
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_runtime', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT, UPDATE ON TABLE %s TO climbing_api', protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.current_reconciliation_source_inputs') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.current_reconciliation_source_inputs FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.current_reconciliation_source_inputs TO climbing_runtime, climbing_api;
  END IF;
  IF to_regclass('public.reconciliation_coordinator_state') IS NOT NULL THEN
    REVOKE INSERT ON TABLE public.reconciliation_coordinator_state FROM climbing_api;
  END IF;

  IF to_regclass('public.codex_runtime_events') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.codex_runtime_events FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.codex_runtime_events TO climbing_runtime;
    GRANT SELECT ON TABLE public.codex_runtime_events TO climbing_api;
  END IF;

  IF to_regclass('public.codex_jobs') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.codex_jobs FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT, UPDATE ON TABLE public.codex_jobs TO climbing_runtime;
    GRANT SELECT, INSERT ON TABLE public.codex_jobs TO climbing_api;
  END IF;
  IF to_regclass('public.codex_auth_sessions') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.codex_auth_sessions FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT, UPDATE ON TABLE public.codex_auth_sessions TO climbing_runtime, climbing_api;
  END IF;

  -- During the additive subscription phase these relations remain only so the
  -- preceding release can still be restored. Current runtime/API identities
  -- must not regain provider-control or metering authority from the generic
  -- table grants above; backup retains read access until migration 028 drops
  -- the relations.
  FOREACH protected_relation IN ARRAY ARRAY[
    'public.model_provider_state',
    'public.model_credential_versions',
    'public.model_credential_audit_events',
    'public.model_workload_assignments',
    'public.model_budget_ledgers',
    'public.model_usage_reservations',
    'public.codex_usage_cross_checks',
    'public.llm_usage_events'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api',
        protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.parser_release_rollbacks') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.parser_release_rollbacks FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.parser_release_rollbacks TO climbing_runtime, climbing_api;
    GRANT INSERT (patch_run_id) ON TABLE public.parser_release_rollbacks TO climbing_api;
  END IF;

  IF to_regclass('public.deployment_receipts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.deployment_receipts FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.deployment_receipts TO climbing_runtime, climbing_api;
  END IF;

  IF to_regclass('public.restore_rehearsal_receipts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.restore_rehearsal_receipts FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.restore_rehearsal_receipts TO climbing_runtime, climbing_api;
    GRANT INSERT ON TABLE public.restore_rehearsal_receipts TO climbing_backup;
  END IF;

  IF to_regclass('public.heavy_job_attempts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.heavy_job_attempts FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.heavy_job_attempts TO climbing_runtime;
    GRANT SELECT ON TABLE public.heavy_job_attempts TO climbing_api;
    GRANT INSERT ON TABLE public.heavy_job_attempts TO climbing_backup;
  END IF;

  IF to_regclass('public.backup_recovery_sets') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.backup_recovery_sets FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.backup_recovery_sets TO climbing_runtime, climbing_api;
    GRANT INSERT, UPDATE ON TABLE public.backup_recovery_sets TO climbing_backup;
  END IF;

  FOREACH protected_relation IN ARRAY ARRAY[
    'public.source_documents',
    'public.source_pages',
    'public.source_images',
    'public.extraction_artifacts',
    'public.web_snapshots',
    'public.web_snapshot_pages',
    'public.web_snapshot_assets'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE DELETE, TRUNCATE ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
    END IF;
  END LOOP;
END;
$$;

DO $$
DECLARE
  application_routine record;
BEGIN
  FOR application_routine IN
    SELECT namespace.nspname AS schema_name,
           procedure.proname AS routine_name,
           procedure.prokind,
           pg_get_function_identity_arguments(procedure.oid) AS identity_arguments
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND procedure.prokind IN ('f', 'p')
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY procedure.proname, procedure.oid
  LOOP
    EXECUTE format(
      'REVOKE ALL PRIVILEGES ON %s %I.%I(%s) FROM PUBLIC, climbing_runtime, climbing_backup, climbing_api',
      CASE application_routine.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END,
      application_routine.schema_name,
      application_routine.routine_name,
      application_routine.identity_arguments
    );
  END LOOP;
END;
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM PUBLIC, climbing_runtime, climbing_backup, climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM PUBLIC, climbing_runtime, climbing_backup, climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_runtime, climbing_backup, climbing_api;

DO $$ BEGIN
  IF to_regclass('public.processing_settings') IS NOT NULL THEN
    -- Replace the generic legacy worker grants. Processing cannot manufacture
    -- a human decision, alter an assignment, or rewrite a sealed delivery.
    REVOKE ALL ON agent_connections,processing_settings,agent_calls,agent_connection_tests,
      source_pipeline_progress,agent_attempt_receipts,fact_decisions,fact_correction_verifications,
      fact_correction_jobs,web_capture_checkpoints,source_labels,approved_delivery_outbox
      FROM climbing_api,climbing_runtime;
    GRANT SELECT,INSERT,UPDATE ON agent_connections TO climbing_api;
    GRANT SELECT ON agent_connections TO climbing_runtime;
    GRANT UPDATE(credential_file,health,capabilities,last_error_code,last_checked_at,updated_at) ON agent_connections TO climbing_runtime;
    IF EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
        AND table_name='agent_connections' AND column_name='cooldown_until') THEN
      GRANT UPDATE(cooldown_until) ON agent_connections TO climbing_runtime;
    END IF;
    IF EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
        AND table_name='agent_connections' AND column_name='failure_streak') THEN
      GRANT UPDATE(auth_state,auth_last_error_code,auth_blocked_revision,failure_streak,configuration_revision,authenticated_at) ON agent_connections TO climbing_runtime;
      GRANT EXECUTE ON FUNCTION rockingest_account_ready(agent_connections),rockingest_task_accounts(text),
        rockingest_task_readiness(text) TO climbing_runtime,climbing_api;
    END IF;
    GRANT SELECT,UPDATE ON processing_settings TO climbing_api;
    GRANT SELECT,UPDATE(singleton) ON processing_settings TO climbing_runtime;
    GRANT SELECT,INSERT,UPDATE ON agent_calls TO climbing_runtime;
    GRANT SELECT ON agent_calls TO climbing_api;
    GRANT SELECT,INSERT,UPDATE ON agent_connection_tests TO climbing_runtime;
    GRANT SELECT ON agent_connection_tests TO climbing_api;
    IF to_regclass('public.agent_task_assessments') IS NOT NULL THEN
      REVOKE ALL ON agent_task_assessments FROM climbing_api,climbing_runtime;
      GRANT SELECT,INSERT ON agent_task_assessments TO climbing_api;
      GRANT SELECT,INSERT ON agent_task_assessments TO climbing_runtime;
    END IF;
    GRANT SELECT,INSERT,UPDATE ON source_pipeline_progress TO climbing_api;
    GRANT SELECT ON source_pipeline_progress TO climbing_runtime;
    GRANT SELECT,INSERT ON agent_attempt_receipts TO climbing_runtime;
    GRANT SELECT ON agent_attempt_receipts TO climbing_api;
    GRANT SELECT,INSERT ON fact_decisions TO climbing_api;
    GRANT SELECT ON fact_decisions TO climbing_runtime;
    GRANT SELECT,INSERT ON fact_correction_verifications TO climbing_runtime;
    GRANT SELECT,INSERT ON fact_correction_jobs TO climbing_api;
    GRANT SELECT,UPDATE ON fact_correction_jobs TO climbing_runtime;
    GRANT SELECT,INSERT,UPDATE ON web_capture_checkpoints TO climbing_runtime;
    GRANT SELECT ON web_capture_checkpoints TO climbing_api;
    GRANT SELECT ON fact_correction_verifications TO climbing_api;
    GRANT SELECT,INSERT,UPDATE ON source_labels TO climbing_api;
    GRANT SELECT ON source_labels TO climbing_runtime;
    GRANT SELECT,INSERT,UPDATE ON approved_delivery_outbox TO climbing_api;
    GRANT SELECT ON approved_delivery_outbox TO climbing_runtime;
  END IF;
  IF to_regclass('public.runtime_review_completion_receipts') IS NOT NULL THEN
    REVOKE ALL ON public.runtime_review_completion_receipts FROM climbing_runtime,climbing_api;
    GRANT SELECT,INSERT ON public.runtime_review_completion_receipts TO climbing_runtime;
    GRANT SELECT ON public.runtime_review_completion_receipts TO climbing_api;
    GRANT EXECUTE ON FUNCTION rockingest_review_input_sha256(uuid),rockingest_page_review_complete(uuid),
      rockingest_review_completion(uuid),rockingest_review_recovery_candidates() TO climbing_runtime,climbing_api;
    IF to_regprocedure('public.rockingest_review_recovery_burst_candidates()') IS NOT NULL THEN
      GRANT EXECUTE ON FUNCTION rockingest_review_recovery_burst_candidates() TO climbing_runtime,climbing_api;
    END IF;
  END IF;
  IF to_regclass('public.runtime_review_unit_receipts') IS NOT NULL THEN
    REVOKE ALL ON public.runtime_review_unit_receipts FROM climbing_runtime,climbing_api;
    GRANT SELECT,INSERT ON public.runtime_review_unit_receipts TO climbing_runtime;
    GRANT SELECT ON public.runtime_review_unit_receipts TO climbing_api;
  END IF;
END $$;

-- This read-only predicate is shared by every page review/candidate claimer.
DO $$ BEGIN
  IF to_regprocedure('public.rockingest_page_adjudications_complete(uuid)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.rockingest_page_adjudications_complete(uuid) TO climbing_runtime, climbing_api;
  END IF;
  IF to_regprocedure('public.rockingest_document_prerequisites(uuid)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.rockingest_document_prerequisites(uuid) TO climbing_runtime, climbing_api;
  END IF;
  IF to_regprocedure('public.rockingest_cycle_allowed(uuid)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.rockingest_cycle_allowed(uuid) TO climbing_runtime, climbing_api;
  END IF;
  IF to_regprocedure('public.rockingest_automation_allowed()') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.rockingest_automation_allowed() TO climbing_runtime, climbing_api;
  END IF;
  IF to_regprocedure('public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz) TO climbing_runtime, climbing_api;
  END IF;
  IF to_regprocedure('public.rockingest_register_due_web_work()') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION rockingest_register_due_web_work() TO climbing_api,climbing_runtime;
  END IF;
  IF to_regprocedure('public.rockingest_workflow(text,jsonb)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.rockingest_workflow(text,jsonb),
      public.rockingest_workflow_claim_live(uuid,timestamptz) TO climbing_runtime, climbing_api;
    IF to_regprocedure('public.rockingest_workflow_replacements(uuid)') IS NOT NULL THEN
      GRANT EXECUTE ON FUNCTION public.rockingest_workflow_replacements(uuid) TO climbing_runtime,climbing_api;
    END IF;
    REVOKE UPDATE,DELETE ON workflow_attempts,workflow_results,workflow_events,
      workflow_dependencies,workflow_children FROM climbing_runtime, climbing_api;
    REVOKE DELETE ON workflow_runs,workflow_tasks FROM climbing_runtime, climbing_api;
    IF to_regclass('public.workflow_task_types') IS NOT NULL THEN
      REVOKE INSERT,UPDATE,DELETE ON workflow_task_types FROM climbing_runtime,climbing_api;
    END IF;
    IF to_regclass('public.topo_workflow_phases') IS NOT NULL THEN
      REVOKE UPDATE,DELETE ON topo_workflow_phases FROM climbing_runtime,climbing_api;
      -- Admitted native finalization writes machine evidence only. Human
      -- corrections, visual approvals and export approvals stay API-only.
      GRANT INSERT,UPDATE(discrepancy_retry_count,input_json) ON topo_record_jobs TO climbing_runtime;
      GRANT INSERT ON topo_record_revisions,topo_source_checks,topo_image_assessments TO climbing_runtime;
    END IF;
  END IF;
  IF to_regclass('public.workflow_capacity_accounting') IS NOT NULL THEN
    REVOKE INSERT,UPDATE,DELETE ON workflow_capacity_accounting FROM climbing_runtime,climbing_api;
    GRANT EXECUTE ON FUNCTION rockingest_record_capacity_waits(jsonb) TO climbing_api;
  END IF;
END; $$;

COMMIT;

DO $$
DECLARE
  role_name text;
  retired_control_relation text;
  evidence_relation text;
BEGIN
  IF to_regclass('public.agent_task_assessments') IS NOT NULL THEN
    IF has_table_privilege('climbing_runtime','public.agent_task_assessments','UPDATE,DELETE,TRUNCATE')
       OR has_table_privilege('climbing_api','public.agent_task_assessments','UPDATE,DELETE,TRUNCATE')
       OR NOT has_table_privilege('climbing_backup','public.agent_task_assessments','SELECT')
       OR has_column_privilege('climbing_runtime','public.processing_settings','routing','UPDATE') THEN
      RAISE EXCEPTION 'Adaptive routing assessment or assignment authority has drifted';
    END IF;
  END IF;
  IF to_regclass('public.fact_decisions') IS NOT NULL THEN
    IF has_any_column_privilege('climbing_runtime','public.fact_decisions','INSERT')
       OR has_any_column_privilege('climbing_runtime','public.fact_decisions','UPDATE')
       OR has_table_privilege('climbing_runtime','public.fact_decisions','DELETE')
       OR NOT has_table_privilege('climbing_api','public.fact_decisions','INSERT')
       OR has_any_column_privilege('climbing_api','public.fact_decisions','UPDATE')
       OR has_table_privilege('climbing_api','public.fact_decisions','DELETE')
       OR has_any_column_privilege('climbing_runtime','public.approved_delivery_outbox','INSERT')
       OR has_any_column_privilege('climbing_runtime','public.approved_delivery_outbox','UPDATE')
       OR has_table_privilege('climbing_runtime','public.approved_delivery_outbox','DELETE')
       OR has_any_column_privilege('climbing_api','public.agent_attempt_receipts','INSERT')
       OR NOT has_column_privilege('climbing_runtime','public.processing_settings','singleton','UPDATE')
       OR has_column_privilege('climbing_runtime','public.processing_settings','assignments','UPDATE')
       OR has_column_privilege('climbing_runtime','public.processing_settings','fallbacks','UPDATE')
       OR has_column_privilege('climbing_runtime','public.processing_settings','monthly_api_budget_usd','UPDATE') THEN
      RAISE EXCEPTION 'Unattended processing retained human approval or assignment authority';
    END IF;
  END IF;
  FOREACH role_name IN ARRAY ARRAY['climbing_runtime', 'climbing_backup', 'climbing_api']
  LOOP
    IF has_database_privilege(role_name, current_database(), 'CREATE')
       OR has_database_privilege(role_name, current_database(), 'TEMPORARY')
       OR has_schema_privilege(role_name, 'public', 'CREATE')
       OR NOT has_database_privilege(role_name, current_database(), 'CONNECT')
       OR NOT has_schema_privilege(role_name, 'public', 'USAGE') THEN
      RAISE EXCEPTION '% retained invalid database or schema authority', role_name;
    END IF;
  END LOOP;

  IF has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'SELECT')
     OR NOT has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT') THEN
    RAISE EXCEPTION 'migration-ledger privileges are invalid';
  END IF;

  FOREACH evidence_relation IN ARRAY ARRAY[
    'public.source_works', 'public.evidence_citations', 'public.source_bibliography_observations',
    'public.source_edition_assertions', 'public.source_priority_policy_versions', 'public.candidate_identity_contexts',
    'public.review_subjects', 'public.review_subject_revisions', 'public.review_subject_stamps',
    'public.evidence_review_operations', 'public.reconciliation_clusters', 'public.reconciliation_membership_events',
    'public.reconciliation_field_observations', 'public.reconciliation_match_decisions', 'public.reconciliation_lineage_events',
    'public.place_evidence_items', 'public.place_interpretation_revision_items', 'public.source_asset_pixel_attestations',
    'public.source_asset_crop_requests', 'public.catalog_subject_publication_snapshots', 'public.catalog_subject_publication_receipts',
    'public.reconciliation_run_receipts', 'public.reconciliation_candidate_match_inputs'
  ] LOOP
    IF to_regclass(evidence_relation) IS NOT NULL AND (
      NOT has_table_privilege('climbing_api', evidence_relation, 'SELECT')
      OR NOT has_table_privilege('climbing_api', evidence_relation, 'INSERT')
      OR has_any_column_privilege('climbing_api', evidence_relation, 'UPDATE')
      OR has_table_privilege('climbing_api', evidence_relation, 'DELETE')
      OR has_table_privilege('climbing_api', evidence_relation, 'TRUNCATE')
      OR has_any_column_privilege('climbing_runtime', evidence_relation, 'INSERT')
      OR has_any_column_privilege('climbing_runtime', evidence_relation, 'UPDATE')
      OR has_table_privilege('climbing_runtime', evidence_relation, 'DELETE')
      OR has_table_privilege('climbing_runtime', evidence_relation, 'TRUNCATE')
    ) THEN RAISE EXCEPTION 'Evidence authority is invalid for %', evidence_relation; END IF;
  END LOOP;
  FOREACH evidence_relation IN ARRAY ARRAY['public.qr_capture_requests', 'public.qr_capture_attempts'] LOOP
    IF to_regclass(evidence_relation) IS NOT NULL AND (
      NOT has_table_privilege('climbing_runtime', evidence_relation, 'SELECT')
      OR NOT has_table_privilege('climbing_runtime', evidence_relation, 'INSERT')
      OR has_table_privilege('climbing_runtime', evidence_relation, 'DELETE')
      OR has_table_privilege('climbing_runtime', evidence_relation, 'TRUNCATE')
      OR NOT has_table_privilege('climbing_api', evidence_relation, 'SELECT')
      OR has_any_column_privilege('climbing_api', evidence_relation, 'INSERT')
      OR has_any_column_privilege('climbing_api', evidence_relation, 'UPDATE')
      OR has_table_privilege('climbing_api', evidence_relation, 'DELETE')
      OR has_table_privilege('climbing_api', evidence_relation, 'TRUNCATE')
      OR EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid=to_regclass(evidence_relation) AND a.attnum>0 AND NOT a.attisdropped
        AND has_column_privilege('climbing_runtime', evidence_relation, a.attname, 'UPDATE') IS DISTINCT FROM
          (evidence_relation='public.qr_capture_requests' AND a.attname=ANY(ARRAY['state','attempt_count','available_at','claim_token','lease_expires_at','result_artifact_id','error_code','updated_at'])))
    ) THEN RAISE EXCEPTION 'QR capture authority is invalid for %', evidence_relation; END IF;
  END LOOP;
  IF to_regprocedure('public.rockingest_page_adjudications_complete(uuid)') IS NOT NULL AND (
    NOT has_function_privilege('climbing_runtime', 'public.rockingest_page_adjudications_complete(uuid)', 'EXECUTE')
    OR NOT has_function_privilege('climbing_api', 'public.rockingest_page_adjudications_complete(uuid)', 'EXECUTE')
    OR has_function_privilege('climbing_backup', 'public.rockingest_page_adjudications_complete(uuid)', 'EXECUTE')
    OR EXISTS (SELECT 1 FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) acl
      WHERE p.oid=to_regprocedure('public.rockingest_page_adjudications_complete(uuid)') AND acl.grantee=0 AND acl.privilege_type='EXECUTE')
  ) THEN RAISE EXCEPTION 'Shared OCR readiness predicate privileges are invalid'; END IF;
  IF to_regprocedure('public.rockingest_document_prerequisites(uuid)') IS NOT NULL AND (
    NOT has_function_privilege('climbing_runtime', 'public.rockingest_document_prerequisites(uuid)', 'EXECUTE')
    OR NOT has_function_privilege('climbing_api', 'public.rockingest_document_prerequisites(uuid)', 'EXECUTE')
    OR has_function_privilege('climbing_backup', 'public.rockingest_document_prerequisites(uuid)', 'EXECUTE')
    OR EXISTS (SELECT 1 FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) acl
      WHERE p.oid=to_regprocedure('public.rockingest_document_prerequisites(uuid)') AND acl.grantee=0 AND acl.privilege_type='EXECUTE')
  ) THEN RAISE EXCEPTION 'Document prerequisite predicate privileges are invalid'; END IF;
  IF to_regprocedure('public.rockingest_cycle_allowed(uuid)') IS NOT NULL AND (
    NOT has_function_privilege('climbing_runtime', 'public.rockingest_cycle_allowed(uuid)', 'EXECUTE')
    OR NOT has_function_privilege('climbing_api', 'public.rockingest_cycle_allowed(uuid)', 'EXECUTE')
    OR has_function_privilege('climbing_backup', 'public.rockingest_cycle_allowed(uuid)', 'EXECUTE')
    OR EXISTS (SELECT 1 FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) acl
      WHERE p.oid=to_regprocedure('public.rockingest_cycle_allowed(uuid)') AND acl.grantee=0 AND acl.privilege_type='EXECUTE')
  ) THEN RAISE EXCEPTION 'Cycle control predicate privileges are invalid'; END IF;
  IF to_regprocedure('public.rockingest_automation_allowed()') IS NOT NULL AND (
    NOT has_function_privilege('climbing_runtime', 'public.rockingest_automation_allowed()', 'EXECUTE')
    OR NOT has_function_privilege('climbing_api', 'public.rockingest_automation_allowed()', 'EXECUTE')
    OR has_function_privilege('climbing_backup', 'public.rockingest_automation_allowed()', 'EXECUTE')
    OR EXISTS (SELECT 1 FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) acl
      WHERE p.oid=to_regprocedure('public.rockingest_automation_allowed()') AND acl.grantee=0 AND acl.privilege_type='EXECUTE')
  ) THEN RAISE EXCEPTION 'Automation control predicate privileges are invalid'; END IF;
  IF to_regprocedure('public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)') IS NOT NULL AND (
    NOT has_function_privilege('climbing_runtime', 'public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)', 'EXECUTE')
    OR NOT has_function_privilege('climbing_api', 'public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)', 'EXECUTE')
    OR has_function_privilege('climbing_backup', 'public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)', 'EXECUTE')
    OR EXISTS (SELECT 1 FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) acl
      WHERE p.oid=to_regprocedure('public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)') AND acl.grantee=0 AND acl.privilege_type='EXECUTE')
  ) THEN RAISE EXCEPTION 'Preparation ownership predicate privileges are invalid'; END IF;

  IF to_regclass('public.workspace_audit_events') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_api', 'public.workspace_audit_events', 'SELECT')
       OR NOT has_table_privilege('climbing_api', 'public.workspace_audit_events', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.workspace_audit_events', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.workspace_audit_events', 'DELETE')
     ) THEN
    RAISE EXCEPTION 'workspace audit privileges are invalid';
  END IF;

  IF to_regclass('public.codex_runtime_events') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.codex_runtime_events', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.codex_runtime_events', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.codex_runtime_events', 'DELETE')
       OR NOT has_table_privilege('climbing_api', 'public.codex_runtime_events', 'SELECT')
       OR has_table_privilege('climbing_api', 'public.codex_runtime_events', 'INSERT')
     ) THEN
    RAISE EXCEPTION 'Codex runtime-event privileges are invalid';
  END IF;

  IF to_regclass('public.codex_jobs') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'SELECT')
       OR NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'INSERT')
       OR NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.codex_jobs', 'DELETE')
       OR NOT has_table_privilege('climbing_api', 'public.codex_jobs', 'SELECT')
       OR NOT has_table_privilege('climbing_api', 'public.codex_jobs', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.codex_jobs', 'UPDATE')
     ) THEN
    RAISE EXCEPTION 'Codex job privileges are invalid';
  END IF;

  FOREACH retired_control_relation IN ARRAY ARRAY[
    'public.model_provider_state',
    'public.model_credential_versions',
    'public.model_credential_audit_events',
    'public.model_workload_assignments',
    'public.model_budget_ledgers',
    'public.model_usage_reservations',
    'public.codex_usage_cross_checks',
    'public.llm_usage_events'
  ]
  LOOP
    IF to_regclass(retired_control_relation) IS NOT NULL
       AND (
         has_table_privilege('climbing_runtime', retired_control_relation, 'SELECT')
         OR has_table_privilege('climbing_api', retired_control_relation, 'SELECT')
       ) THEN
      RAISE EXCEPTION 'current runtime identities retain retired API-control access to %',
        retired_control_relation;
    END IF;
  END LOOP;

  IF EXISTS (
    SELECT 1
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND procedure.prokind IN ('f', 'p')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_page_adjudications_complete(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_document_prerequisites(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_review_input_sha256(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_page_review_complete(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_review_completion(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_review_recovery_candidates()')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_review_recovery_burst_candidates()')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_cycle_allowed(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_automation_allowed()')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_preparation_claim_live(uuid,jsonb,timestamptz)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_register_due_web_work()')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_workflow(text,jsonb)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_workflow_claim_live(uuid,timestamptz)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_workflow_replacements(uuid)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_record_capacity_waits(jsonb)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_account_ready(agent_connections)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_task_accounts(text)')
       AND procedure.oid IS DISTINCT FROM to_regprocedure('public.rockingest_task_readiness(text)')
       AND (
         has_function_privilege('climbing_runtime', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_backup', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_api', procedure.oid, 'EXECUTE')
       )
  ) THEN
    RAISE EXCEPTION 'Application routines retain unreviewed execution privileges';
  END IF;
END;
$$;

DO $$ BEGIN
  IF to_regclass('public.source_captures') IS NOT NULL THEN
    REVOKE ALL ON ingest_batches,source_captures,capture_preparation_jobs,workspace_documents,
      source_cleanup_receipts,source_versions,archive_entries,processing_checkpoints FROM climbing_api,climbing_runtime;
    GRANT SELECT,INSERT ON ingest_batches TO climbing_api;
    GRANT SELECT ON ingest_batches TO climbing_runtime;
    GRANT SELECT,INSERT,UPDATE ON source_captures,capture_preparation_jobs TO climbing_api,climbing_runtime;
    GRANT SELECT,INSERT ON workspace_documents TO climbing_api,climbing_runtime;
    GRANT UPDATE(id) ON workspace_documents TO climbing_api,climbing_runtime;
    GRANT SELECT,INSERT ON source_cleanup_receipts,source_versions,archive_entries,processing_checkpoints TO climbing_runtime;
    GRANT SELECT ON source_cleanup_receipts,source_versions,archive_entries,processing_checkpoints TO climbing_api;
    GRANT INSERT ON source_versions TO climbing_api;
  END IF;
END $$;

DO $$ BEGIN
  IF to_regclass('public.document_final_stamps') IS NOT NULL THEN
    REVOKE ALL ON document_issue_resolutions,document_mapping_revisions,document_final_stamps,
      document_final_stamp_members,parser_feedback_links,submission_batches,submission_batch_attempts FROM climbing_api,climbing_runtime;
    GRANT SELECT,INSERT ON document_issue_resolutions,document_mapping_revisions,document_final_stamps,
      document_final_stamp_members,parser_feedback_links,submission_batches,submission_batch_attempts TO climbing_api;
    GRANT SELECT ON document_issue_resolutions,document_mapping_revisions,document_final_stamps,
      document_final_stamp_members,parser_feedback_links,submission_batches,submission_batch_attempts TO climbing_runtime;
  END IF;
END $$;

DO $$ BEGIN
  IF to_regclass('public.processing_generations') IS NOT NULL THEN
    REVOKE ALL ON ocr_stack_manifests,processing_generations,processing_generation_revisions,
      verified_extraction_expectations,quality_attempts,ocr_improvement_receipts,source_finalization_checkpoints
      FROM climbing_api,climbing_runtime;
    GRANT SELECT ON ocr_stack_manifests,processing_generations,processing_generation_revisions,
      verified_extraction_expectations,quality_attempts,ocr_improvement_receipts,source_finalization_checkpoints
      TO climbing_api,climbing_runtime;
    GRANT INSERT ON processing_generations,verified_extraction_expectations TO climbing_api;
    GRANT UPDATE(state,blockers) ON processing_generations TO climbing_api;
    GRANT INSERT ON ocr_stack_manifests,processing_generations,processing_generation_revisions,
      verified_extraction_expectations,quality_attempts,ocr_improvement_receipts,source_finalization_checkpoints
      TO climbing_runtime;
    GRANT UPDATE(state,final_source_document_id,ocr_stack_sha256,blockers,finalized_at) ON processing_generations TO climbing_runtime;
    GRANT UPDATE(state,completed_at) ON quality_attempts TO climbing_runtime;
  END IF;
END $$;

-- Maintenance authorization records are created only by root database
-- maintenance, never by a browser request or an application identity.
DO $$ BEGIN
  IF to_regclass('public.source_snapshot_maintenance_discards') IS NOT NULL THEN
    REVOKE ALL ON source_snapshot_maintenance_discards FROM climbing_api,climbing_runtime;
    GRANT SELECT ON source_snapshot_maintenance_discards TO climbing_api,climbing_runtime,climbing_backup;
  END IF;
END $$;

DO $$ BEGIN
  IF to_regclass('public.document_review_epochs') IS NOT NULL THEN
    REVOKE ALL ON document_review_epochs,submission_batch_seals FROM climbing_api,climbing_runtime;
    GRANT SELECT,INSERT,UPDATE ON document_review_epochs TO climbing_api,climbing_runtime;
    GRANT SELECT,INSERT ON submission_batch_seals TO climbing_api;
  END IF;
END $$;

DO $$ BEGIN
 IF to_regclass('public.fact_feedback_batches') IS NOT NULL THEN
  REVOKE ALL ON fact_feedback_batches,fact_repair_revisions,fact_feedback_patches FROM climbing_api,climbing_runtime;
  GRANT SELECT,INSERT ON fact_feedback_batches TO climbing_api;
  GRANT SELECT ON fact_feedback_batches TO climbing_runtime;
  GRANT SELECT ON fact_repair_revisions,fact_feedback_patches TO climbing_api;
  GRANT SELECT,INSERT ON fact_repair_revisions,fact_feedback_patches TO climbing_runtime;
 END IF;
END $$;

DO $$ BEGIN
 IF to_regclass('public.source_page_presentation_jobs') IS NOT NULL THEN
  REVOKE ALL ON source_page_presentation_jobs FROM climbing_api,climbing_runtime;
  GRANT SELECT ON source_page_presentation_jobs TO climbing_api;
  GRANT SELECT,INSERT ON source_page_presentation_jobs TO climbing_runtime;
  GRANT UPDATE(state,attempt_count,available_at,lease_expires_at,artifact_id,error_code,completed_at) ON source_page_presentation_jobs TO climbing_runtime;
 END IF;
END $$;
