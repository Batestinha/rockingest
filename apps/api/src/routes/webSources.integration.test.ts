import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import test from "node:test";
import Fastify from "fastify";
import pg from "pg";
// @ts-expect-error This operational module is JavaScript, exercised as exact SQL below.
import { RESCHEDULE_SQL } from "../../../../ops/topo-qualification/cabo-capture-settings.mjs";

const databaseUrl = process.env.WEB_SOURCES_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;

databaseTest("capture defaults, rescheduling, and manual checks use the real database routes", async () => {
  const admin = new pg.Pool({ connectionString: databaseUrl });
  const schema = `web_capture_${randomUUID().replaceAll("-", "")}`;
  const app = Fastify();
  let routePool: pg.Pool | undefined;
  try {
    await admin.query('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"; CREATE EXTENSION IF NOT EXISTS pg_trgm');
    await admin.query(`CREATE SCHEMA ${schema}`);
    const client = await admin.connect();
    let oldSourceId: string;
    try {
      await client.query(`SET search_path TO ${schema}, public`);
      await client.query(`CREATE TABLE source_documents(id uuid PRIMARY KEY, sha256 text, storage_path text);
        CREATE TABLE reviewers(id uuid PRIMARY KEY);
        CREATE TABLE source_pages(id uuid PRIMARY KEY);
        CREATE TABLE source_snapshot_maintenance_discards(snapshot_id uuid PRIMARY KEY)`);
      for (const name of ["018_monitored_web_sources.sql", "020_web_capture_observation_leases.sql"])
        await client.query(await readFile(new URL(`../../../../db/migrations/${name}`, import.meta.url), "utf8"));
      oldSourceId = (await client.query(`INSERT INTO web_sources(display_name,start_url,normalized_url)
        VALUES('Existing daily choice','https://example.test/old','https://example.test/old') RETURNING id`)).rows[0].id;
      await client.query(await readFile(new URL("../../../../db/migrations/051_monthly_web_capture_default.sql", import.meta.url), "utf8"));
      assert.equal((await client.query("SELECT check_interval_minutes FROM web_sources WHERE id=$1", [oldSourceId])).rows[0].check_interval_minutes, 1440);
      const directDefault = (await client.query(`INSERT INTO web_sources(display_name,start_url,normalized_url)
        VALUES('New database default','https://example.test/db-default','https://example.test/db-default') RETURNING check_interval_minutes`)).rows[0];
      assert.equal(directDefault.check_interval_minutes, 43200);
    } finally { client.release(); }

    const routeUrl = new URL(databaseUrl!);
    routeUrl.searchParams.set("options", `-csearch_path=${schema},public`);
    process.env.DATABASE_URL = routeUrl.toString();
    const { pool } = await import("../db.js");
    routePool = pool;
    const { registerWebSourceRoutes } = await import("./webSources.js");
    await registerWebSourceRoutes(app);
    const create = await app.inject({ method: "POST", url: "/api/web-sources", payload: { startUrl: "https://example.test/monthly" } });
    assert.equal(create.statusCode, 201, create.body);
    assert.equal(create.json().webSource.checkIntervalMinutes, 43200);
    assert.equal(create.json().check.triggerKind, "initial", "first capture remains immediate");

    const recent = (await pool.query(`UPDATE web_sources SET last_checked_at=now()-interval '2 hours',
      next_check_at=now()+interval '22 hours' WHERE id=$1 RETURNING last_checked_at`, [oldSourceId])).rows[0].last_checked_at;
    const update = (payload: object) => app.inject({ method: "PATCH", url: `/api/web-sources/${oldSourceId}`, payload });
    const monthly = await update({ checkIntervalMinutes: 43200 });
    assert.equal(monthly.statusCode, 200, monthly.body);
    assert.equal(Date.parse(monthly.json().webSource.nextCheckAt), new Date(recent).getTime() + 30 * 86400000);
    const version = (await pool.query("SELECT updated_at::text AS version FROM web_sources WHERE id=$1", [oldSourceId])).rows[0].version;
    const repaired = await pool.query(String(RESCHEDULE_SQL), [oldSourceId, monthly.json().webSource.crawlConfig, version]);
    assert.equal(repaired.rowCount, 1);
    assert.equal(new Date(repaired.rows[0].nextCheckAt).getTime(), new Date(recent).getTime() + 30 * 86400000);
    assert.equal((await pool.query(String(RESCHEDULE_SQL), [oldSourceId, monthly.json().webSource.crawlConfig, version])).rowCount, 0,
      "the scheduler repair refuses to overwrite a concurrent source update");
    assert.equal(Number((await pool.query("SELECT count(*) AS total FROM web_source_checks WHERE web_source_id=$1", [oldSourceId])).rows[0].total), 0,
      "changing the interval does not enqueue another capture");
    const weekly = await update({ checkIntervalMinutes: 10080 });
    assert.equal(Date.parse(weekly.json().webSource.nextCheckAt), new Date(recent).getTime() + 7 * 86400000);
    const renamed = await update({ displayName: "Custom weekly capture" });
    assert.equal(renamed.json().webSource.nextCheckAt, weekly.json().webSource.nextCheckAt);

    await pool.query("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES($1,'scheduled')", [oldSourceId]);
    const paused = await update({ monitoringStatus: "paused" });
    assert.equal(paused.json().webSource.nextCheckAt, null);
    assert.equal((await pool.query("SELECT status FROM web_source_checks WHERE web_source_id=$1", [oldSourceId])).rows[0].status, "cancelled");
    const manual = await app.inject({ method: "POST", url: `/api/web-sources/${oldSourceId}/checks`, payload: {} });
    assert.equal(manual.statusCode, 202, manual.body);
    assert.equal(manual.json().check.triggerKind, "manual");
    await update({ monitoringStatus: "paused" });
    assert.equal((await pool.query("SELECT status FROM web_source_checks WHERE id=$1", [manual.json().check.id])).rows[0].status, "queued",
      "turning off automatic capture preserves an explicit manual request");
    const resumed = await update({ monitoringStatus: "active" });
    assert.equal(resumed.json().webSource.checkIntervalMinutes, 10080);
    assert.equal(Date.parse(resumed.json().webSource.nextCheckAt), new Date(recent).getTime() + 7 * 86400000);
    await pool.query("UPDATE web_sources SET last_checked_at=now()-interval '40 days' WHERE id=$1", [oldSourceId]);
    const overdue = await update({ checkIntervalMinutes: 43200 });
    assert.ok(Math.abs(Date.parse(overdue.json().webSource.nextCheckAt) - Date.now()) < 10000, "an overdue capture becomes due now");
  } finally {
    await app.close();
    await routePool?.end();
    await admin.query(`DROP SCHEMA IF EXISTS ${schema} CASCADE`);
    await admin.end();
  }
});
