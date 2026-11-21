import type {Pool} from 'pg';
import type {ActivityQuery} from './activity-contract.js';
import {readSqlActivity} from './activity-sql.js';
import {ReusedReading} from './reusedReading.js';

/** What each kind of engine unit is doing, in the Hub's activities and in words people use. */
const KINDS:[string,string,string,string][]=[
  // kind, activity, stage shown, executor
  ['understand','content-review','Reading the guide','rockingest-runtime-review'],
  ['review_interpretation','content-review','Checking a reading','rockingest-runtime-review'],
  ['repair_interpretation','content-review','Correcting a reading','rockingest-runtime-review'],
  ['format_interpretation','content-review','Reformatting a reading','rockingest-runtime-review'],
  ['diagnose_interpretation','content-review','Diagnosing a reading','rockingest-runtime-review'],
  ['transcribe','content-review','Transcribing a page','rockingest-runtime-review'],
  ['plan_web','content-review','Planning a website reading','rockingest-runtime-review'],
  ['verify_web_plan','content-review','Checking a website plan','rockingest-runtime-review'],
  ['outline_web','content-review','Outlining a website','rockingest-runtime-review'],
  ['map_calibration','guide-processing','Placing a map page','rockingest-guide-processing'],
  ['topo_repair','guide-processing','Cleaning topo photos','rockingest-guide-processing'],
  ['render_document','guide-processing','Preparing the document','rockingest-guide-processing'],
  ['document_page','guide-processing','Preparing a page','rockingest-guide-processing'],
  ['locate','guide-processing','Finding page regions','rockingest-guide-processing'],
  ['image_regions','guide-processing','Finding photos on a page','rockingest-guide-processing'],
  ['parser_observe','automation','Parser self-check','rockingest-automation'],
  ['parser_verify_observation','automation','Parser self-check','rockingest-automation'],
  ['parser_components','automation','Parser self-check','rockingest-automation'],
  // Climb work: listed once admitted (see the WHERE below); never shown as a capture.
  ['climb_outline_read','guide-processing','Reading the places of the guide','rockingest-guide-processing'],
  ['climb_outline_verify','guide-processing','Checking the places of the guide','rockingest-guide-processing'],
  ['climb_inventory_read','guide-processing','Reading the climbs of a sector','rockingest-guide-processing'],
  ['climb_inventory_verify','guide-processing','Checking the climbs of a sector','rockingest-guide-processing'],
  ['climb_assess','guide-processing','Checking what the source says about a climb','rockingest-guide-processing'],
  ['climb_verify_absence','guide-processing','Checking that a climb detail is absent','rockingest-guide-processing'],
  ['climb_photo_check','guide-processing','Checking a climb photo','rockingest-guide-processing'],
  ['climb_topo_cleanup','guide-processing','Cleaning topo photos','rockingest-guide-processing'],
  ['climb_topo_verify','guide-processing','Cleaning topo photos','rockingest-guide-processing'],
  ['climb_access_assess','guide-processing','Reading an approach','rockingest-guide-processing'],
  ['climb_access_verify','guide-processing','Checking an approach','rockingest-guide-processing'],
  ['climb_approach_route','guide-processing','Routing an approach','rockingest-guide-processing'],
];
const kinds=`(VALUES ${KINDS.map(([kind,activity,stage,executor])=>`('${kind}','${activity}','${stage}','${executor}')`).join(',')}) AS k(kind,activity,stage,executor)`;
// One unit's row, built the same way whichever branch selects the unit.
const UNIT_ROW=`SELECT 'engine' AS kind,coalesce(k.activity,'web-captures') AS activity,
      jsonb_build_object('id',u.id,'title',s.display_name,'created_at',v.captured_at,
        'updated_at',coalesce(u.completed_at,running.created_at,to_timestamp(w.updated_at/1000.0),v.updated_at),
        'started_at',coalesce(running.created_at,to_timestamp(w.started_at_epoch_ms/1000.0)),'completed_at',u.completed_at,
        -- Running is a model call under way or an executing workflow: most interpretation units run
        -- without a DBOS workflow of their own, so the workflow alone showed them as queued.
        'state',CASE WHEN u.receipt IS NOT NULL THEN 'succeeded' WHEN running.id IS NOT NULL OR w.status='PENDING' THEN 'running'
          WHEN w.status='DELAYED' THEN 'rate_limited' WHEN w.status='ERROR' THEN 'failed' ELSE 'queued' END,
        'stage',coalesce(k.stage,'Capturing the source'),'attempts',u.attempt,'error_code',u.error_code,'available_at',u.retry_at,
        'executor',coalesce(k.executor,'rockingest-capture'),
        'path','/?view=source&source='||s.id) AS j
    FROM units u JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
    LEFT JOIN ${kinds} ON k.kind=u.kind
    LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
    LEFT JOIN LATERAL (SELECT a.id,a.created_at FROM agent_attempts a WHERE a.unit_id=u.id AND a.state='running'
      ORDER BY a.created_at DESC LIMIT 1) running ON u.receipt IS NULL`;

