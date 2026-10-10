import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { pendingHeavyWork } from '../../ops/production/pending-heavy-work.mjs';

test('live queue excludes obsolete captures and ended-cycle fixture blockers, preserving current work and history', {
  skip: !process.env.STALE_QUEUE_TEST_DATABASE_URL,
}, async () => {
  assert.equal(process.env.STALE_QUEUE_TEST_DATABASE_URL, 'postgresql://postgres@127.0.0.1/stale_queue_test');
  const {default: pg} = await import('pg');
  const db = new pg.Client({connectionString: process.env.STALE_QUEUE_TEST_DATABASE_URL});
  await db.connect();
  try {
    await db.query('BEGIN');
    const schema = 'pending_queue_' + randomUUID().replaceAll('-', '');
    await db.query(`CREATE SCHEMA ${schema}; SET LOCAL search_path=${schema}`);
    await db.query(`
      CREATE TABLE ingestion_runs(id uuid,created_at timestamptz,status text,lease_expires_at timestamptz,service_class text,completed_at timestamptz,source_document_id uuid);
      CREATE TABLE source_captures(id uuid,state text,created_at timestamptz DEFAULT now(),deletion_state text DEFAULT 'retained');
      CREATE TABLE capture_preparation_jobs(id uuid DEFAULT gen_random_uuid(),capture_id uuid,attempt int,state text,created_at timestamptz DEFAULT now(),completed_at timestamptz DEFAULT now()-interval '2 days',lease_expires_at timestamptz,lease_token uuid,error_code text,checkpoint jsonb DEFAULT '{}');
      CREATE TABLE ocr_retry_jobs(id uuid DEFAULT gen_random_uuid(),state text,created_at timestamptz DEFAULT now());
      CREATE TABLE parser_gap_clusters(id uuid DEFAULT gen_random_uuid(),created_at timestamptz DEFAULT now(),fixture_readiness text,eligibility_json jsonb);
      CREATE TABLE auto_patch_runs(cluster_id uuid,status text);
      CREATE TABLE parser_gap_evidence(cluster_id uuid,source_page_id uuid,review_id uuid);
      CREATE TABLE source_pages(id uuid,ingestion_run_id uuid);
      CREATE TABLE llm_runtime_reviews(id uuid,ingestion_run_id uuid);
      CREATE TABLE source_cycles(id uuid,state text);
      CREATE FUNCTION rockingest_cycle_allowed(id uuid) RETURNS boolean LANGUAGE sql AS $$ SELECT true $$;
    `);
    await db.query(await readFile(new URL('../../db/migrations/075_preparation_claim_ownership.sql',import.meta.url),'utf8'));
    const query = async (sql, values) => {
      if (sql.includes('AS readiness')) return {rows:[{readiness:{ready:true}}]};
      if (sql.includes('FROM capture_preparation_jobs j') ||
          sql.includes("c.fixture_readiness='blocked'")) return db.query(sql, values);
      return {rows:[{queued:0,active:0,blocked:0,oldest:null,retry_at:null}]};
    };
    const old=randomUUID(), current=randomUUID(), cancelled=randomUUID();
    await db.query(`INSERT INTO source_captures(id,state) VALUES($1,'promoted'),($2,'failed'),($3,'cancelled')`, [old,current,cancelled]);
    await db.query(`INSERT INTO capture_preparation_jobs(capture_id,attempt,state) VALUES($1,1,'failed'),($1,2,'succeeded'),($2,1,'failed'),($3,1,'queued')`, [old,current,cancelled]);
    await db.query("INSERT INTO ocr_retry_jobs(state) VALUES('queued'),('queued')");
    const ended=randomUUID(), active=randomUUID(), pageOld=randomUUID(), pageNew=randomUUID();
    await db.query(`INSERT INTO source_cycles VALUES($1,'ended'),($2,'active')`, [ended,active]);
    await db.query(`INSERT INTO source_pages VALUES($1,$2),($3,$4)`, [pageOld,ended,pageNew,active]);
    const oldGap=(await db.query(`INSERT INTO parser_gap_clusters(fixture_readiness,eligibility_json) VALUES('blocked','{"blockedReason":"fixture_evidence_missing"}') RETURNING id`)).rows[0].id;
    await db.query('INSERT INTO parser_gap_evidence VALUES($1,$2,NULL)', [oldGap,pageOld]);
    let jobs=await pendingHeavyWork({query});
    assert.equal(jobs['rockingest-preparation'].foreground.queued,1);
    assert.equal(jobs['rockingest-ingestion'].foreground.queued,0);
    assert.equal(jobs['rockingest-automation'].background.blocked,0);
    await db.query('INSERT INTO parser_gap_evidence VALUES($1,$2,NULL)', [oldGap,pageNew]);
    jobs=await pendingHeavyWork({query});
    assert.equal(jobs['rockingest-automation'].background.blocked,1);
    assert.equal(jobs['rockingest-automation'].background.blockedReason,'fixture_evidence_missing');
    assert.equal(jobs['rockingest-automation'].background.retryAt,null);
    assert.equal((await db.query("SELECT count(*)::int AS n FROM capture_preparation_jobs WHERE state='failed'")).rows[0].n,2);
    assert.equal((await db.query('SELECT count(*)::int AS n FROM parser_gap_evidence')).rows[0].n,2);
    const diagnostic=randomUUID();
    await db.query("INSERT INTO source_captures(id,state) VALUES($1,'failed')",[diagnostic]);
    await db.query(`INSERT INTO capture_preparation_jobs(capture_id,attempt,state,error_code,completed_at)
      VALUES($1,1,'failed','preparation_tool_failed',now())`,[diagnostic]);
    jobs=await pendingHeavyWork({query});
    assert.equal(jobs['rockingest-preparation'].foreground.queued,2);
    await db.query(`UPDATE capture_preparation_jobs SET checkpoint='{"failureDiagnosticsVersion":"bounded-offline-failure-v1"}'
      WHERE capture_id=$1`,[diagnostic]);
    jobs=await pendingHeavyWork({query});
    assert.equal(jobs['rockingest-preparation'].foreground.queued,1);
    const abandoned=randomUUID(),token=randomUUID();
    await db.query("INSERT INTO source_captures(id,state) VALUES($1,'preparing')",[abandoned]);
    await db.query(`INSERT INTO capture_preparation_jobs(capture_id,attempt,state,lease_token,lease_expires_at,checkpoint)
      VALUES($1,1,'running',$2,now()+interval '5 minutes','{"leaseProtocol":"preparation-session-v1"}')`,[abandoned,token]);
    jobs=await pendingHeavyWork({query});
    assert.equal(jobs['rockingest-preparation'].foreground.queued,2,'A dead owner is discoverable before its timestamp expires');
    const owner=new pg.Client({connectionString:process.env.STALE_QUEUE_TEST_DATABASE_URL});
    await owner.connect();
    try {
      await owner.query("SELECT pg_advisory_lock(hashtext('rockingest-preparation-claim'),hashtext($1::uuid::text))",[token]);
      jobs=await pendingHeavyWork({query});
      assert.equal(jobs['rockingest-preparation'].foreground.queued,1);
      assert.equal(jobs['rockingest-preparation'].foreground.active,1,'Discovery preserves the live owner');
    } finally {await owner.end();}
    jobs=await pendingHeavyWork({query});
    assert.equal(jobs['rockingest-preparation'].foreground.queued,2);
    assert.equal(jobs['rockingest-preparation'].foreground.active,0);
  } finally {
    await db.query('ROLLBACK');
    await db.end();
  }
});
