import assert from "node:assert/strict";
import {constants} from "node:fs";
import {open} from "node:fs/promises";
import {pathToFileURL} from "node:url";

export async function pendingHeavyWork(database) {
  const empty=()=>({queued:0,active:0,blocked:0,oldestQueuedAt:null,blockedReason:null,retryAt:null});
  const names=['rockingest-capture','rockingest-ingestion','rockingest-web-extraction','rockingest-preparation',
    'rockingest-evidence','rockingest-runtime-review','rockingest-topo-records','rockingest-candidate-review',
    'rockingest-automation','rockingest-connection-check'];
  const jobs=Object.fromEntries(names.map(name=>[name,{foreground:empty(),background:empty(),lastCompletedAt:null}]));
  const paused=(await database.query('SELECT paused FROM settings WHERE id=1')).rows[0]?.paused;
  // Each part reads its own partial index; one aggregate over every status scanned all
  // workflow history (375k rows, ~120 ms) on every scheduler poll.
  const rows=(await database.query(`WITH queues(queue_name) AS (VALUES ('capture'),('extract')),
    flight AS (SELECT queue_name,count(*)::int AS queued,min(to_timestamp(created_at/1000.0)) AS oldest FROM dbos.workflow_status
      WHERE status IN ('ENQUEUED','PENDING') AND application_name='rockingest-engine' AND queue_name IN ('capture','extract') GROUP BY queue_name),
    delayed AS (SELECT queue_name,count(*)::int AS blocked,min(to_timestamp(delay_until_epoch_ms/1000.0)) AS retry FROM dbos.workflow_status
      WHERE status='DELAYED' AND application_name='rockingest-engine' AND queue_name IN ('capture','extract') GROUP BY queue_name),
    -- Only recent completions matter: they feed the host's short list of recent work.
    done AS (SELECT queue_name,max(to_timestamp(completed_at/1000.0)) AS completed FROM dbos.workflow_status
      WHERE completed_at>(extract(epoch FROM now())*1000-6*3600000)::bigint AND status='SUCCESS'
        AND application_name='rockingest-engine' AND queue_name IN ('capture','extract') GROUP BY queue_name)
    SELECT q.queue_name,coalesce(f.queued,0) AS queued,coalesce(d.blocked,0) AS blocked,f.oldest,d.retry,c.completed
    FROM queues q LEFT JOIN flight f USING(queue_name) LEFT JOIN delayed d USING(queue_name) LEFT JOIN done c USING(queue_name)`)).rows;
  for(const row of rows){
    const job=jobs[row.queue_name==='capture'?'rockingest-capture':'rockingest-runtime-review'];
    // PENDING includes a worker interrupted by host admission. The native host
    // suppresses duplicate running jobs; once that job exits, these workflows
    // request a fresh admitted worker and DBOS recovers their saved checkpoints.
    job.background={queued:paused?0:row.queued,active:0,blocked:paused?row.blocked+row.queued:row.blocked,oldestQueuedAt:row.oldest,
      blockedReason:paused?'administrative_pause':row.blocked?'retry_backoff':null,retryAt:row.retry};
    job.lastCompletedAt=row.completed;
  }
  return jobs;
}

async function main() {
  assert.equal(process.argv.length, 2, "pending-work probe takes no arguments");
  assert.equal(process.env.NODE_ENV, "production");
  const handle = await open("/run/secrets/api-database-url", constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  let databaseUrl;
  try {
    const before = await handle.stat();
    assert.ok(before.isFile() && before.nlink === 1 && before.uid === process.getuid()
      && (before.mode & 0o077) === 0 && before.size > 0 && before.size <= 65536);
    databaseUrl = (await handle.readFile("utf8")).trim();
    const after = await handle.stat();
    assert.ok(before.ino === after.ino && before.size === after.size && before.mtimeMs === after.mtimeMs);
  } finally { await handle.close(); }
  const { default: pg } = await import("pg");
  const database = new pg.Client({ connectionString: databaseUrl, application_name: "rockingest-pending-heavy-work",
    connectionTimeoutMillis: 3000, statement_timeout: 1500, query_timeout: 2000 });
  await database.connect();
  try {
    await database.query("BEGIN READ ONLY");
    // These bounded hints repeatedly call evidence functions; compilation costs
    // more than execution on a live backlog. This changes only this transaction.
    await database.query("SET LOCAL jit=off");
    const jobs = await pendingHeavyWork(database);
    console.log(JSON.stringify({ schemaVersion: "topomare.pending-work.v6", app: "rockingest", jobs }));
  } finally {
    await database.query("ROLLBACK").catch(() => {});
    await database.end();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => { console.error("RockIngest pending-work probe failed"); process.exitCode = 1; });
}