// An unfiltered read (no single task, source, kind or text) never builds JSON for a succeeded unit only to count it:
// ~24,700 such units on 2026-11-20, ~37,000 on 2026-11-21. A view that drops finished tasks lists none of them; the
// browsing views (all, history) list only the first $9 after the cursor (FIRST_SUCCEEDED), all built as before. The rest
// are counted by UNCOUNTED and added to the total, so every task listed and every count is unchanged (the total is over
// the window, not the view: every view must agree). A filtered read builds every unit, as before.
const UNFILTERED=`($2::text IS NULL AND $3::text IS NULL AND $4::text IS NULL AND $5='')`;
// The succeeded units the unit branch would emit: with a receipt (state succeeded), of a live source, in the window.
// A unit's workflow is read only when the unit has no completion time, by its key: joined for every unit, the planner
// hashed all of dbos.workflow_status (872k rows, 0.6 s of each Hub poll, b9's 13 full scans a minute, 2026-11-20 23:45).
const SUCCEEDED=`units u JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
    WHERE u.receipt IS NOT NULL AND s.retired_at IS NULL
      AND (u.completed_at>=$6::timestamptz OR (u.completed_at IS NULL AND coalesce(
        (SELECT to_timestamp(w.updated_at/1000.0) FROM dbos.workflow_status w WHERE w.workflow_uuid=u.workflow_id),
        v.updated_at)>=$6::timestamptz))`;
// A succeeded unit's listing key, from its columns: exactly the key readSqlActivity's keyed CTE builds from its task (and
// activityKey in activity-contract.ts). Rank 0 in history, else 3 (finished); then the 13-digit time: in history
// 9999999999999 less its completion (completedAt, else updatedAt: the unit's completion, its workflow's last update,
// its version's), else its creation (the version's capture); then its task id. Compared in the "C" collation, as there.
const SUCCEEDED_KEY=`((CASE WHEN $7='history' THEN '0' ELSE '3' END)||':'||lpad((CASE WHEN $7='history'
      THEN 9999999999999-floor(extract(epoch from coalesce(u.completed_at,
        (SELECT to_timestamp(w.updated_at/1000.0) FROM dbos.workflow_status w WHERE w.workflow_uuid=u.workflow_id),v.updated_at))*1000)
      ELSE floor(extract(epoch from v.captured_at)*1000) END)::text,13,'0')||':'||$1||':engine:'||u.id) COLLATE "C"`;
// The browsing views' first $9 succeeded units after the cursor: any succeeded task the page lists is among them, so the
// page and its hasMore are those of building every unit.
const FIRST_SUCCEEDED=`SELECT u.id FROM ${SUCCEEDED} AND ${UNFILTERED} AND $7 IN('all','history')
      AND ${SUCCEEDED_KEY}>$8 ORDER BY ${SUCCEEDED_KEY} LIMIT $9`;
// The succeeded units an unfiltered read counts but does not build: all of them, less those FIRST_SUCCEEDED built (in raw,
// the only engine tasks with state succeeded then). Read in readSqlActivity's statement, where raw is its first CTE.
const UNCOUNTED=`SELECT count(*)-(SELECT count(*) FROM raw WHERE ${UNFILTERED} AND raw.kind='engine' AND raw.j->>'state'='succeeded')
    FROM ${SUCCEEDED} AND ${UNFILTERED}`;

