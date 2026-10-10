import assert from "node:assert/strict";
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { pathToFileURL } from "node:url";

// Read-only projection of the workflow authority; host admission still owns
// resource capacity and fairness between applications.
const EMPTY = Object.freeze({ queued: 0, active: 0, blocked: 0, oldestQueuedAt: null, blockedReason: null, retryAt: null });
const mergeClasses = (left, right) => ({ queued: left.queued + right.queued, active: left.active + right.active,
  blocked: left.blocked + right.blocked,
  oldestQueuedAt: [left.oldestQueuedAt, right.oldestQueuedAt].filter(Boolean).sort((a,b)=>new Date(a)-new Date(b))[0] ?? null,
  blockedReason: left.blockedReason ?? right.blockedReason,
  retryAt: [left.retryAt, right.retryAt].filter(Boolean).sort((a,b)=>new Date(a)-new Date(b))[0] ?? null });

export async function pendingHeavyWork(database) {
  const jobs=Object.fromEntries(['rockingest-capture','rockingest-ingestion','rockingest-web-extraction',
    'rockingest-preparation','rockingest-evidence','rockingest-runtime-review','rockingest-topo-records',
    'rockingest-candidate-review','rockingest-automation','rockingest-connection-check']
    .map(executor=>[executor,{foreground:{...EMPTY},background:{...EMPTY},lastCompletedAt:null}]));
  const rows=(await database.query('SELECT * FROM workflow_pending')).rows;
  for(const row of rows){
    if(row.executor==='rockingest-coordinator')continue;
    if(!jobs[row.executor]||!['foreground','background'].includes(row.service_class))
      throw new Error('Workflow advertises an unsupported native executor');
    jobs[row.executor][row.service_class]={queued:row.queued,active:row.active,blocked:row.blocked,
      oldestQueuedAt:row.oldest_queued_at,blockedReason:row.blocked_reason,retryAt:row.retry_at};
  }
  // Intake has no source task yet. Provider commissioning and fixture discovery
  // register their durable work when admitted. Source eligibility comes only
  // from workflow_pending above, including provider and prerequisite gates.
  const readiness = async (task) => (await database.query('SELECT rockingest_task_readiness($1) AS readiness', [task])).rows[0].readiness;
  const count = async (sql, values = [], gate = { ready: true }) => {
    const row = (await database.query(`WITH items AS (${sql}) SELECT
      count(*) FILTER(WHERE NOT active AND (retry_at IS NULL OR retry_at<=now()))::int AS queued,
      count(*) FILTER(WHERE active)::int AS active,
      count(*) FILTER(WHERE NOT active AND retry_at>now())::int AS blocked,
      min(created_at) FILTER(WHERE NOT active) AS oldest,
      min(retry_at) FILTER(WHERE NOT active AND retry_at>now()) AS retry_at FROM items`, values)).rows[0];
    return { queued: gate.ready ? row.queued : 0, active: row.active,
      blocked: row.blocked + (gate.ready ? 0 : row.queued), oldestQueuedAt: row.oldest,
      blockedReason: !gate.ready && row.queued + row.blocked ? gate.reason : row.blocked ? 'retry_backoff' : null,
      retryAt: !gate.ready ? gate.retryAt ?? null : row.retry_at };
  };
  const repairGate = await readiness('parser_repair');
  const repair = await count(`SELECT c.id,c.created_at,false AS active,NULL::timestamptz AS retry_at
    FROM parser_gap_clusters c WHERE c.fixture_readiness='ready' AND c.status='eligible'
      AND NOT EXISTS(SELECT 1 FROM codex_jobs j WHERE j.resource_type='parser_gap_cluster' AND j.resource_id=c.id
        AND j.workflow_task_id IS NOT NULL)
      AND NOT EXISTS(SELECT 1 FROM auto_patch_runs r WHERE r.cluster_id=c.id
        AND (r.status NOT IN('failed','cancelled','merged','rolled_back') OR r.fixture_evidence_digest=c.fixture_evidence_digest))`,[],repairGate);
  const missing = await count(`SELECT c.id,c.created_at,false AS active,NULL::timestamptz AS retry_at
    FROM parser_gap_clusters c WHERE c.fixture_readiness='blocked'
      AND (c.eligibility_json->>'blockedReason'='fixture_evidence_missing' OR EXISTS(SELECT 1 FROM auto_patch_runs r WHERE r.cluster_id=c.id AND r.status='queued'))
      AND (NOT EXISTS(SELECT 1 FROM parser_gap_evidence e WHERE e.cluster_id=c.id)
        OR EXISTS(SELECT 1 FROM parser_gap_evidence e
          LEFT JOIN source_pages p ON p.id=e.source_page_id
          LEFT JOIN llm_runtime_reviews review ON review.id=e.review_id
          LEFT JOIN source_cycles cycle ON cycle.id=COALESCE(p.ingestion_run_id,review.ingestion_run_id)
          WHERE e.cluster_id=c.id AND cycle.state IS DISTINCT FROM 'ended'))`);
  repair.blocked += missing.queued;
  if (missing.queued) { repair.blockedReason='fixture_evidence_missing'; repair.retryAt=null; }
  repair.oldestQueuedAt=[repair.oldestQueuedAt,missing.oldestQueuedAt].filter(Boolean).sort()[0] ?? null;
  // A changed evidence set needs one deterministic preflight, even while AI is blocked.
  const preflight=await count(`SELECT id,created_at,false AS active,NULL::timestamptz AS retry_at FROM parser_gap_clusters c
    WHERE fixture_readiness='pending' AND (eligibility_json->>'eligible'='true' OR eligibility_json->>'blockedReason'='fixture_evidence_missing'
      OR EXISTS(SELECT 1 FROM auto_patch_runs r WHERE r.cluster_id=c.id AND r.status='queued'))`);
  repair.queued += preflight.queued;
  repair.oldestQueuedAt=[repair.oldestQueuedAt,preflight.oldestQueuedAt].filter(Boolean).sort()[0] ?? null;
  const checks = await count(`SELECT t.id,t.created_at,COALESCE(t.state='running' AND t.lease_expires_at>now(),false) AS active,
    CASE WHEN c.auth_blocked_revision=c.configuration_revision THEN 'infinity'::timestamptz
      ELSE GREATEST(t.next_retry_at,c.cooldown_until) END AS retry_at
    FROM agent_connection_tests t JOIN agent_connections c ON c.id=t.connection_id
    WHERE t.state IN('queued','running') AND c.enabled AND t.connection_revision=c.configuration_revision
    UNION ALL SELECT id,created_at,false,cooldown_until FROM (SELECT DISTINCT c.id,c.created_at,c.cooldown_until,
      a.model,a.reasoning_settings,a.needs_vision
      FROM processing_settings s,LATERAL jsonb_object_keys(s.routing->'tasks') task,
      LATERAL rockingest_task_accounts(task) a JOIN agent_connections c ON c.id=a.connection_id
      WHERE NOT a.access_checked AND rockingest_account_ready(c) AND NOT EXISTS(SELECT 1 FROM agent_connection_tests t
        WHERE t.connection_id=c.id AND t.model=a.model AND t.reasoning_settings=a.reasoning_settings
          AND t.needs_vision=a.needs_vision AND t.connection_revision=c.configuration_revision)) missing_checks`);
  if (checks.retryAt === Infinity || checks.retryAt === 'infinity') {
    checks.retryAt=null; checks.blockedReason='agent_auth_unavailable';
  }
  jobs['rockingest-automation'].background=mergeClasses(jobs['rockingest-automation'].background,repair);
  jobs['rockingest-connection-check'].background=mergeClasses(jobs['rockingest-connection-check'].background,checks);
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
