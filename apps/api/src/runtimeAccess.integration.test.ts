import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { readFile, readdir, writeFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import pg from "pg";
import { runMigrationLedger } from "./migrationLedger.js";
import { ReviewSubjectService } from "./reviewSubjectService.js";
import { sourceReviewReadiness } from "./reconciliationCoordinator.js";

const bootstrapUrl = process.env.ROCKINGEST_ROLE_TEST_BOOTSTRAP_URL;
const roleTest = bootstrapUrl ? test : test.skip;
const humanTables = ["source_works", "evidence_citations", "source_bibliography_observations", "source_edition_assertions", "source_priority_policy_versions",
  "candidate_identity_contexts", "review_subjects", "review_subject_revisions", "review_subject_stamps", "evidence_review_operations", "reconciliation_clusters",
  "reconciliation_membership_events", "reconciliation_field_observations", "reconciliation_match_decisions", "reconciliation_lineage_events", "place_evidence_items",
  "place_interpretation_revision_items", "source_asset_pixel_attestations", "catalog_subject_publication_snapshots", "catalog_subject_publication_receipts",
  "reconciliation_run_receipts", "reconciliation_candidate_match_inputs"];
const denied = async (client: pg.Client | pg.Pool, sql: string, values: unknown[] = []) => {
  await assert.rejects(client.query(sql, values), (error: unknown) => (error as { code?: string }).code === "42501", `Expected permission denied: ${sql}`);
};

roleTest("isolated PostgreSQL role policy survives staged migrations, column drift and real human/worker writes", { timeout: 180_000 }, async (t) => {
  const url = new URL(bootstrapUrl!);
  assert.ok(["rockingest-74h-postgres", "localhost", "127.0.0.1", "[::1]"].includes(url.hostname), "Role qualification is restricted to an explicitly isolated database host");
  assert.equal(url.pathname, "/climbing_guide_ingest"); assert.equal(url.username, "climbing");
  const sqlPath = process.env.ROCKINGEST_ROLE_TEST_SQL ?? path.resolve("ops/database/provision-runtime-access.sql");
  const migrationDirectory = process.env.ROCKINGEST_ROLE_TEST_MIGRATIONS ?? path.resolve("db/migrations");
  const policy = await readFile(sqlPath, "utf8");
  const files = (await readdir(migrationDirectory)).filter((filename) => /^\d{3}_.*\.sql$/.test(filename)).sort();
  const clients: pg.Client[] = []; const pools: pg.Pool[] = [];
  const connect = async (role: string) => { const roleUrl = new URL(url); roleUrl.username = role; const client = new pg.Client({ connectionString: roleUrl.toString() }); await client.connect(); clients.push(client); return client; };
  const report: Record<string, unknown> = { schemaVersion: "rockingest-isolated-role-qualification.v1", policySha256: createHash("sha256").update(policy).digest("hex"), phases: [], status: "running" };
  let checkFailed = false;
  const check = async (name: string, action: () => Promise<void>) => t.test(name, async () => {
    try { await action(); } catch (error) { checkFailed = true; throw error; }
  });
  try {
    const admin = await connect("climbing");
    const count = (await admin.query(`SELECT count(*)::int AS count FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'
      AND c.relkind IN ('r','p','v','m','S','f') AND NOT EXISTS(SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e')`)).rows[0].count;
    if (count) {
      const marker = (await admin.query("SELECT to_regclass('role_qualification.marker') AS relation")).rows[0].relation;
      assert.equal(process.env.ROCKINGEST_ROLE_TEST_RESET, "reset_isolated_fixtures", "Refusing to reset a nonempty database without the explicit isolated-fixture reset flag");
      assert.ok(marker, "Refusing to reset a database without this qualification's private marker");
      assert.equal((await admin.query("SELECT purpose FROM role_qualification.marker")).rows[0]?.purpose, "disposable-runtime-role-qualification");
      await admin.query("DROP SCHEMA public CASCADE; CREATE SCHEMA public AUTHORIZATION climbing");
    }
    await admin.query("CREATE SCHEMA IF NOT EXISTS role_qualification AUTHORIZATION climbing; CREATE TABLE IF NOT EXISTS role_qualification.marker(purpose text PRIMARY KEY)");
    await admin.query("INSERT INTO role_qualification.marker VALUES('disposable-runtime-role-qualification') ON CONFLICT DO NOTHING");
    await admin.query('CREATE EXTENSION IF NOT EXISTS postgis; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS "uuid-ossp"; CREATE EXTENSION IF NOT EXISTS pgcrypto');
    for (const role of ["climbing_migrator", "climbing_runtime", "climbing_backup", "climbing_api"]) {
      if (!(await admin.query("SELECT 1 FROM pg_roles WHERE rolname=$1", [role])).rowCount) await admin.query(`CREATE ROLE ${role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`);
      const attributes = (await admin.query("SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=$1", [role])).rows[0];
      assert.ok(Object.values(attributes).every((value) => value === false));
    }
    await admin.query(`REVOKE ALL ON DATABASE climbing_guide_ingest FROM PUBLIC;
      GRANT CONNECT ON DATABASE climbing_guide_ingest TO climbing_migrator,climbing_runtime,climbing_backup,climbing_api;
      REVOKE ALL ON SCHEMA public FROM PUBLIC; GRANT USAGE,CREATE ON SCHEMA public TO climbing_migrator;
      GRANT USAGE ON SCHEMA public TO climbing_runtime,climbing_backup,climbing_api`);
    const migrator = await connect("climbing_migrator"); const lock = await connect("climbing_migrator");
    const api = await connect("climbing_api"); const runtime = await connect("climbing_runtime"); const backup = await connect("climbing_backup");
    for (const [version, phase] of [[27, "subscription_additive"], [30, "local_parser_releases"], [36, "evidence_review"], [37, "evidence_review"], [53,"evidence_review"], [54,"evidence_review"], [55,"evidence_review"], [62,"evidence_review"], [63,"evidence_review"], [64,"evidence_review"], [65,"evidence_review"], [74,"evidence_review"], [75,"evidence_review"], [76,"evidence_review"], [77,"evidence_review"], [78,"evidence_review"], [79,"evidence_review"], [80,"evidence_review"], [81,"evidence_review"], [82,"evidence_review"], [83,"evidence_review"], [84,"evidence_review"], [85,"evidence_review"], [86,"evidence_review"], [89,"evidence_review"], [90,"evidence_review"], [91,"evidence_review"]] as const) {
      const ceiling = files.find((filename) => Number(filename.slice(0, 3)) === version); assert.ok(ceiling);
      await runMigrationLedger(lock, migrator, migrationDirectory, { maximumFilename: ceiling });
      await migrator.query("SELECT set_config('rockingest.cutover_phase',$1,false)", [phase]);
      await migrator.query(policy);
      await check(`migration ${version}: direct roles and application routine execution stay restricted`, async () => {
        await denied(api, "SELECT * FROM schema_migrations LIMIT 1"); await denied(runtime, "SELECT * FROM schema_migrations LIMIT 1");
        assert.equal((await backup.query("SELECT count(*)::int AS count FROM schema_migrations")).rows[0].count, version);
        for (const actor of [api, runtime, backup]) {
          await denied(actor, "CREATE TABLE public.unauthorized_role_fixture(id integer)");
          await denied(actor, "CREATE TEMPORARY TABLE unauthorized_role_fixture(id integer)");
          await denied(actor, "SELECT require_final_reviewer_catalog_submitter()");
        }
        await api.query("INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json) SELECT 'runtime_review','source_page',$1,'{}'::jsonb WHERE false", [randomUUID()]);
        await denied(api, "UPDATE codex_jobs SET input_json='{}' WHERE false");
        await runtime.query("UPDATE codex_jobs SET input_json=input_json WHERE false");
        const allowed = (await migrator.query(`SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname='public' AND p.proowner=(SELECT oid FROM pg_roles WHERE rolname='climbing_migrator')
          AND has_function_privilege('climbing_runtime',p.oid,'EXECUTE') ORDER BY p.proname`)).rows.map((row) => row.proname);
        assert.deepEqual(allowed, version >= 53 ? [...(version >= 66 ? ["rockingest_account_ready"] : []),
          "rockingest_automation_allowed","rockingest_cycle_allowed",
          "rockingest_document_prerequisites","rockingest_page_adjudications_complete","rockingest_page_review_complete",
          ...(version >= 75 ? ["rockingest_preparation_claim_live"] : []),
          ...(version >= 86 ? ["rockingest_register_due_web_work"] : []),
          "rockingest_review_completion","rockingest_review_input_sha256",
          ...(version >= 54 ? ["rockingest_review_recovery_burst_candidates"] : []),
          "rockingest_review_recovery_candidates",
          ...(version >= 66 ? ["rockingest_task_accounts","rockingest_task_readiness"] : []),
          ...(version >= 76 ? ["rockingest_workflow","rockingest_workflow_claim_live"] : []),
          ...(version >= 89 ? ["rockingest_workflow_replacements"] : [])] :
          version >= 32 ? ["rockingest_page_adjudications_complete"] : []);
        if(version>=53) {
          await denied(api,"INSERT INTO runtime_review_completion_receipts(job_id) SELECT gen_random_uuid() WHERE false");
          await denied(runtime,"UPDATE runtime_review_completion_receipts SET validator_version='bad' WHERE false");
        }
        if(version>=76) {
          for (const relation of ["workflow_attempts","workflow_results","workflow_events","workflow_dependencies","workflow_children"]) {
            for (const actor of [runtime,api]) await denied(actor,`DELETE FROM ${relation} WHERE false`);
            await backup.query(`SELECT * FROM ${relation} LIMIT 0`);
          }
          await denied(backup,"SELECT rockingest_workflow('reconcile','{}')");
          await denied(runtime,"SELECT protect_workflow_evidence()");
          const runId=randomUUID(), subjectId=randomUUID();
          await api.query("SELECT rockingest_workflow('start',$1)", [{id:runId,subjectKind:"capture",subjectId,inputKey:"role-test",acceptedAt:new Date().toISOString()}]);
          if(version>=89){
            assert.deepEqual((await api.query('SELECT run_id FROM rockingest_workflow_replacements($1)',[runId])).rows,[{run_id:runId}]);
            await denied(backup,'SELECT * FROM rockingest_workflow_replacements($1)',[runId]);
          }
          await runtime.query("SELECT rockingest_workflow('enqueue',$1)", [{runId,key:"prepare",kind:"capture.prepare",executor:"rockingest-preparation",serviceClass:"foreground",input:{captureId:subjectId,jobId:subjectId}}]);
          assert.equal((await api.query("SELECT remaining_tasks FROM workflow_progress WHERE run_id=$1",[runId])).rows[0].remaining_tasks,version>=82?2:1);
          await api.query("SELECT rockingest_workflow('supersede',$1)", [{runId,reason:"isolated_role_fixture_finished"}]);
        }
        if(version>=65) {
          await denied(api,"INSERT INTO source_page_presentation_jobs DEFAULT VALUES");
          await denied(api,"UPDATE source_page_presentation_jobs SET state='succeeded' WHERE false");
          await denied(runtime,"UPDATE source_page_presentation_jobs SET source_sha256=repeat('b',64) WHERE false");
          await runtime.query('SELECT * FROM source_page_presentation_jobs LIMIT 0');
          await backup.query('SELECT * FROM source_page_presentation_jobs LIMIT 0');
        }
        if(version>=74) {
          for(const actor of [runtime,api,backup])await actor.query('SELECT * FROM runtime_review_unit_receipts LIMIT 0');
          await runtime.query('INSERT INTO runtime_review_unit_receipts(source_page_id) SELECT id FROM source_pages WHERE false');
          await denied(api,'INSERT INTO runtime_review_unit_receipts(source_page_id) SELECT id FROM source_pages WHERE false');
          await denied(runtime,"UPDATE runtime_review_unit_receipts SET context_sha256=repeat('0',64) WHERE false");
          await denied(runtime,'DELETE FROM runtime_review_unit_receipts WHERE false');
        }
        if(version>=54) {
          await runtime.query("SELECT * FROM rockingest_review_recovery_candidates() LIMIT 1");
          await api.query("SELECT * FROM rockingest_review_recovery_candidates() LIMIT 1");
          await denied(runtime,"INSERT INTO fact_decisions DEFAULT VALUES");
          await denied(runtime,"INSERT INTO approved_delivery_outbox DEFAULT VALUES");
          await denied(runtime,"UPDATE processing_settings SET assignments='{}' WHERE false");
          await denied(api,"INSERT INTO agent_calls DEFAULT VALUES");
          await api.query("INSERT INTO fact_decisions(source_document_id) SELECT id FROM source_documents WHERE false");
          await backup.query("SELECT * FROM web_capture_checkpoints LIMIT 1");
          await denied(backup,"UPDATE web_capture_checkpoints SET updated_at=now() WHERE false");
        }
        if(version>=64){
          await denied(runtime,"INSERT INTO fact_feedback_batches DEFAULT VALUES");
          await denied(api,"INSERT INTO fact_repair_revisions DEFAULT VALUES");
          await denied(runtime,"UPDATE fact_feedback_batches SET prompt='' WHERE false");
          await denied(api,"UPDATE fact_feedback_batches SET prompt='' WHERE false");
          await runtime.query('SELECT * FROM fact_feedback_batches LIMIT 0');
          await api.query('SELECT * FROM fact_repair_revisions LIMIT 0');
          await backup.query('SELECT * FROM fact_feedback_batches LIMIT 0');
        }
        if (version >= 30) {
          await api.query("INSERT INTO parser_release_rollbacks(patch_run_id) SELECT id FROM auto_patch_runs WHERE false");
          await denied(api, "INSERT INTO parser_release_rollbacks(patch_run_id,status) SELECT id,'succeeded' FROM auto_patch_runs WHERE false");
          await denied(runtime, "INSERT INTO parser_release_rollbacks DEFAULT VALUES");
        }
      });
      (report.phases as unknown[]).push({ migration: version, phase, status: "passed" });
    }
    await check("task assessments are attributable and immutable, and restored policies retain their authority", async () => {
      const connectionId=randomUUID(),callId=randomUUID();
      await api.query("INSERT INTO agent_connections(id,name,provider,access_type) VALUES($1,'Adaptive role fixture','cohere','api')",[connectionId]);
      await runtime.query(`INSERT INTO agent_calls(id,task,connection_id,model,settings_revision,state,input_sha256,configuration_key,case_key,lease_expires_at)
        VALUES($1,'parser_repair',$2,'fixture',1,'running',$3,'configuration-fixture','case-fixture',now()+interval '1 minute')`,[callId,connectionId,'1'.repeat(64)]);
      const assessment="INSERT INTO agent_task_assessments(call_id,source_kind,source_id,verdict,detail) VALUES($1,$2,'fixture','passed','Independent fixture check')";
      await assert.rejects(runtime.query(assessment,[callId,'task_check']),/completed, attributable/);
      await assert.rejects(runtime.query("UPDATE agent_calls SET case_key='forged-case' WHERE id=$1",[callId]),/pinned/);
      await runtime.query("UPDATE agent_calls SET state='succeeded',finished_at=now() WHERE id=$1",[callId]);
      await runtime.query(assessment,[callId,'task_check']);
      await assert.rejects(runtime.query(assessment,[callId,'human_review']),/existing human fact decision/);
      await assert.rejects(api.query(assessment,[callId,'human_review']),/existing human fact decision/);
      for(const actor of [api,runtime]) {
        await denied(actor,"UPDATE agent_task_assessments SET verdict='failed' WHERE call_id=$1",[callId]);
        await denied(actor,"DELETE FROM agent_task_assessments WHERE call_id=$1",[callId]);
      }
      await denied(runtime,"UPDATE processing_settings SET routing='{}' WHERE false");
      await backup.query("SELECT * FROM agent_task_assessments");
      const restore=await readFile(path.resolve('ops/backup/verify-restored.sql'),'utf8');
      const validation=restore.slice(restore.indexOf('DO $verification$'),restore.indexOf('SELECT count(*) >= 26'));
      const ledger=restore.slice(restore.indexOf('SELECT count(*) >= 26'),restore.indexOf('\\gset'));
      await admin.query('BEGIN');
      try {
        for(const role of ['climbing_runtime','climbing_api','climbing_backup'])await admin.query(`ALTER ROLE ${role} NOLOGIN`);
        await admin.query(validation);
        assert.equal((await admin.query(ledger)).rows[0].migration_ledger_supported,true);
        for(const mutation of [
          'GRANT UPDATE ON agent_task_assessments TO climbing_runtime',
          'GRANT UPDATE(routing) ON processing_settings TO climbing_runtime',
          'ALTER TABLE agent_task_assessments DISABLE TRIGGER validate_agent_task_assessment'
        ]) {
          await admin.query('SAVEPOINT restore_drift');await admin.query(mutation);
          await assert.rejects(admin.query(validation),/restored adaptive/);
          await admin.query('ROLLBACK TO SAVEPOINT restore_drift');
        }
      } finally {await admin.query('ROLLBACK');}
    });
    await check("permission reconciliation removes stale column grants and keeps human records append-only", async () => {
      await migrator.query("GRANT UPDATE(reason) ON review_subject_stamps TO climbing_runtime,climbing_api; GRANT UPDATE(request_json) ON evidence_computation_jobs TO climbing_runtime; GRANT INSERT(status) ON parser_release_rollbacks TO climbing_api");
      await migrator.query(policy);
      for (const table of humanTables) {
        await runtime.query(`SELECT * FROM ${table} LIMIT 0`); await api.query(`SELECT * FROM ${table} LIMIT 0`); await backup.query(`SELECT * FROM ${table} LIMIT 0`);
        await denied(runtime, `INSERT INTO ${table} DEFAULT VALUES`);
        await denied(runtime, `DELETE FROM ${table} WHERE false`); await denied(api, `DELETE FROM ${table} WHERE false`);
        const permissions = (await migrator.query("SELECT has_any_column_privilege('climbing_runtime',$1,'INSERT') AS ri,has_any_column_privilege('climbing_runtime',$1,'UPDATE') AS ru,has_any_column_privilege('climbing_api',$1,'UPDATE') AS au,has_table_privilege('climbing_api',$1,'INSERT') AS ai", [table])).rows[0];
        assert.deepEqual(permissions, { ri: false, ru: false, au: false, ai: true }, table);
      }
      await denied(runtime, "UPDATE evidence_computation_jobs SET request_json='{}' WHERE false");
      await denied(api, "UPDATE review_subject_stamps SET reason='forged' WHERE false");
      await denied(runtime, "UPDATE review_subject_stamps SET reason='forged' WHERE false");
      await denied(api, "INSERT INTO parser_release_rollbacks(patch_run_id,status) SELECT id,'succeeded' FROM auto_patch_runs WHERE false");
    });
    await check("only the API can stamp a raster and submit an upload while workers can append OCR and update allowed job state", async () => {
      const documentId = randomUUID(); const runId = randomUUID(); const pageId = randomUUID(); const assetId = randomUUID(); const evidenceId = randomUUID();
      const hash = createHash("sha256").update(documentId).digest("hex"); const reviewer = { topomareUserId: randomUUID(), displayName: "Isolated role reviewer" };
      await runtime.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'roles.pdf','application/pdf',$2,'/isolated/roles.pdf')", [documentId, hash]);
      await runtime.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
      await runtime.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,width,height,text_content) VALUES($1,$2,$3,1,1000,1000,'Role qualification')", [pageId, documentId, runId]);
      await runtime.query("INSERT INTO source_assets(id,source_document_id,source_page_id,asset_type,media_type,storage_path) VALUES($1,$2,$3,'source_crop','image/png','/isolated/roles.png')", [assetId, documentId, pageId]);
      await runtime.query(`INSERT INTO source_asset_evidence(id,source_asset_id,ingestion_run_id,source_document_id,source_page_id,sha256,original_sha256,byte_size,width,height,orientation_degrees,source_to_crop,source_locator)
        VALUES($1,$2,$3,$4,$5,$6,$6,100,1000,1000,0,'[1,0,0,1,0,0]','{"pageNumber":1}')`, [evidenceId, assetId, runId, documentId, pageId, hash]);
      await api.query(`INSERT INTO source_asset_pixel_attestations(source_asset_id,sha256,canonical_pixel_sha256,pixel_decoder_sha256,mime_type,byte_size,width,height)
        VALUES($1,$2,$2,$2,'image/png',100,1000,1000)`, [assetId, hash]);
      const citationId = `role-citation:${randomUUID()}`;
      await api.query("INSERT INTO evidence_citations(id,source_document_id,source_page_id,citation_json) VALUES($1,$2,$3,'{}')", [citationId, documentId, pageId]);
      const apiUrl = new URL(url); apiUrl.username = "climbing_api"; const apiPool = new pg.Pool({ connectionString: apiUrl.toString() }); pools.push(apiPool);
      const subjects = new ReviewSubjectService(apiPool);
      const asset = await subjects.create(reviewer, { requestId: randomUUID(), subjectKind: "topo_asset", payload: { schemaVersion: "rockingest-source-asset.v1",
        assetId, evidenceId, sha256: hash, canonicalPixelSha256: hash, pixelDecoderSha256: hash, mimeType: "image/png", byteSize: 100, width: 1000, height: 1000,
        orientationDegrees: 0, sourceToCrop: [1, 0, 0, 1, 0, 0], sourceLocator: { pageNumber: 1 }, usageDeclaration: { visibility: "MEMBERS", allowed: true, description: "Isolated role fixture" } },
      dependencies: [], sourceDocumentIds: [documentId], citationIds: [citationId], reason: "Review fixture raster" });
      const stamped = await subjects.stamp(reviewer, asset.subjectId, { requestId: randomUUID(), expectedRevision: 1, expectedDependencySha256: asset.dependencySha256, decision: "approve" });
      assert.equal(stamped.stamp?.reviewerId, reviewer.topomareUserId);
      const readiness = (await sourceReviewReadiness(apiPool, [documentId]))[0]!;
      assert.equal(readiness.currentApproved, 1); assert.equal(readiness.complete, true);
      await denied(runtime, "INSERT INTO review_subject_stamps(subject_id,revision,dependencies_sha256,reviewer_topomare_user_id,decision) VALUES($1,1,$2,$3,'approve')", [asset.subjectId, asset.dependencySha256, reviewer.topomareUserId]);
      const job = (await api.query("INSERT INTO evidence_computation_jobs(kind,subject_id,expected_revision,request_json,requested_by_user_id) VALUES('affine_georeference',$1,1,jsonb_build_object('assetId',$3::text),$2) RETURNING id", [asset.subjectId, reviewer.topomareUserId,assetId])).rows[0].id;
      await runtime.query("UPDATE evidence_computation_jobs SET state='running',attempt_count=1,started_at=clock_timestamp() WHERE id=$1", [job]);
      await denied(runtime, "UPDATE evidence_computation_jobs SET requested_by_user_id=$2 WHERE id=$1", [job, randomUUID()]);
      await denied(api, "UPDATE evidence_computation_jobs SET state='succeeded' WHERE id=$1", [job]);
      const reviewId = randomUUID();
      await runtime.query("INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,prompt_version,status) VALUES($1,$2,$3,$4,'codex','role-test','reviewed')", [reviewId, runId, documentId, pageId]);
      await runtime.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
        VALUES($1,$2,'ocr_region_set_v2','role-test','1','{"regions":[{"regionId":"region"}]}')`, [runId, pageId]);
      const adjudication = (await runtime.query(`INSERT INTO ocr_adjudications(ingestion_run_id,source_document_id,source_page_id,region_id,runtime_review_id,sequence,action,crop_sha256,payload)
        VALUES($1,$2,$3,'region',$4,1,'retry_with_recipe',$5,'{}') RETURNING id`, [runId, documentId, pageId, reviewId, hash])).rows[0].id;
      const workspaceId=randomUUID();
      await runtime.query('INSERT INTO workspace_documents(id) VALUES($1)',[workspaceId]);
      await runtime.query('INSERT INTO source_versions(workspace_document_id,source_document_id) VALUES($1,$2)',[workspaceId,documentId]);
      const generation=(await runtime.query("INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_source_document_id) VALUES($1,1,'provisional',$2) RETURNING id",[workspaceId,documentId])).rows[0].id;
      const quality=(await runtime.query("INSERT INTO quality_attempts(generation_id,source_page_id,region_id,ordinal,effective_fingerprint,effective_input,state) VALUES($1,$2,'region',1,$3,'{\"fixture\":true}','testing') RETURNING id",[generation,pageId,hash])).rows[0].id;
      const retry = (await runtime.query("INSERT INTO ocr_retry_jobs(adjudication_id,quality_attempt_id) VALUES($1,$2) RETURNING id", [adjudication,quality])).rows[0].id;
      await runtime.query("UPDATE ocr_retry_jobs SET state='running',attempt_count=1 WHERE id=$1", [retry]);
      await denied(runtime, "UPDATE ocr_retry_jobs SET adjudication_id=$2 WHERE id=$1", [retry, adjudication]);
      await denied(api, "INSERT INTO ocr_adjudications DEFAULT VALUES"); await denied(api, "UPDATE ocr_retry_jobs SET state='running' WHERE id=$1", [retry]);
      for (const actor of [api, runtime]) assert.equal((await actor.query("SELECT rockingest_page_adjudications_complete($1) AS ready", [runId])).rows[0].ready, false);
      await denied(backup, "SELECT rockingest_page_adjudications_complete($1)", [runId]);
      const uploadId = randomUUID();
      await api.query(`INSERT INTO source_upload_sessions(id,owner_user_id,request_id,manifest,manifest_sha256,size_bytes,chunk_size_bytes)
        VALUES($1,$2,$3,$4::jsonb,$5,1,8388608)`, [uploadId, reviewer.topomareUserId, randomUUID(), JSON.stringify({ sizeBytes: 1, chunkSizeBytes: 8388608, chunkSha256s: [hash] }), hash]);
      await api.query("UPDATE source_upload_sessions SET status='cancelled' WHERE id=$1", [uploadId]);
      await denied(runtime, "SELECT * FROM source_upload_sessions LIMIT 1"); await denied(runtime, "INSERT INTO source_upload_sessions DEFAULT VALUES");
      await denied(runtime, "UPDATE source_upload_sessions SET status='cancelled' WHERE id=$1", [uploadId]);
      await denied(api, "DELETE FROM source_upload_sessions WHERE id=$1", [uploadId]);
      await assert.rejects(api.query("UPDATE source_upload_sessions SET manifest='{}' WHERE id=$1", [uploadId]), /immutable upload/);
    });
    await check("permission reconciliation also removes inherited PUBLIC column grants", async () => {
      await migrator.query("GRANT UPDATE(reason) ON review_subject_stamps TO PUBLIC");
      try {
        await migrator.query(policy);
        await denied(runtime, "UPDATE review_subject_stamps SET reason='forged' WHERE false");
      } finally {
        await migrator.query("REVOKE UPDATE(reason) ON review_subject_stamps FROM PUBLIC");
        await migrator.query(policy);
      }
    });
    await check("QR capture workers can finish source-bound attempts while the API remains read-only", async () => {
      await migrator.query("GRANT UPDATE(request_json) ON qr_capture_requests TO climbing_runtime; GRANT INSERT(request_id),UPDATE(capture_json) ON qr_capture_attempts TO climbing_api");
      await migrator.query(policy);
      const columns = (await migrator.query(`SELECT a.attname FROM pg_attribute a WHERE a.attrelid='qr_capture_requests'::regclass AND a.attnum>0 AND NOT a.attisdropped
        AND has_column_privilege('climbing_runtime','qr_capture_requests',a.attname,'UPDATE') ORDER BY a.attname`)).rows.map((row) => row.attname);
      assert.deepEqual(columns, ["attempt_count", "available_at", "claim_token", "error_code", "lease_expires_at", "result_artifact_id", "state", "updated_at"]);
      for (const table of ["qr_capture_requests", "qr_capture_attempts"]) {
        for (const reader of [api, runtime, backup]) await reader.query(`SELECT * FROM ${table} LIMIT 0`);
        await denied(api, `INSERT INTO ${table} DEFAULT VALUES`); await denied(api, `DELETE FROM ${table} WHERE false`); await denied(runtime, `DELETE FROM ${table} WHERE false`);
      }
      await denied(api, "UPDATE qr_capture_requests SET state='running' WHERE false");
      await denied(runtime, "UPDATE qr_capture_requests SET request_json='{}' WHERE false");
      for (const writer of [api, runtime]) await denied(writer, "UPDATE qr_capture_attempts SET capture_json='{}' WHERE false");
      const documentId = randomUUID(); const runId = randomUUID(); const pageId = randomUUID(); const rawArtifactId = randomUUID();
      const requestId = randomUUID(); const attemptId = randomUUID(); const resultArtifactId = randomUUID();
      const rawUrl = `https://maps.app.goo.gl/${randomUUID()}`; const hash = createHash("sha256").update(rawUrl).digest("hex");
      await runtime.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'roles-qr.pdf','application/pdf',$2,'/isolated/roles-qr.pdf')", [documentId, hash]);
      await runtime.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
      await runtime.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,width,height,text_content) VALUES($1,$2,$3,1,1000,1000,'QR capture role fixture')", [pageId, documentId, runId]);
      const item = { decoded: true, rawPayloadBase64: Buffer.from(rawUrl).toString("base64"), payloadSha256: hash,
        location: { status: "capture_required", semantics: "shortened_map_link", captureUrl: rawUrl } };
      await runtime.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
        VALUES($1,$2,$3,'qr_observations_v1','role-test','1',$4::jsonb)`, [rawArtifactId, runId, pageId, JSON.stringify({ items: [item] })]);
      const request = { schemaVersion: "rockingest-qr-capture-request.v1", sourceArtifactId: rawArtifactId, itemIndex: 0, sourceDocumentId: documentId,
        sourcePageId: pageId, ingestionRunId: runId, requestedUrl: rawUrl, payloadSha256: hash };
      await assert.rejects(runtime.query(`INSERT INTO qr_capture_requests(qr_artifact_id,qr_item_index,source_document_id,source_page_id,ingestion_run_id,request_json)
        VALUES($1,0,$2,$3,$4,$5::jsonb)`, [rawArtifactId, documentId, pageId, runId, JSON.stringify({ ...request, requestedUrl: "https://example.invalid/forged" })]), /payload or initial state/);
      await runtime.query(`INSERT INTO qr_capture_requests(id,qr_artifact_id,qr_item_index,source_document_id,source_page_id,ingestion_run_id,request_json)
        VALUES($1,$2,0,$3,$4,$5,$6::jsonb)`, [requestId, rawArtifactId, documentId, pageId, runId, JSON.stringify(request)]);
      await runtime.query("UPDATE qr_capture_requests SET state='running',attempt_count=1,claim_token=$2,lease_expires_at=now()+interval '5 minutes',updated_at=now() WHERE id=$1", [requestId, randomUUID()]);
      const output = { captureRequestId: requestId, captureAttemptId: attemptId };
      await runtime.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
        VALUES($1,$2,$3,'qr_capture_observation_v1','role-test','1',$4::jsonb)`, [resultArtifactId, runId, pageId, JSON.stringify(output)]);
      await assert.rejects(runtime.query(`INSERT INTO qr_capture_attempts(request_id,attempt_number,state,artifact_id,capture_manifest_sha256,capture_manifest_storage_path,capture_json)
        VALUES($1,1,'succeeded',$2,$3,'/isolated/manifest.json','{}')`, [requestId, resultArtifactId, hash]), /exact derived source artifact/);
      await runtime.query(`INSERT INTO qr_capture_attempts(id,request_id,attempt_number,state,artifact_id,capture_manifest_sha256,capture_manifest_storage_path,capture_json)
        VALUES($1,$2,1,'succeeded',$3,$4,'/isolated/manifest.json',$5::jsonb)`, [attemptId, requestId, resultArtifactId, hash, JSON.stringify({ request, failure: null })]);
      await runtime.query("UPDATE qr_capture_requests SET state='succeeded',result_artifact_id=$2,claim_token=NULL,lease_expires_at=NULL,updated_at=now() WHERE id=$1", [requestId, resultArtifactId]);
      assert.equal((await api.query("SELECT state FROM qr_capture_requests WHERE id=$1", [requestId])).rows[0].state, "succeeded");
      await assert.rejects(runtime.query("UPDATE qr_capture_requests SET error_code='rewrite_terminal' WHERE id=$1", [requestId]), /terminal evidence are immutable/);
      await denied(runtime, "UPDATE qr_capture_attempts SET capture_json='{}' WHERE id=$1", [attemptId]);
      await assert.rejects(migrator.query("UPDATE qr_capture_attempts SET capture_json='{}' WHERE id=$1", [attemptId]), /immutable/);
    });
    await check("permission reconciliation removes PUBLIC default grants for future application tables and sequences", async () => {
      await migrator.query("ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public GRANT SELECT ON TABLES TO PUBLIC; ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public GRANT USAGE,SELECT ON SEQUENCES TO PUBLIC");
      await migrator.query(policy);
      await migrator.query("CREATE TABLE role_policy_default_probe(id bigserial PRIMARY KEY)");
      try {
        for (const reader of [api, runtime, backup]) {
          await denied(reader, "SELECT * FROM role_policy_default_probe");
          await denied(reader, "SELECT last_value FROM role_policy_default_probe_id_seq");
          await denied(reader, "SELECT nextval('role_policy_default_probe_id_seq')");
        }
      } finally { await migrator.query("DROP TABLE role_policy_default_probe"); }
    });
    report.status = checkFailed ? "failed" : "passed";
    report.migrations = (await backup.query("SELECT filename,sha256 FROM schema_migrations ORDER BY filename")).rows;
    t.diagnostic(`Role policy SHA-256 ${report.policySha256}; clean and staged upgrades through091 used separate actual database principals`);
  } catch (error) { report.status = "failed"; report.error = error instanceof Error ? error.message : String(error); throw error; }
  finally {
    await Promise.allSettled(pools.map((pool) => pool.end())); await Promise.allSettled(clients.map((client) => client.end()));
    if (process.env.ROCKINGEST_ROLE_TEST_REPORT) await writeFile(process.env.ROCKINGEST_ROLE_TEST_REPORT, `${JSON.stringify(report, null, 2)}\n`);
  }
});