// One reading per pool and query, shared by every caller (the Hub's activity provider, /background-work, any poll): concurrent
// identical queries run the statement once, and a fulfilled reading is reused for ACTIVITY_REUSE_MS. Two callers ran it at the
// same second, each near the 3 s statement timeout on a saturated host: 9 timeouts in pairs, 2026-11-21 01:52-01:55.
export const ACTIVITY_REUSE_MS=15_000;
// The browsing views (history, all) build every finished task in the window, 1.6-2.0 s on 2026-11-21 against 0.1-0.5 s for the
// live views, and nobody reads them as live counters: their reading is kept, and their window bucketed, for 30 s. Never more
// than PLATFORM_STALE_MS: Platform's Hub drops a provider page whose observedAt is more than 45 s behind its own read and
// shows Rockingest as unavailable (hub-activity-service.ts), so a minute's reuse would blank the source a quarter of the time.
export const PLATFORM_STALE_MS=45_000;
export const BROWSE_REUSE_MS=30_000;
const BROWSE_VIEWS=new Set(['history','all']);
function reuseOf(query:ActivityQuery){return BROWSE_VIEWS.has(query.view)?BROWSE_REUSE_MS:ACTIVITY_REUSE_MS;}
// A failed reading (most often the 3 s statement timeout on a CPU-bound slice) is kept as long as a fulfilled one, so a
// failing view runs no more often than a healthy one. Kept for none, it ran again on every Hub poll: Platform catches the
// failure, caches its page showing Rockingest unavailable for 5 s, and asks again, so a timed-out view was re-run up to
// once per 5 s where a healthy one runs once per 15 or 30 s, adding statements to the pressure that timed it out
// (2026-11-21 14:40-14:56: 14 timeouts per 5 min after an engine restart). The window rolls on as usual, so it is read
// again in the next window at the latest.
const ACTIVITY_KEYS=64;
type ActivityPage=Awaited<ReturnType<typeof readSqlActivity>>;
const readings=new WeakMap<Pool,Map<string,ReusedReading<ActivityPage>>>();
// Platform's Hub fills `since` from its own clock to the millisecond (now − 24 h) on every read it sends, so the raw query
// never repeats. The window's start is floored to its view's reuse period (the same default, now − 24 h, standing in when there
// is none), and that floored start is both the key and what the statement runs with: a reused reading is exactly what a
// fresh read of its bucket returns, and the window is at most its reuse period (reuseOf) longer than asked.
function windowOf(query:ActivityQuery):ActivityQuery{
  const since=query.since?Date.parse(query.since):Date.now()-86_400_000;
  const reuse=reuseOf(query);
  return {...query,since:new Date(Math.floor(since/reuse)*reuse).toISOString()};
}

export function readEngineActivity(pool:Pool,query:ActivityQuery):Promise<ActivityPage>{
  let byQuery=readings.get(pool);
  if(!byQuery){byQuery=new Map();readings.set(pool,byQuery);}
  // This provider's own source as a filter is no filter (readSqlActivity): one reading for both.
  const own:ActivityQuery={...query};
  if(own.source==='climbing-ingest')delete own.source;
  const asked=windowOf(own);
  const key=JSON.stringify(asked);
  let reading=byQuery.get(key);
  if(!reading){
    if(byQuery.size>=ACTIVITY_KEYS){const oldest=byQuery.keys().next().value;if(oldest!==undefined)byQuery.delete(oldest);}
    reading=new ReusedReading<ActivityPage>(reuseOf(asked),Date.now,reuseOf(asked));
    byQuery.set(key,reading);
  }
  return reading.read(()=>readEngineActivityNow(pool,asked));
}

