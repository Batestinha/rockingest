import type {Pool} from 'pg';
import type {ActivityQuery} from './activity-contract.js';
import {readSqlActivity} from './activity-sql.js';

export function readEngineActivity(pool:Pool,query:ActivityQuery){
  return readSqlActivity(pool,'climbing-ingest',`
    SELECT 'engine' AS kind,
      CASE WHEN u.kind IN ('extract','correct') THEN 'content-review' ELSE 'web-captures' END AS activity,
      jsonb_build_object('id',u.id,'title',s.display_name,'created_at',v.captured_at,
        'updated_at',coalesce(u.completed_at,to_timestamp(w.updated_at/1000.0),v.updated_at),
        'started_at',to_timestamp(w.started_at_epoch_ms/1000.0),'completed_at',u.completed_at,
        'state',CASE WHEN u.receipt IS NOT NULL THEN 'succeeded' WHEN w.status='PENDING' THEN 'running'
          WHEN w.status='DELAYED' THEN 'rate_limited' WHEN w.status='ERROR' THEN 'failed' ELSE 'queued' END,
        'stage',u.kind,'attempts',u.attempt,'error_code',u.error_code,'available_at',u.retry_at,
        'executor',CASE WHEN u.kind IN ('extract','correct') THEN 'rockingest-runtime-review' ELSE 'rockingest-capture' END,
        'path','/?view=source&source='||s.id) AS j
    FROM units u JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
    LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id WHERE s.retired_at IS NULL
      -- Succeeded units older than the window are dropped by the shared filter anyway ($2 = one task, $6 = since);
      -- skipping them here avoids building JSON for every unit ever run on each Hub poll.
      AND ($2::text IS NOT NULL OR u.receipt IS NULL
        OR coalesce(u.completed_at,to_timestamp(w.updated_at/1000.0),v.updated_at)>=$6::timestamptz)
      -- Same rule on units alone (completed_at decides when present), so it runs before the joins
      -- and the plan stays a small nested loop instead of a parallel hash over every unit.
      AND ($2::text IS NOT NULL OR u.receipt IS NULL OR u.completed_at IS NULL OR u.completed_at>=$6::timestamptz)`,query);
}
