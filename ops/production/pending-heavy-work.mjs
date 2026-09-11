import assert from "node:assert/strict";
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { pathToFileURL } from "node:url";

// This hint never creates/claims work or exports data. All eligibility, model,
// human approval, lease and pressure checks still run in the owning workers.
export async function pendingHeavyWork(database) {
  const exists = async (sql, values = []) => (await database.query(`SELECT EXISTS (${sql}) AS pending`, values)).rows[0].pending;
  const codex = (workloads) => exists(`SELECT 1 FROM codex_jobs WHERE workload = ANY($1::text[])
    AND (state = 'running' OR (available_at <= now()
      AND (state = 'queued' OR (state = 'rate_limited' AND next_retry_at <= now()))))`, [workloads]);
  const capture = await exists(`SELECT 1 FROM web_source_checks check_row
    JOIN web_sources source ON source.id = check_row.web_source_id
    WHERE (check_row.status = 'queued' OR (check_row.status = 'processing'
      AND (check_row.lease_expires_at IS NULL OR check_row.lease_expires_at <= now()) AND check_row.attempt_count < 3))
      AND source.monitoring_status <> 'archived'
      AND (source.monitoring_status = 'active' OR check_row.trigger_kind = 'manual')`)
    || await exists(`SELECT 1 FROM web_sources source WHERE source.monitoring_status = 'active'
      AND source.next_check_at <= now() AND NOT EXISTS (SELECT 1 FROM web_source_checks existing
        WHERE existing.web_source_id = source.id AND existing.status IN ('queued','processing'))`);
  // The host calls this only after its global live-job fence. Recovery stays
  // in worker startup; a stranded last item must still cause that startup.
  const ingestion = await exists("SELECT 1 FROM ingestion_runs WHERE status IN ('queued','processing')");
  const runtimeReview = await codex(["runtime_review"]);
  const candidateReview = await codex(["candidate_review", "targeted_repair"])
    || await exists(`SELECT 1 FROM candidate_entities candidate
      JOIN ingestion_runs run ON run.id = candidate.ingestion_run_id
      WHERE run.status = 'completed'
        AND (candidate.review_state = 'pending' OR (candidate.review_state = 'needs_more_context' AND candidate.entity_type = 'access_note'))
        AND NOT EXISTS (SELECT 1 FROM codex_candidate_decision_proposals proposal WHERE proposal.candidate_entity_id = candidate.id)
        AND NOT EXISTS (SELECT 1 FROM codex_jobs live_job WHERE live_job.workload = 'candidate_review'
          AND live_job.resource_type = 'ingestion_run' AND live_job.resource_id = candidate.ingestion_run_id
          AND live_job.state IN ('queued','running','rate_limited'))`);
  const automation = await codex(["parser_patch"])
    || await exists(`SELECT 1 FROM auto_patch_runs WHERE status IN
      ('queued','claimed','fixtures_generated','verifying','patch_required','patched','verified','pr_opened','auto_merge_queued','rollback_queued')`)
    || await exists(`SELECT 1 FROM parser_gap_clusters cluster WHERE cluster.status = 'eligible'
      AND NOT EXISTS (SELECT 1 FROM auto_patch_runs run WHERE run.cluster_id = cluster.id
        AND run.status IN ('queued','claimed','fixtures_generated','verifying','patch_required','patched','verified','pr_opened','auto_merge_queued','rollback_queued'))`);
  return { "rockingest-capture": capture, "rockingest-ingestion": ingestion,
    "rockingest-runtime-review": runtimeReview, "rockingest-candidate-review": candidateReview,
    "rockingest-automation": automation };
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
    const jobs = await pendingHeavyWork(database);
    console.log(JSON.stringify({ schemaVersion: "topomare.pending-heavy-work.v1", app: "rockingest", jobs }));
  } finally {
    await database.query("ROLLBACK").catch(() => {});
    await database.end();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => { console.error("RockIngest pending-work probe failed"); process.exitCode = 1; });
}
