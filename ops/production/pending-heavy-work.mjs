import assert from "node:assert/strict";
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { pathToFileURL } from "node:url";

// This hint never creates/claims work or exports data. All eligibility, model,
// human approval, lease and pressure checks still run in the owning workers.
export async function pendingHeavyWork(database) {
  const exists = async (sql, values = []) => (await database.query(`SELECT EXISTS (${sql}) AS pending`, values)).rows[0].pending;
  // Recovery attempts can share the same resource. Check its evidence once,
  // after filtering due attempts, so history cannot exhaust the hint budget.
  const codex = (workloads) => exists(`WITH due AS MATERIALIZED (
    SELECT DISTINCT resource_type,resource_id,
      workload NOT IN ('candidate_review','targeted_repair') AS review_exempt
    FROM codex_jobs WHERE workload = ANY($1::text[])
      AND (state = 'running' OR (state='failed' AND workload IN('candidate_review','targeted_repair','acceptance_criteria')
        AND finished_at<=now()-interval '24 hours') OR (available_at <= now()
        AND (state = 'queued' OR (state = 'rate_limited' AND next_retry_at <= now()))))
  ) SELECT 1 FROM due codex_jobs WHERE (review_exempt
      OR (resource_type='training_campaign'
        AND EXISTS(SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id)
        AND NOT EXISTS(SELECT 1 FROM training_campaign_documents td WHERE td.campaign_id=codex_jobs.resource_id
          AND NOT rockingest_page_adjudications_complete(td.latest_ingestion_run_id)))
      OR rockingest_page_adjudications_complete(CASE WHEN resource_type='ingestion_run' THEN resource_id
        WHEN resource_type='candidate' THEN(SELECT ingestion_run_id FROM candidate_entities WHERE id=codex_jobs.resource_id) ELSE NULL END))`, [workloads]);
  // Capture startup also retires no-longer-eligible checks. Hint their presence
  // without selecting a source or bypassing its monitoring/attempt policy.
  const captureClass = (foreground) => exists(`SELECT 1 FROM web_source_checks check_row
    WHERE (check_row.status = 'queued' OR (check_row.status = 'processing'
      AND (check_row.lease_expires_at IS NULL OR check_row.lease_expires_at <= now())))
      AND check_row.trigger_kind ${foreground ? "IN ('initial','manual')" : "= 'scheduled'"}`);
  const captureRecovery = (foreground) => exists(`SELECT 1 FROM web_source_checks check_row
    JOIN web_sources source ON source.id=check_row.web_source_id
    WHERE check_row.status='failed' AND check_row.completed_at<=now()-interval '24 hours'
      AND source.monitoring_status='active' AND rockingest_automation_allowed()
      AND check_row.trigger_kind ${foreground ? "IN ('initial','manual')" : "= 'scheduled'"}
      AND NOT EXISTS(SELECT 1 FROM web_source_checks newer WHERE newer.web_source_id=source.id
        AND ((newer.created_at,newer.id)>(check_row.created_at,check_row.id) OR newer.status IN('queued','processing')))`);
  const foregroundCapture = await captureClass(true) || await captureRecovery(true);
  const backgroundCapture = await captureClass(false)
    || await captureRecovery(false)
    || await exists(`SELECT 1 FROM web_sources source WHERE source.monitoring_status = 'active'
      AND source.next_check_at <= now() AND NOT EXISTS (SELECT 1 FROM web_source_checks existing
        WHERE existing.web_source_id = source.id AND existing.status IN ('queued','processing'))`)
    || await exists(`SELECT 1 FROM qr_capture_requests WHERE (state='queued' AND available_at<=now())
      OR (state='running' AND lease_expires_at<=now())`);
  // Worker startup recovers only expired or missing leases. Advertising a
  // still-leased run after interruption launches empty workers until expiry.
  const ingestionClass = (serviceClass) => exists(
    `SELECT 1 FROM ingestion_runs r WHERE r.service_class = $1
      AND (r.status = 'queued' OR (r.status = 'processing'
        AND (r.lease_expires_at IS NULL OR r.lease_expires_at <= now())) OR
        (r.status='failed' AND r.completed_at<=now()-interval '24 hours' AND rockingest_cycle_allowed(r.id)
          AND NOT EXISTS(SELECT 1 FROM ingestion_runs newer WHERE newer.source_document_id=r.source_document_id
            AND (newer.created_at,newer.id)>(r.created_at,r.id))))`,
    [serviceClass],
  );
  const foregroundIngestion = await exists("SELECT 1 FROM capture_preparation_jobs WHERE state='queued' OR (state='running' AND lease_expires_at<=now()) OR (state='failed' AND completed_at<=now()-interval '24 hours')")
    || await exists("SELECT 1 FROM source_captures WHERE deletion_state='pending'")
    || await exists("SELECT 1 FROM ocr_retry_jobs WHERE state IN ('queued','running')")
    || await ingestionClass("foreground");
  const backgroundIngestion = await ingestionClass("background")
    || await exists("SELECT 1 FROM ocr_retry_jobs WHERE state IN ('queued','running')")
    || await exists("SELECT 1 FROM evidence_computation_jobs WHERE state IN ('queued','running')")
    || await exists(`SELECT 1 FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id
      JOIN source_documents d ON d.id=p.source_document_id
      LEFT JOIN source_page_presentation_jobs j ON j.source_page_id=p.id AND j.source_sha256=d.sha256
        AND j.recipe_version='review-page-presentation-v1'
      WHERE p.image_storage_path IS NOT NULL AND p.width>0 AND p.height>0 AND r.status IN('completed','processing')
        AND rockingest_automation_allowed() AND rockingest_cycle_allowed(r.id)
        AND (j.id IS NULL OR (j.state='queued' AND j.available_at<=now()) OR (j.state='running' AND j.lease_expires_at<now()))`);
  const runtimeReview = await codex(["runtime_review"])
    || await exists(`SELECT 1 FROM fact_correction_jobs WHERE
      (state='queued' AND next_retry_at<=now()) OR (state='running' AND lease_expires_at<now())`)
    || await exists("SELECT 1 FROM rockingest_review_recovery_candidates() WHERE available_at<=now()");
  const topoRecords = await exists(`SELECT 1 FROM topo_record_jobs WHERE
    (state='queued' AND next_retry_at<=now()) OR
    (state='running' AND lease_expires_at<now()) OR (state='failed' AND next_retry_at<=now()
      AND error_code NOT IN('stale_topo_job','stale_topo_inventory') AND rockingest_cycle_allowed(ingestion_run_id))`);
  const candidateReview = await codex(["candidate_review", "targeted_repair"])
    || await exists(`SELECT 1 FROM candidate_entities candidate
      JOIN ingestion_runs run ON run.id = candidate.ingestion_run_id
      WHERE run.status = 'completed'
        AND NOT EXISTS (SELECT 1 FROM ocr_retry_jobs retry JOIN ocr_adjudications a ON a.id=retry.adjudication_id
          WHERE a.ingestion_run_id=run.id AND retry.state IN ('queued','running'))
        AND rockingest_page_adjudications_complete(run.id)
        AND (candidate.review_state = 'pending' OR (candidate.review_state = 'needs_more_context' AND candidate.entity_type = 'access_note'))
        AND NOT EXISTS (SELECT 1 FROM codex_candidate_decision_proposals proposal WHERE proposal.candidate_entity_id = candidate.id)
        AND NOT EXISTS (SELECT 1 FROM codex_jobs live_job WHERE live_job.workload = 'candidate_review'
          AND live_job.resource_type = 'ingestion_run' AND live_job.resource_id = candidate.ingestion_run_id
          AND live_job.state IN ('queued','running','rate_limited'))`)
    || await exists(`SELECT 1 FROM training_campaigns c
      JOIN training_campaign_iterations i ON i.id = c.current_iteration_id
      JOIN training_campaign_metrics m ON m.campaign_id = c.id AND m.iteration_id = i.id
      WHERE c.status = 'running' AND c.auto_run_enabled = true
        AND i.status IN ('awaiting_codex','failed','awaiting_parser_patch')
        AND jsonb_array_length(COALESCE(m.metrics_json->'blockers','[]'::jsonb)) > 0
        AND m.pages_total > 0 AND m.pages_reviewed >= m.pages_total
        AND COALESCE((m.metrics_json->>'reviewFailures')::int,0) = 0
        AND COALESCE((m.metrics_json->>'highFindings')::int,0) = 0
        AND COALESCE((m.metrics_json->>'mediumCriticalFindings')::int,0) = 0
        AND COALESCE((m.metrics_json->>'unresolvedRuntimeFindingCount')::int,0) = 0
        AND COALESCE((m.metrics_json->>'runtimeMustReviewCandidateCount')::int,0) = 0
        AND COALESCE((m.metrics_json->>'qualityFailureCount')::int,0) = 0
        AND COALESCE((m.metrics_json->>'routeTablePagesWithoutRoutes')::int,0) = 0
        AND COALESCE((m.metrics_json->>'unreviewedParserClaimCount')::int,0) = 0
        AND COALESCE((m.metrics_json->>'untrustedParserClaimCount')::int,0) = 0
        AND NOT EXISTS (SELECT 1 FROM candidate_entities candidate WHERE candidate.ingestion_run_id = m.ingestion_run_id
          AND (candidate.review_state = 'pending' OR (candidate.review_state = 'needs_more_context' AND candidate.entity_type = 'access_note')))
        AND NOT EXISTS (SELECT 1 FROM codex_jobs live_job WHERE live_job.workload = 'candidate_review'
          AND live_job.resource_type = 'training_campaign' AND live_job.resource_id = c.id
          AND live_job.state IN ('queued','running','rate_limited'))`);
  const automation = await codex(["parser_patch"])
    || await exists(`SELECT 1 FROM auto_patch_runs r JOIN parser_gap_clusters c ON c.id=r.cluster_id
      WHERE r.status='failed' AND r.updated_at<now()-interval '24 hours'
        AND c.status IN('blocked','eligible','patching') AND c.eligibility_json->>'eligible'='true'`)
    || await exists(`SELECT 1 FROM auto_patch_runs WHERE status IN
      ('queued','claimed','fixtures_generated','verifying','patch_required','patched','verified','pr_opened','auto_merge_queued','rollback_queued')`)
    || await exists(`SELECT 1 FROM parser_gap_clusters cluster WHERE
      (cluster.status = 'eligible' OR (cluster.status = 'superseded' AND cluster.eligibility_json->>'eligible' = 'true'
        AND EXISTS (SELECT 1 FROM parser_gap_evidence e
          JOIN deterministic_feedback_items d ON d.id = e.source_id AND e.source_kind = 'deterministic_feedback'
          JOIN llm_runtime_reviews rr ON rr.id = d.review_id
          JOIN training_campaign_metrics m ON m.ingestion_run_id = rr.ingestion_run_id AND m.status = 'awaiting_parser_patch'
          JOIN training_campaigns tc ON tc.id = m.campaign_id AND tc.current_iteration_id = m.iteration_id
          WHERE e.cluster_id = cluster.id AND rr.provider = 'codex-candidate-feedback'
            AND d.status IN ('useful','implemented') AND tc.status = 'running' AND tc.auto_run_enabled IS TRUE)))
      AND NOT EXISTS (SELECT 1 FROM auto_patch_runs run WHERE run.cluster_id = cluster.id
        AND run.status IN ('queued','claimed','fixtures_generated','verifying','patch_required','patched','verified','pr_opened','auto_merge_queued','rollback_queued'))`);
  const workClass = (queued) => ({ queued: queued ? 1 : 0, active: 0, oldestQueuedAt: null });
  const job = (foreground, background) => ({ foreground: workClass(foreground),
    background: workClass(background), lastCompletedAt: null });
  return { "rockingest-capture": job(foregroundCapture, backgroundCapture),
    "rockingest-ingestion": job(foregroundIngestion, backgroundIngestion),
    "rockingest-runtime-review": job(false, runtimeReview),
    "rockingest-topo-records": job(false, topoRecords),
    "rockingest-candidate-review": job(false, candidateReview),
    "rockingest-automation": job(false, automation) };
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
    console.log(JSON.stringify({ schemaVersion: "topomare.pending-work.v2", app: "rockingest", jobs }));
  } finally {
    await database.query("ROLLBACK").catch(() => {});
    await database.end();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => { console.error("RockIngest pending-work probe failed"); process.exitCode = 1; });
}
