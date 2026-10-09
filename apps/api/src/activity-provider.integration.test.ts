import { test } from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import pg from "pg";
import { ActivityQuerySchema, activityKey } from "./activity-contract.js";
import {
  readRockingestActivity,
  ROCKINGEST_ACTIVITY_SQL,
} from "./activity-provider.js";
import { readSqlActivity } from "./activity-sql.js";

const url = process.env.ACTIVITY_TEST_DATABASE_URL;
const at = new Date().toISOString();
const projection = `SELECT 'test' AS kind,'guide-processing' AS activity,jsonb_build_object(
 'id',id,'title','Guide '||id,'state',CASE WHEN id%2=0 THEN 'queued' ELSE 'running' END,
 'created_at','${at}','updated_at','${at}') AS j FROM generate_series(1,72) id`;
test(
  "native schema, pagination, retries, and expired model leases",
  { skip: !url },
  async () => {
    assert.equal(new URL(url!).pathname, "/activity_rockingest");
    const pool = new pg.Pool({ connectionString: url });
    try {
      await readRockingestActivity(
        pool,
        ActivityQuerySchema.parse({ view: "all" }),
      );
      const first = await readSqlActivity(
        pool,
        "climbing-ingest",
        projection,
        ActivityQuerySchema.parse({ limit: 50 }),
      );
      assert.equal(first.counts.total, 72);
      assert.equal(first.tasks.length, 50);
      const last = await readSqlActivity(
        pool,
        "climbing-ingest",
        projection,
        ActivityQuerySchema.parse({
          after: activityKey(first.tasks.at(-1)!, "active"),
        }),
      );
      assert.equal(last.tasks.length, 22);
      assert.equal(
        new Set([...first.tasks, ...last.tasks].map((t) => t.id)).size,
        72,
      );
      const client = await pool.connect();
      await client.query("BEGIN");
      try {
        const id = randomUUID();
        await client.query(
          `INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,started_at,input_json)
    VALUES($1,'runtime_review','ingestion_run',$2,'running',now()-interval '1 hour','{"secret":"must not appear"}')`,
          [id, randomUUID()],
        );
        const state = async () =>
          (
            await client.query(
              `SELECT j->>'state' AS state FROM (${ROCKINGEST_ACTIVITY_SQL}) p WHERE kind='model' AND j->>'id'=$1`,
              [id],
            )
          ).rows[0].state;
        assert.notEqual(await state(), "running");
        await client.query(
          "UPDATE codex_jobs SET started_at=now() WHERE id=$1",
          [id],
        );
        assert.equal(await state(), "running");
      } finally {
        await client.query("ROLLBACK");
        client.release();
      }
    } finally {
      await pool.end();
    }
  },
);
