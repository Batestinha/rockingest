import assert from "node:assert/strict";
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { pathToFileURL } from "node:url";

// This hint never creates/claims work or exports data. All eligibility, model,
// human approval, lease and pressure checks still run in the owning workers.
const EMPTY = Object.freeze({ queued: 0, active: 0, blocked: 0, oldestQueuedAt: null, blockedReason: null, retryAt: null });
const mergeClasses = (left, right) => ({ queued: left.queued + right.queued, active: left.active + right.active,
  blocked: left.blocked + right.blocked,
  oldestQueuedAt: [left.oldestQueuedAt, right.oldestQueuedAt].filter(Boolean).sort((a,b)=>new Date(a)-new Date(b))[0] ?? null,
  blockedReason: left.blockedReason ?? right.blockedReason,
  retryAt: [left.retryAt, right.retryAt].filter(Boolean).sort((a,b)=>new Date(a)-new Date(b))[0] ?? null });

export async function pendingHeavyWork(database) {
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
  const job = (foreground, background) => ({ foreground, background, lastCompletedAt: null });
  const capture = async (foreground) => count(`SELECT id,created_at,
      COALESCE(status='processing' AND lease_expires_at>now(),false) AS active,NULL::timestamptz AS retry_at
    FROM web_source_checks WHERE trigger_kind ${foreground ? "IN('initial','manual')" : "='scheduled'"}
      AND (status IN('queued','processing') OR (status='failed' AND completed_at<now()-interval '24 hours'
        AND rockingest_automation_allowed() AND EXISTS(SELECT 1 FROM web_sources s WHERE s.id=web_source_id AND s.monitoring_status='active')
        AND NOT EXISTS(SELECT 1 FROM web_source_checks n WHERE n.web_source_id=web_source_checks.web_source_id
          AND (n.created_at,n.id)>(web_source_checks.created_at,web_source_checks.id))))
    ${foreground ? '' : `UNION ALL SELECT id,created_at,false,NULL::timestamptz FROM web_sources s
      WHERE monitoring_status='active' AND next_check_at<=now() AND NOT EXISTS(
        SELECT 1 FROM web_source_checks c WHERE c.web_source_id=s.id AND c.status IN('queued','processing'))
      UNION ALL SELECT id,created_at,COALESCE(state='running' AND lease_expires_at>now(),false),available_at
        FROM qr_capture_requests WHERE state IN('queued','running')
      UNION ALL SELECT p.id,p.created_at,false,f.last_at+interval '5 minutes' FROM source_pages p
        LEFT JOIN LATERAL(SELECT count(*) AS attempts,max(created_at) AS last_at FROM extraction_artifacts a
          WHERE a.source_page_id=p.id AND a.artifact_type='captured-html-print-locations-v1-failure'
            AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
            AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256') f ON true
        WHERE p.artifact->'webSnapshot'->'visualEvidence'->>'renderer'='captured-html-print-v1'
          AND p.artifact->'webSnapshot'->'visualEvidence'->'locations'->>'version' IS DISTINCT FROM 'captured-html-print-locations-v1'
          AND rockingest_automation_allowed() AND rockingest_cycle_allowed(p.ingestion_run_id) AND f.attempts<3
          AND NOT EXISTS(SELECT 1 FROM extraction_artifacts a WHERE a.source_page_id=p.id AND a.artifact_type='captured-html-print-locations-v1'
            AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
            AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256')`}`);
  const ingestion = async (foreground,web) => count(`SELECT r.id,r.created_at,
      COALESCE(r.status='processing' AND r.lease_expires_at>now(),false) AS active,NULL::timestamptz AS retry_at
      FROM ingestion_runs r JOIN source_documents d ON d.id=r.source_document_id
      WHERE (d.source_kind='web_snapshot')=$2 AND r.service_class=$1 AND (r.status IN('queued','processing') OR
        (r.status='failed' AND r.completed_at<=now()-interval '24 hours' AND rockingest_cycle_allowed(r.id)
          AND NOT EXISTS(SELECT 1 FROM ingestion_runs n WHERE n.source_document_id=r.source_document_id
            AND (n.created_at,n.id)>(r.created_at,r.id))))`,
      [foreground ? 'foreground' : 'background',web]);
  const preparation = async () => count(`SELECT id,created_at,
          COALESCE(state='running' AND rockingest_preparation_claim_live(lease_token,checkpoint,lease_expires_at),false) AS active,NULL::timestamptz AS retry_at
          FROM capture_preparation_jobs j WHERE (state IN('queued','running') OR (state='failed' AND
            (completed_at<now()-interval '24 hours' OR (error_code='pdf_invalid' AND
              checkpoint->>'syntaxRepairVersion' IS DISTINCT FROM 'pikepdf-visible-equivalence-v1') OR
              (error_code='pdf_unsupported_text_layer' AND checkpoint->>'textLayerValidationVersion'
                IS DISTINCT FROM 'admitted-positioned-sequence-v1') OR
              (error_code='preparation_tool_failed' AND checkpoint->>'failureDiagnosticsVersion'
                IS DISTINCT FROM 'bounded-offline-failure-v1'))))
            AND EXISTS(SELECT 1 FROM source_captures c WHERE c.id=j.capture_id AND c.state IN('queued','preparing','failed'))
            AND NOT EXISTS(SELECT 1 FROM capture_preparation_jobs newer WHERE newer.capture_id=j.capture_id
              AND (newer.attempt,newer.created_at,newer.id)>(j.attempt,j.created_at,j.id))`);
  const evidence = async (foreground) => count(foreground ? `SELECT id,created_at,state='running' AS active,
          NULL::timestamptz AS retry_at FROM ocr_retry_jobs WHERE state IN('queued','running')
        UNION ALL SELECT c.id,c.created_at,false,NULL::timestamptz FROM source_captures c WHERE deletion_state='pending'
          AND EXISTS(SELECT 1 FROM processing_generations g WHERE g.final_source_document_id=c.source_document_id
            AND g.state IN('final','needs_review') AND (SELECT count(*) FROM source_finalization_checkpoints f
              WHERE f.generation_id=g.id AND f.passed)=4)`
        : `SELECT id,created_at,state='running' AS active,NULL::timestamptz AS retry_at FROM evidence_computation_jobs WHERE state IN('queued','running')
        UNION ALL SELECT p.id,p.created_at,COALESCE(j.state='running' AND j.lease_expires_at>now(),false),j.available_at
          FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id JOIN source_documents d ON d.id=p.source_document_id
          LEFT JOIN source_page_presentation_jobs j ON j.source_page_id=p.id AND j.source_sha256=d.sha256 AND j.recipe_version='review-page-presentation-v1'
          WHERE p.image_storage_path IS NOT NULL AND p.width>0 AND p.height>0 AND r.status IN('queued','completed','processing')
            AND rockingest_automation_allowed() AND rockingest_cycle_allowed(r.id) AND (j.id IS NULL OR j.state IN('queued','running'))`);
  const codex = (extra = '') => `WITH run_readiness AS MATERIALIZED (
      SELECT id,rockingest_page_adjudications_complete(id) AS ready
      FROM ingestion_runs WHERE status='completed'
    ), due AS MATERIALIZED (
      SELECT * FROM codex_jobs WHERE workload=ANY($1::text[]) AND state IN('queued','running','rate_limited')
      UNION ALL SELECT DISTINCT ON(workload,resource_type,resource_id) j.* FROM codex_jobs j
        WHERE workload=ANY($1::text[]) AND workload IN('candidate_review','targeted_repair')
          AND state='failed' AND finished_at<=now()-interval '24 hours'
          AND NOT EXISTS(SELECT 1 FROM codex_jobs newer WHERE newer.workload=j.workload
            AND newer.resource_type=j.resource_type AND newer.resource_id=j.resource_id
            AND ((newer.created_at,newer.id)>(j.created_at,j.id) OR newer.state IN('queued','running','rate_limited')))
    ), resources AS MATERIALIZED (
      SELECT DISTINCT workload,resource_type,resource_id FROM due
    ), eligibility AS MATERIALIZED (
      SELECT *, (workload='runtime_review' OR
        (resource_type='training_campaign' AND EXISTS(SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id)
          AND NOT EXISTS(SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id
            AND NOT COALESCE((SELECT ready FROM run_readiness WHERE id=td.latest_ingestion_run_id),false))) OR
        COALESCE((SELECT ready FROM run_readiness WHERE id=CASE WHEN resource_type='ingestion_run' THEN resource_id
          WHEN resource_type='candidate' THEN(SELECT ingestion_run_id FROM candidate_entities WHERE id=resource_id) ELSE NULL END),false)) AS ready
      FROM resources codex_jobs
    ) SELECT d.id,d.created_at,d.state='running' AS active,GREATEST(d.available_at,d.next_retry_at) AS retry_at
      FROM due d JOIN eligibility e USING(workload,resource_type,resource_id) WHERE e.ready ${extra}`;
  const review = mergeClasses(await count(codex(`UNION ALL SELECT page_id,available_at,false,available_at FROM rockingest_review_recovery_candidates() r
      WHERE NOT EXISTS(SELECT 1 FROM codex_jobs j WHERE j.resource_id=r.page_id AND j.workload='runtime_review' AND j.state IN('queued','running','rate_limited'))`),
    [['runtime_review']], await readiness('runtime_review')), await count(`SELECT id,created_at,
      COALESCE(state='running' AND lease_expires_at>now(),false) AS active,next_retry_at AS retry_at
      FROM fact_correction_jobs WHERE state IN('queued','running')`, [], await readiness('fact_correction')));
  const topoGate = await readiness('topo_extraction');
  const topoVerify = await readiness('topo_verification');
  const topo = await count(`SELECT id,created_at,COALESCE(state='running' AND lease_expires_at>now(),false) AS active,next_retry_at AS retry_at
    FROM topo_record_jobs WHERE state IN('queued','running') OR (state='failed' AND error_code NOT IN('stale_topo_job','stale_topo_inventory','superseded_topo_recipe')
      AND rockingest_cycle_allowed(ingestion_run_id))`, [], topoGate.ready ? topoVerify : topoGate);
  const candidate = await count(codex(`UNION ALL SELECT r.id,r.created_at,false,NULL::timestamptz
    FROM ingestion_runs r WHERE r.status='completed'
      AND COALESCE((SELECT ready FROM run_readiness WHERE id=r.id),false)
      AND NOT EXISTS(SELECT 1 FROM ocr_retry_jobs retry JOIN ocr_adjudications a ON a.id=retry.adjudication_id
        WHERE a.ingestion_run_id=r.id AND retry.state IN('queued','running'))
      AND EXISTS(SELECT 1 FROM candidate_entities c WHERE c.ingestion_run_id=r.id
        AND (c.review_state='pending' OR (c.review_state='needs_more_context' AND c.entity_type='access_note'))
        AND NOT EXISTS(SELECT 1 FROM codex_candidate_decision_proposals p WHERE p.candidate_entity_id=c.id))
      AND NOT EXISTS(SELECT 1 FROM due j WHERE j.resource_id=r.id AND j.workload='candidate_review')
    UNION ALL SELECT c.id,c.created_at,false,NULL::timestamptz FROM training_campaigns c
      JOIN training_campaign_iterations i ON i.id=c.current_iteration_id
      JOIN training_campaign_metrics m ON m.campaign_id=c.id AND m.iteration_id=i.id
      WHERE c.status='running' AND c.auto_run_enabled AND i.status IN('awaiting_codex','failed','awaiting_parser_patch')
        AND jsonb_array_length(COALESCE(m.metrics_json->'blockers','[]'::jsonb))>0
        AND m.pages_total>0 AND m.pages_reviewed>=m.pages_total
        AND NOT EXISTS(SELECT 1 FROM unnest(ARRAY['reviewFailures','highFindings','mediumCriticalFindings',
          'unresolvedRuntimeFindingCount','runtimeMustReviewCandidateCount','qualityFailureCount',
          'routeTablePagesWithoutRoutes','unreviewedParserClaimCount','untrustedParserClaimCount']) key
          WHERE COALESCE((m.metrics_json->>key)::int,0)<>0)
        AND NOT EXISTS(SELECT 1 FROM candidate_entities candidate WHERE candidate.ingestion_run_id=m.ingestion_run_id
          AND (candidate.review_state='pending' OR (candidate.review_state='needs_more_context' AND candidate.entity_type='access_note')))
        AND NOT EXISTS(SELECT 1 FROM due j WHERE j.resource_id=c.id AND j.workload='candidate_review')`),
    [['candidate_review','targeted_repair']],await readiness('candidate_review'));
  const repairGate = await readiness('parser_repair');
  const repair = await count(`SELECT r.id,r.created_at,r.status<>'queued' AS active,NULL::timestamptz AS retry_at
    FROM auto_patch_runs r JOIN parser_gap_clusters c ON c.id=r.cluster_id
      WHERE r.status NOT IN('failed','cancelled','merged','rolled_back') AND c.fixture_readiness='ready'
    UNION ALL SELECT c.id,c.created_at,false,NULL::timestamptz FROM parser_gap_clusters c
      WHERE c.fixture_readiness='ready' AND (c.status='eligible' OR (c.status='superseded'
        AND c.eligibility_json->>'eligible'='true' AND EXISTS(
          SELECT 1 FROM parser_gap_evidence e
          JOIN deterministic_feedback_items d ON d.id=e.source_id AND e.source_kind='deterministic_feedback'
          JOIN llm_runtime_reviews rr ON rr.id=d.review_id
          JOIN training_campaign_metrics m ON m.ingestion_run_id=rr.ingestion_run_id AND m.status='awaiting_parser_patch'
          JOIN training_campaigns tc ON tc.id=m.campaign_id AND tc.current_iteration_id=m.iteration_id
          WHERE e.cluster_id=c.id AND rr.provider='codex-candidate-feedback' AND d.status IN('useful','implemented')
            AND tc.status='running' AND tc.auto_run_enabled)))
        AND NOT EXISTS(SELECT 1 FROM auto_patch_runs r WHERE r.cluster_id=c.id
          AND (r.status NOT IN('failed','cancelled','merged','rolled_back') OR
            (r.status='failed' AND r.fixture_evidence_digest=c.fixture_evidence_digest)))`,[],repairGate);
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
  return { 'rockingest-capture':job(await capture(true),await capture(false)),
    'rockingest-ingestion':job(await ingestion(true,false),await ingestion(false,false)),
    'rockingest-web-extraction':job(await ingestion(true,true),await ingestion(false,true)),
    'rockingest-preparation':job(await preparation(),{...EMPTY}),
    'rockingest-evidence':job(await evidence(true),await evidence(false)),
    'rockingest-runtime-review':job({...EMPTY},review), 'rockingest-topo-records':job({...EMPTY},topo),
    'rockingest-candidate-review':job({...EMPTY},candidate),'rockingest-automation':job({...EMPTY},repair),
    'rockingest-connection-check':job({...EMPTY},checks) };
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