function readEngineActivityNow(pool:Pool,query:ActivityQuery){
  return readSqlActivity(pool,'climbing-ingest',`
    ${UNIT_ROW}
    WHERE s.retired_at IS NULL
      -- Succeeded units older than the window are dropped by the shared filter anyway ($2 = one task, $6 = since);
      -- skipping them here avoids building JSON for every unit ever run on each Hub poll.
      AND ($2::text IS NOT NULL OR u.receipt IS NULL
        OR coalesce(u.completed_at,to_timestamp(w.updated_at/1000.0),v.updated_at)>=$6::timestamptz)
      -- Same rule on units alone (completed_at decides when present), so it runs before the joins
      -- and the plan stays a small nested loop instead of a parallel hash over every unit.
      AND ($2::text IS NOT NULL OR u.receipt IS NULL OR u.completed_at IS NULL OR u.completed_at>=$6::timestamptz)
      -- Planned climb work that no scheduler has admitted is not running or queued for a worker:
      -- ~22,000 such units (2026-11-19) pushed every Hub poll past its 3 s statement timeout.
      AND ($2::text IS NOT NULL OR u.receipt IS NOT NULL OR u.workflow_id IS NOT NULL OR u.kind NOT LIKE 'climb\\_%')
      -- An unfiltered read counts its succeeded units (UNCOUNTED) and builds only those it may list, below.
      AND NOT (${UNFILTERED} AND u.receipt IS NOT NULL)
    UNION ALL
    -- The browsing views' first succeeded units after the cursor (FIRST_SUCCEEDED); none for any other read.
    ${UNIT_ROW}
    WHERE u.id IN (${FIRST_SUCCEEDED})
    UNION ALL
    -- Photo cleanup writes its unit only when a page is done; while it runs, its progress row shows it.
    SELECT 'topo-repair','guide-processing',jsonb_build_object('id','topo-repair:'||p.version_id||':'||p.page,
        'title',s.display_name,'created_at',p.started_at,'updated_at',p.updated_at,'started_at',p.started_at,
        'state',CASE WHEN p.updated_at<now()-interval '1 hour' THEN 'interrupted' ELSE 'running' END,
        'stage','Cleaning topo photos · page '||p.page||CASE WHEN p.steps>0 THEN ' · '||p.steps||' steps' ELSE '' END,
        'executor','rockingest-guide-processing','path','/?view=source&source='||s.id) AS j
    FROM topo_repair_progress p JOIN versions v ON v.id=p.version_id JOIN sources s ON s.id=v.source_id
    UNION ALL
    -- Facts on their way to RockDB: only the ones not delivered yet. Raw Facts no longer leave
    -- (climbs are delivered whole), so a 'reviewed' delivery is the record of an approval, not
    -- work under way: 1,469 of them showed as running here (2026-11-19).
    SELECT 'delivery','guide-processing',jsonb_build_object('id',d.id,'title',s.display_name,
        'state',CASE WHEN d.error_code IS NOT NULL THEN 'retrying' WHEN d.workflow_id IS NOT NULL THEN 'running' ELSE 'queued' END,
        'stage','Delivering reviewed facts to RockDB','attempts',d.attempt,'error_code',d.error_code,
        'executor','rockingest-delivery','path','/?view=source&source='||s.id) AS j
    FROM deliveries d JOIN versions v ON v.id=d.version_id JOIN sources s ON s.id=v.source_id
    WHERE d.state NOT IN ('delivered','revoked','reviewed')
    UNION ALL
    -- Climbs held until a person reviews their import proposal, one row per source, so a held
    -- delivery always shows why it waits. Read from climb_work alone: it predates proposals.
    -- Only climbs that review alone holds have a proposal to review; a climb that still waits on
    -- its own work also names the review it will need, and counting it announced 4 Cabo climbs
    -- with nothing to review (2026-11-19 23:18).
    SELECT 'climb-review','content-review',jsonb_build_object('id','climb-review:'||s.id,'title',s.display_name,
        'created_at',min(w.updated_at),'updated_at',max(w.updated_at),'state','awaiting_user',
        'stage',count(*)||CASE WHEN count(*)=1 THEN ' climb awaits review of its import proposal'
          ELSE ' climbs await review of their import proposals' END,
        'path','/?view=source&source='||s.id) AS j
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current JOIN sources s ON s.id=w.source_id
    WHERE s.retired_at IS NULL AND w.state='blocked' AND w.blocker::text LIKE '%"awaiting_human_review%'
      AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e(code) WHERE e.code NOT LIKE 'awaiting\\_human\\_review%')
    GROUP BY s.id,s.display_name
    UNION ALL
    -- Parser self-checks repairing a parser component (the many waiting for their turn are not listed one by one).
    SELECT 'parser','automation',jsonb_build_object('id',j.id,'title','Parser self-check · '||coalesce(j.component,'component'),
        'created_at',j.created_at,'updated_at',j.updated_at,'started_at',j.updated_at,
        'state',CASE WHEN j.lease_until IS NOT NULL AND j.lease_until<now() THEN 'interrupted' ELSE 'running' END,
        'stage','Repairing the parser','attempts',j.attempts,'error_code',j.error_code,'executor','rockingest-automation','path','/') AS j
    FROM parser_improvement_jobs j WHERE j.state='repairing'`,query,UNCOUNTED);
}
