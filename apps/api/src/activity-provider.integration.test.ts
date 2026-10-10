import { test } from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import {readFile} from 'node:fs/promises';
import pg from "pg";
import { ActivityQuerySchema, activityKey } from "./activity-contract.js";
import {
  readRockingestActivity,
  ROCKINGEST_ACTIVITY_SQL,
} from "./activity-provider.js";
import { readSqlActivity } from "./activity-sql.js";
import {transition} from './workflow.js';

const url = process.env.ACTIVITY_TEST_DATABASE_URL;
const at = new Date().toISOString();
const projection = `SELECT 'test' AS kind,'guide-processing' AS activity,jsonb_build_object(
 'id',id,'title','Guide '||id,'state',CASE WHEN id%2=0 THEN 'queued' ELSE 'running' END,
 'created_at','${at}','updated_at','${at}') AS j FROM generate_series(1,72) id`;
test(
  "native pagination and activity use durable ownership instead of legacy model timestamps",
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
      const tokens:string[]=[];
      await client.query("BEGIN");
      try {
        await client.query(await readFile(new URL('../../../tests/e2e/workflow-provider.sql',import.meta.url),'utf8'));
        const document=randomUUID();
        await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
          VALUES($1,'Isolated activity fixture.pdf','application/pdf',$2,'/unused')`,[document,document.replaceAll('-','').repeat(2)]);
        const ingestion=(await client.query('INSERT INTO ingestion_runs(source_document_id) VALUES($1) RETURNING *',[document])).rows[0];
        const own=async(executor:string,serviceClass:string,taskId:string)=>{
          const token=randomUUID();tokens.push(token);
          await client.query("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
          assert.ok(await transition(client,'claim',{executor,serviceClass,taskId,token,leaseSeconds:60}));
          return token;
        };
        const extractionToken=await own('rockingest-ingestion','foreground',ingestion.workflow_task_id);
        await transition(client,'finish',{taskId:ingestion.workflow_task_id,token:extractionToken,
          evidence:{fixture:'isolated upstream boundary'},sha256:'a'.repeat(64),successors:[]});
        const id = randomUUID();
        const job=(await client.query(
          `INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,started_at,input_json)
    VALUES($1,'runtime_review','ingestion_run',$2,'running',now()-interval '1 hour','{"secret":"must not appear"}') RETURNING *`,
          [id, ingestion.id],
        )).rows[0];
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
        assert.notEqual(await state(), "running",'a fresh native timestamp cannot manufacture a live workflow owner');
        await own('rockingest-runtime-review','background',job.workflow_task_id);
        assert.equal(await state(), "running");
        await client.query("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=$1",[job.workflow_task_id]);
        assert.equal(await state(), "waiting",'an expired owner is visible without waiting for a legacy timestamp timeout');
        assert.ok((await client.query(`SELECT 1 FROM (${ROCKINGEST_ACTIVITY_SQL}) p
          WHERE kind='workflow' AND j->>'phase'='Source completion audit'`)).rowCount,
          'coordinator obligations must also remain visible');
      } finally {
        await client.query("ROLLBACK");
        for(const token of tokens)await client.query("SELECT pg_advisory_unlock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
        client.release();
      }
    } finally {
      await pool.end();
    }
  },
);
