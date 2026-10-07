// Run only in an isolated PostgreSQL test environment with seeded subject publications.
// The disposable clone and all temporary role changes are removed on completion.
import pg from 'pg';
import { readFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
const adminUrl = process.env.SOURCE_EVIDENCE_RESTORE_ADMIN_URL;
const sourceDatabase = process.env.SOURCE_EVIDENCE_RESTORE_SOURCE_DATABASE;
assert.ok(adminUrl && sourceDatabase && /^[a-z][a-z0-9_]{0,62}$/.test(sourceDatabase), 'Explicit isolated admin URL and seeded source database are required');
const database = `rockingest_restore_test_${randomUUID().replaceAll('-', '')}`;
const admin = new pg.Client({ connectionString: adminUrl });
await admin.connect();
await admin.query(`CREATE DATABASE ${database} TEMPLATE ${sourceDatabase}`);
const isolatedUrl = new URL(adminUrl); isolatedUrl.pathname = `/${database}`;
const client = new pg.Client({ connectionString: isolatedUrl.toString() });
await client.connect();
try {
  await client.query('BEGIN');
  for (const role of ['climbing_runtime','climbing_api','climbing_backup']) {
    if (!(await client.query('SELECT 1 FROM pg_roles WHERE rolname=$1',[role])).rowCount) await client.query(`CREATE ROLE ${role}`);
    await client.query(`ALTER ROLE ${role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`);
  }
  await client.query('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM climbing_api,climbing_runtime,climbing_backup');
  await client.query('GRANT SELECT ON ALL TABLES IN SCHEMA public TO climbing_api,climbing_runtime,climbing_backup');
  await client.query('REVOKE ALL ON schema_migrations FROM climbing_api,climbing_runtime');
  await client.query(`GRANT INSERT ON source_works,evidence_citations,source_bibliography_observations,source_edition_assertions,
    source_priority_policy_versions,candidate_identity_contexts,evidence_review_operations,reconciliation_clusters,
    reconciliation_membership_events,reconciliation_field_observations,reconciliation_match_decisions,reconciliation_lineage_events,
    source_asset_pixel_attestations,review_subjects,review_subject_revisions,review_subject_stamps,catalog_subject_publication_snapshots,
    catalog_subject_publication_receipts,source_asset_crop_requests,place_evidence_items,place_interpretation_revision_items,
    reconciliation_run_receipts,reconciliation_candidate_match_inputs TO climbing_api`);
  const routines = (await client.query(`SELECT p.oid::regprocedure::text AS name FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND NOT EXISTS(SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e')`)).rows;
  for (const row of routines) await client.query(`REVOKE ALL ON FUNCTION ${row.name} FROM PUBLIC,climbing_api,climbing_runtime,climbing_backup`);
  await client.query('GRANT EXECUTE ON FUNCTION rockingest_page_adjudications_complete(uuid) TO climbing_api,climbing_runtime');
  const source = await readFile(new URL('../../../ops/backup/verify-restored.sql', import.meta.url),'utf8');
  const validation = source.slice(source.indexOf('DO $verification$'), source.indexOf('SELECT count(*) >= 26'));
  const ledger = source.slice(source.indexOf('SELECT count(*) >= 26'), source.indexOf('\\gset'));
  await client.query(validation);
  assert.ok(Number((await client.query('SELECT count(*) AS n FROM catalog_subject_publication_snapshots')).rows[0].n) > 0,
    'The isolated source fixture must contain an actual sealed publication');
  assert.equal((await client.query(ledger)).rows[0].migration_ledger_supported, true);
  const rejects = async (sql, expected) => {
    await client.query('SAVEPOINT negative');
    try { await client.query(sql); await assert.rejects(client.query(validation), expected); }
    finally { await client.query('ROLLBACK TO SAVEPOINT negative'); }
  };
  await rejects('GRANT EXECUTE ON FUNCTION rockingest_page_adjudications_complete(uuid) TO PUBLIC', /unreviewed execution privileges/);
  await rejects('GRANT EXECUTE ON FUNCTION rockingest_page_adjudications_complete(uuid) TO climbing_backup', /unreviewed execution privileges/);
  await rejects('REVOKE EXECUTE ON FUNCTION rockingest_page_adjudications_complete(uuid) FROM climbing_api', /OCR readiness helper permission/);
  await rejects('GRANT INSERT ON review_subject_stamps TO climbing_runtime', /human evidence privileges/);
  await rejects('GRANT INSERT ON source_edition_assertions TO climbing_runtime', /human evidence privileges/);
  await rejects('GRANT UPDATE ON source_asset_pixel_attestations TO climbing_api', /human evidence privileges/);
  await rejects('ALTER TABLE catalog_subject_publication_snapshots DISABLE TRIGGER catalog_subject_snapshots_immutable', /evidence review trigger/);
  await rejects(`ALTER TABLE catalog_subject_publication_snapshots DISABLE TRIGGER ALL;
    UPDATE catalog_subject_publication_snapshots SET submitted_by_user_id='bede9a46-be49-49bb-a3df-b96f03a2e0ab'`, /immutable human stamp or evidence digest/);
  console.log('Restored evidence database: positive seal/ledger/ACL verification and eight negative cases passed');
  if (!(await client.query("SELECT 1 FROM schema_migrations WHERE filename='037_qr_capture_requests.sql'")).rowCount) {
    const migration = await readFile(new URL('../../../db/migrations/037_qr_capture_requests.sql', import.meta.url), 'utf8');
    await client.query(migration);
    await client.query('INSERT INTO schema_migrations(filename,sha256) VALUES($1,$2)',
      ['037_qr_capture_requests.sql', createHash('sha256').update(migration).digest('hex')]);
  }
  for (const name of ['validate_qr_capture_request()', 'guard_qr_capture_request_update()', 'validate_qr_capture_attempt()']) {
    await client.query(`REVOKE ALL ON FUNCTION ${name} FROM PUBLIC,climbing_api,climbing_runtime,climbing_backup`);
  }
  await client.query(validation);
  assert.equal((await client.query(ledger)).rows[0].migration_ledger_supported, true);
  await rejects('ALTER TABLE qr_capture_attempts DISABLE TRIGGER qr_capture_attempts_source_binding', /QR capture trigger is missing/);
  await rejects('GRANT EXECUTE ON FUNCTION validate_qr_capture_request() TO climbing_runtime', /unreviewed execution privileges/);
  console.log('Final 001–037 ledger and QR trigger/function restore checks passed');
} finally {
  await client.query('ROLLBACK').catch(()=>{});
  await client.end();
  await admin.query(`DROP DATABASE ${database} WITH (FORCE)`);
  await admin.end();
}
