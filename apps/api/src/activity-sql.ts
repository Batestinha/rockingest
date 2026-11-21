import type { Pool } from "pg";
import {
  ActivityProviderPageSchema,
  type ActivityQuery,
  type ActivitySource,
} from "./activity-contract.js";
// SQL fragments are static application-owned projections, never supplied by an HTTP caller.
export async function readSqlActivity(
  pool: Pool,
  source: ActivitySource,
  projection: string,
  query: ActivityQuery,
  // A scalar count of finished tasks the projection leaves out but the total counts (see engineActivity.ts).
  uncounted?: string,
) {
  // Platform sends every provider the same query, a source filter meant for another provider included: its background
  // work reads {view: active, source: catalog} and {source: server} from all of them (background-work-service.ts). Every
  // task here is `source`'s, so another source's filter matches nothing and needs no statement, and this source's own
  // filter is no filter. Passed on, either one took the filtered path (every finished unit in the window built) past the
  // 3 s timeout, two at a time, whenever RockDB showed its background work (2026-11-21 17:39:51 and 17:41:50).
  if (query.source !== undefined && query.source !== source)
    return ActivityProviderPageSchema.parse({ schemaVersion: "topomare.activity-provider.v1", source,
      observedAt: new Date().toISOString(), tasks: [], counts: { total: 0, running: 0, waiting: 0, attention: 0 }, hasMore: false });
  // Keep JSON projections behind planning fences: inlining every field of each
  // union branch repeatedly can exhaust planner memory before the timeout fires.
  const sql = `WITH raw AS MATERIALIZED (${projection}), base_tasks AS MATERIALIZED (
 SELECT jsonb_build_object(
  'id',$1||':'||kind||':'||(j->>'id'),'source',$1,'activity',activity,'executor',j->>'executor',
  'title',left(coalesce(nullif(j->>'title',''),activity||' · '||left(j->>'id',8)),240),
  'kind',CASE WHEN j->>'service_class'='foreground' OR j->>'trigger_kind' IN('initial','manual') OR j->>'actor_user_id' IS NOT NULL THEN 'member' ELSE 'automatic' END,
  'state',CASE
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('succeeded','completed','ready','published','verified') THEN 'succeeded'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('failed','error','quarantined') THEN 'failed'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) ='cancelled' THEN 'cancelled'
    WHEN lower(coalesce(j->>'state',j->>'status','queued'))='interrupted' THEN 'interrupted'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) ='superseded' THEN 'superseded'
    WHEN lower(coalesce(j->>'state',j->>'status','queued'))='expired' THEN 'expired'
    WHEN lower(coalesce(j->>'state',j->>'status','queued'))='rolled_back' THEN 'rolled_back'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('skipped','no_data') THEN 'skipped'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('blocked','awaiting_user','needs_attention') THEN 'blocked'
    WHEN lower(coalesce(j->>'state',j->>'status','queued'))='paused' THEN 'paused'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('rate_limited','retrying') OR (lower(coalesce(j->>'state',j->>'status','queued')) IN('queued','waiting') AND greatest((j->>'next_retry_at')::timestamptz,(j->>'retry_after')::timestamptz,(j->>'available_at')::timestamptz)::timestamptz>now()) THEN 'retrying'
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('running','processing','building','verifying','claimed','downloading','validating','publishing','preparing','finalizing','cancel_requested') THEN CASE WHEN j ? 'lease_expires_at' AND coalesce((j->>'lease_expires_at')::timestamptz>now(),false)=false THEN 'waiting' ELSE 'running' END
    WHEN lower(coalesce(j->>'state',j->>'status','queued')) IN('queued','waiting','pending','passes_complete') THEN 'waiting' ELSE 'unknown' END,
  'createdAt',coalesce(j->>'created_at',j->>'queued_at',j->>'requested_at'),
  'updatedAt',coalesce(j->>'updated_at',j->>'progress_at',j->>'completed_at',j->>'finished_at',j->>'started_at',j->>'created_at',j->>'queued_at',j->>'requested_at'),
  'startedAt',j->>'started_at','completedAt',coalesce(j->>'completed_at',j->>'finished_at'),
  'heartbeatAt',coalesce(j->>'heartbeat_at',j->>'progress_at'),
  'stage',coalesce(j->>'phase',j->>'stage',j->'runtime_progress'->>'stage'),
  'progress',CASE WHEN jsonb_typeof(j->'runtime_progress'->'completedSteps')='number' AND jsonb_typeof(j->'runtime_progress'->'totalSteps')='number' AND (j->'runtime_progress'->>'totalSteps')::numeric>0 THEN jsonb_build_object('completed',(j->'runtime_progress'->>'completedSteps')::numeric,'total',(j->'runtime_progress'->>'totalSteps')::numeric,'unit',coalesce(j->'runtime_progress'->>'unit','steps')) ELSE NULL END,
  'reason',CASE WHEN lower(j->>'state')='no_data' THEN 'source_data_unavailable' WHEN coalesce(j->>'error_code',j->>'failure_code',j->>'last_error_code') ~ '^[a-z][a-z0-9_]{0,127}$' THEN coalesce(j->>'error_code',j->>'failure_code',j->>'last_error_code') ELSE NULL END,
  'retryAt',CASE WHEN greatest((j->>'next_retry_at')::timestamptz,(j->>'retry_after')::timestamptz,(j->>'available_at')::timestamptz)::timestamptz>now() THEN greatest((j->>'next_retry_at')::timestamptz,(j->>'retry_after')::timestamptz,(j->>'available_at')::timestamptz) ELSE NULL END,
  'attempts',coalesce((j->>'attempts')::int,(j->>'attempt')::int,(j->>'attempt_count')::int,0),'path',j->>'path'
 ) - CASE WHEN j->>'executor' IS NULL THEN 'executor' ELSE '_absent_field' END AS task FROM raw), normalized AS (
 SELECT CASE WHEN task->>'state' IN('waiting','retrying') AND block.value IS NOT NULL THEN task||jsonb_build_object('state',CASE WHEN block.value->>'code' IN('runtime_configuration_unavailable','runtime_image_unavailable','agent_auth_unavailable','agent_assignment_unavailable','fixture_evidence_missing') THEN 'blocked' WHEN block.value->>'code'='admission_paused' THEN 'paused' WHEN block.value->>'code'='retry_backoff' THEN 'retrying' ELSE task->>'state' END,'reason',block.value->>'code','retryAt',coalesce(nullif(task->'retryAt','null'::jsonb),block.value->'retryAt')) ELSE task END AS task FROM base_tasks
 LEFT JOIN LATERAL (SELECT value FROM jsonb_array_elements($10::jsonb) WHERE value->>'source'=task->>'source' AND (CASE WHEN value->>'executor' IS NOT NULL THEN value->>'executor'=task->>'executor' ELSE value->>'activity'=task->>'activity' END) LIMIT 1) block ON true
 ), scoped AS (
 SELECT task FROM normalized WHERE ($2::text IS NULL OR task->>'id'=$2)
 AND ($3::text IS NULL OR task->>'source'=$3) AND ($4::text IS NULL OR task->>'kind'=$4)
 AND ($5='' OR position(lower($5) in lower(concat(task->>'title',' ',task->>'id',' ',task->>'activity')))>0)
 AND ($2 IS NOT NULL OR task->>'state' NOT IN('succeeded','failed','interrupted','superseded','cancelled','progressed','deferred','skipped','expired','rolled_back') OR coalesce(task->>'completedAt',task->>'updatedAt')::timestamptz >= $6::timestamptz)
 ), filtered AS (SELECT task FROM scoped WHERE ($2 IS NOT NULL OR $7='all' OR ($7='active' AND task->>'state' NOT IN('succeeded','failed','interrupted','superseded','cancelled','progressed','deferred','skipped','expired','rolled_back'))
 OR ($7='history' AND task->>'state' IN('succeeded','failed','interrupted','superseded','cancelled','progressed','deferred','skipped','expired','rolled_back')) OR ($7='attention' AND task->>'state' IN('blocked','failed','interrupted'))
 OR ($7='running' AND task->>'state'='running') OR ($7='waiting' AND task->>'state' IN('waiting','retrying','paused')))), keyed AS (
 SELECT task,(CASE WHEN $7='history' THEN '0' WHEN task->>'state' IN('blocked','failed','interrupted') THEN '0' WHEN task->>'state'='running' THEN '1' WHEN task->>'state' IN('succeeded','superseded','cancelled','progressed','deferred','skipped','expired','rolled_back') THEN '3' ELSE '2' END)||':'||
 lpad((CASE WHEN $7='history' THEN 9999999999999-floor(extract(epoch from coalesce(task->>'completedAt',task->>'updatedAt')::timestamptz)*1000) ELSE floor(extract(epoch from (task->>'createdAt')::timestamptz)*1000) END)::text,13,'0')||':'||(task->>'id') AS key FROM filtered)
 SELECT (SELECT coalesce(jsonb_agg(task ORDER BY key COLLATE "C"),'[]'::jsonb) FROM (SELECT task,key FROM keyed WHERE key COLLATE "C">$8 ORDER BY key COLLATE "C" LIMIT $9) p) AS tasks,
 jsonb_build_object('total',count(*)${uncounted ? `+(${uncounted})` : ''},'running',count(*) FILTER(WHERE task->>'state'='running'),'waiting',count(*) FILTER(WHERE task->>'state' IN('waiting','retrying','paused')),'attention',count(*) FILTER(WHERE task->>'state' IN('blocked','failed','interrupted'))) AS counts FROM scoped`;
  const client = await pool.connect();
  try {
    await client.query("BEGIN READ ONLY");
    await client.query("SET LOCAL statement_timeout='3000ms'");
    const result = await client.query(sql, [
      source,
      query.id ?? null,
      null, // a source filter is answered above: none for another source, all for this one

      query.kind ?? null,
      query.q,
      query.since ?? new Date(Date.now() - 86400000).toISOString(),
      query.view,
      query.after,
      query.limit + 1,
      JSON.stringify(query.admissionBlocks),
    ]);
    const row = result.rows[0];
    // PostgreSQL timestamptz JSON uses a space separator; the wire always uses ISO timestamps.
    for (const task of row.tasks)
      for (const key of [
        "createdAt",
        "updatedAt",
        "startedAt",
        "completedAt",
        "heartbeatAt",
        "retryAt",
      ])
        if (task[key]) task[key] = new Date(task[key]).toISOString();
    return ActivityProviderPageSchema.parse({
      schemaVersion: "topomare.activity-provider.v1",
      source,
      observedAt: new Date().toISOString(),
      tasks: row.tasks.slice(0, query.limit),
      counts: row.counts,
      hasMore: row.tasks.length > query.limit,
    });
  } finally {
    try {
      await client.query("ROLLBACK");
    } finally {
      client.release();
    }
  }
}
