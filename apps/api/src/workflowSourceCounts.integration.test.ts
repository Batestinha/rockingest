import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import test from "node:test";
import pg from "pg";
import Fastify from "fastify";
import { catalogPublicationInternals } from "./catalogPublication.js";
import { listCodexCandidateDecisionProposals } from "./codexCandidateDecisions.js";

const databaseUrl = process.env.RECONCILIATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;
const sha256 = (value: string) => createHash("sha256").update(value).digest("hex");

/** Read the exact reviewed SQL without executing a second server/module version.
 * The override supports qualification of another checkout; the report binds its bytes. */
async function workflowSource() {
  const path = process.env.WORKSPACE_WORKFLOW_SQL_SOURCE ?? new URL("../src/routes/workspaceData.ts", import.meta.url);
  const source = await readFile(path, "utf8"); const sql = /const workflowSql = `([\s\S]*?)`;/u.exec(source)?.[1];
  assert.ok(sql, "The source must expose one literal workflowSql"); assert.ok(!sql.includes("${"), "Do not evaluate interpolated source text");
  return { sql, sourceSha256: sha256(source), sqlSha256: sha256(sql) };
}
// Version-list fixtures end processing explicitly; they do not manufacture a
// successful automatic-ingestion receipt merely to create historical snapshots.
async function endWebFixture(client:pg.PoolClient,sourceId:string){
  await client.query(`SELECT rockingest_workflow('supersede',jsonb_build_object('runId',id,
    'reason','isolated_version_fixture')) FROM workflow_runs
    WHERE subject_kind='web_source' AND subject_id=$1 AND state IN('active','suspended')`,[sourceId]);
}
async function document(client: pg.PoolClient, kind = "file_upload") {
  const id = randomUUID();
  await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,source_kind,status)
    VALUES($1,'bounded-workflow-fixture.pdf','application/pdf',$2,'/isolated/workflow.pdf',$3,'processed')`, [id, sha256(id), kind]);
  return id;
}
async function run(client: pg.PoolClient, documentId: string, createdAt: string, pageCount: number, candidateCount: number) {
  const id = randomUUID();
  await client.query("INSERT INTO ingestion_runs(id,source_document_id,status,created_at,completed_at) VALUES($1,$2,'completed',$3,$3)", [id, documentId, createdAt]);
  const pages = (await client.query(`INSERT INTO source_pages(source_document_id,ingestion_run_id,page_number,text_content)
    SELECT $1,$2,n,'Workflow area evidence' FROM generate_series(1,$3::int) n RETURNING id`, [documentId, id, pageCount])).rows.map((row) => String(row.id));
  const candidates = (await client.query(`INSERT INTO candidate_entities(source_document_id,ingestion_run_id,source_page_id,entity_type,raw_payload,source_citations,review_state)
    SELECT $1::uuid,$2::uuid,$3::uuid,'area',jsonb_build_object('entityType','area','name',jsonb_build_object('value','Workflow area '||n)),
      jsonb_build_array(jsonb_build_object('sourceDocumentId',$1::uuid::text,'sourcePageId',$3::uuid::text,'pageNumber',1)),'approved'
    FROM generate_series(1,$4::int) n RETURNING id`, [documentId, id, pages[0], candidateCount])).rows.map((row) => String(row.id));
  return { id, pages, candidates };
}
async function proposals(client: pg.PoolClient, candidates: string[], reviewerId: string, status: "proposed" | "applied") {
  if (status === "proposed") {
    await client.query(`INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,proposed_decision_json,rationale)
      SELECT id,'proposed','approved','approved','{}','Pending bounded fixture review' FROM unnest($1::uuid[]) id`, [candidates]);
    return [];
  }
  return (await client.query(`WITH decisions AS(INSERT INTO review_decisions(candidate_entity_id,reviewer_id,decision,notes)
      SELECT id,$2,'approved','Reviewed bounded workflow fixture' FROM unnest($1::uuid[]) id RETURNING id,candidate_entity_id)
    INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,proposed_decision_json,rationale,
      checked_citations,risk_class,final_reviewer_id,final_decision_id,finalized_at)
    SELECT candidate_entity_id,'applied','approved','approved',jsonb_build_object('candidateId',candidate_entity_id,'decision','approved'),
      'Reviewed bounded workflow fixture',true,'low',$2,id,now() FROM decisions RETURNING id`, [candidates, reviewerId])).rows.map((row) => String(row.id));
}
async function seal(client: pg.PoolClient, proposalId: string, reviewerId: string, submittedAt?: string) {
  const publication = await catalogPublicationInternals.buildPublication(client, proposalId, { selection: { visibility: "MEMBERS" } }, reviewerId);
  const snapshot = await catalogPublicationInternals.sealSnapshot(client, publication, reviewerId);
  if (submittedAt) await client.query(`INSERT INTO catalog_proposal_submission_receipts(snapshot_id,central_proposal_id,central_state,central_payload_sha256,central_created,submitted_at)
    SELECT id,$2,'SUBMITTED',envelope_sha256,true,$3 FROM catalog_proposal_snapshots WHERE id=$1`, [snapshot.snapshotId, randomUUID(), submittedAt]);
}
async function jobs(client: pg.PoolClient, resourceType: string, ids: string[], state: string) {
  await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,state,started_at,finished_at,next_retry_at)
    SELECT 'runtime_review',$1,id,$3,CASE WHEN $3='running' THEN now() END,
      CASE WHEN $3 IN('succeeded','failed','cancelled') THEN now() END,CASE WHEN $3='rate_limited' THEN now()+interval '1 minute' END
    FROM unnest($2::uuid[]) id`, [resourceType, ids, state]);
}

databaseTest("a stamped proposal can be reopened by ID without leaking proposals from another source", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const client = await pool.connect();
  try {
    await client.query("BEGIN");
    const first = await document(client); const second = await document(client); const reviewerId = randomUUID();
    await client.query("INSERT INTO reviewers(id,display_name) VALUES($1,'Workflow reviewer')", [reviewerId]);
    const firstRun = await run(client, first, "2026-01-01T00:00:00Z", 1, 1);
    const secondRun = await run(client, second, "2026-01-01T00:00:00Z", 1, 1);
    const [proposalId] = await proposals(client, firstRun.candidates, reviewerId, "applied");
    await proposals(client, secondRun.candidates, reviewerId, "applied");
    const reopened = await listCodexCandidateDecisionProposals(client, { status: "applied", q: proposalId, sourceDocumentId: first });
    assert.equal((reopened.proposals as Array<{ id: string }>)[0]?.id, proposalId);
    const scoped = await listCodexCandidateDecisionProposals(client, { status: "all", sourceDocumentId: first });
    assert.deepEqual((scoped.proposals as Array<{ id: string }>).map((proposal) => proposal.id), [proposalId]);
    assert.equal((scoped.pagination as { total: number }).total, 1);
    const wrongSource = await listCodexCandidateDecisionProposals(client, { status: "all", q: proposalId, sourceDocumentId: second });
    assert.deepEqual(wrongSource.proposals, []);
    await assert.rejects(listCodexCandidateDecisionProposals(client, { sourceDocumentId: "invalid" }));
    await client.query("UPDATE codex_candidate_decision_proposals SET applied_decision='rejected' WHERE id=$1", [proposalId]);
    const { sql } = await workflowSource();
    const counts = (await client.query(`${sql} WHERE source.source_id=$1::uuid`, [first])).rows[0];
    assert.equal(counts.finalStampedCount, 1);
    assert.equal(counts.publishableFinalStampedCount, 0);
  } finally { await client.query("ROLLBACK"); client.release(); await pool.end(); }
});

databaseTest("a source journey returns one exact source and accurate pagination even after other sources are added", async () => {
  const { registerWorkspaceDataRoutes } = await import("./routes/workspaceData.js");
  const { pool: workspacePool } = await import("./db.js");
  const client = await workspacePool.connect(); const app = Fastify();
  try {
    // This database is disposable; committed fixtures are visible to the route's pool.
    const first = await document(client); await document(client);
    await registerWorkspaceDataRoutes(app);
    const response = await app.inject(`/api/internal/workspace/workflow-status?sourceId=${first}&limit=20`);
    assert.equal(response.statusCode, 200);
    assert.deepEqual(response.json().sources.map((source: { sourceId: string }) => source.sourceId), [first]);
    assert.equal(response.json().pagination.total, 1);
    const absent = await app.inject(`/api/internal/workspace/workflow-status?sourceId=${randomUUID()}`);
    assert.deepEqual(absent.json().sources, []);
    assert.equal(absent.json().pagination.total, 0);
    const invalid = await app.inject("/api/internal/workspace/workflow-status?sourceId=invalid");
    assert.ok(invalid.statusCode >= 400);
    const unrelated = await app.inject(`/api/internal/workspace/workflow-status?sourceId=${first}&documentId=${randomUUID()}`);
    assert.deepEqual(unrelated.json().sources, []);
    const webSourceId = randomUUID();
    await client.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Pinned snapshot fixture',$2,$2)", [webSourceId, `https://example.test/${webSourceId}`]);
    const snapshots = [await document(client, "web_snapshot"), await document(client, "web_snapshot")];
    for (const [index, doc] of snapshots.entries()) {
      await run(client, doc, "2026-01-01T00:00:00Z", index + 1, index + 1);
      await endWebFixture(client,webSourceId);
      const check = (await client.query("INSERT INTO web_source_checks(web_source_id,trigger_kind,status) VALUES($1,'manual','completed') RETURNING id", [webSourceId])).rows[0].id;
      await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,source_document_id,status,manifest_sha256,manifest_storage_path,captured_at)
        VALUES($1,$2,$3,'completed',$4,'/isolated/snapshot.json',$5)`, [webSourceId, check, doc, sha256(doc), `2026-01-0${index + 1}T00:00:00Z`]);
    }
    const pinned = await app.inject(`/api/internal/workspace/workflow-status?sourceId=${webSourceId}&documentId=${snapshots[0]}`);
    assert.equal(pinned.statusCode, 200);
    assert.equal(pinned.json().pagination.total, 1);
    assert.equal(pinned.json().sources[0].documentId, snapshots[0]);
    assert.equal(pinned.json().sources[0].latestDocumentId, snapshots[1]);
    assert.equal(pinned.json().sources[0].counts.pages, 1);
    const foreignSnapshot = await app.inject(`/api/internal/workspace/workflow-status?sourceId=${webSourceId}&documentId=${first}`);
    assert.deepEqual(foreignSnapshot.json().sources, []);
  } finally { client.release(); await app.close(); await workspacePool.end(); }
});

databaseTest("workflow SQL counts only the latest run and sealed receipts across 1200 candidates and 120 pages within a bounded query", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const client = await pool.connect();
  try {
    const query = await workflowSource(); await client.query("BEGIN"); await client.query("SET LOCAL statement_timeout='5s'");
    const documentId = await document(client); const reviewerId = randomUUID();
    await client.query("INSERT INTO reviewers(id,display_name) VALUES($1,'Bounded workflow reviewer')", [reviewerId]);
    const previous = await run(client, documentId, "2025-01-01T00:00:00Z", 40, 600);
    const current = await run(client, documentId, "2026-01-01T00:00:00Z", 120, 1200);
    await proposals(client, previous.candidates, reviewerId, "proposed");
    const oldApproved = await proposals(client, previous.candidates.slice(0, 200), reviewerId, "applied");
    await proposals(client, current.candidates, reviewerId, "proposed");
    await proposals(client, current.candidates.slice(0, 50), reviewerId, "proposed");
    const approved = await proposals(client, current.candidates.slice(0, 600), reviewerId, "applied");
    await seal(client, oldApproved[0]!, reviewerId, "2040-01-01T00:00:00Z");
    await seal(client, approved[0]!, reviewerId, "2030-01-01T00:00:00Z");
    await seal(client, approved[1]!, reviewerId, "2030-01-02T00:00:00Z");
    await seal(client, approved[2]!, reviewerId);
    await jobs(client, "source_page", previous.pages, "queued");
    await jobs(client, "candidate", previous.candidates.slice(0, 4), "failed");
    await jobs(client, "ingestion_run", [previous.id], "running");
    await jobs(client, "source_page", current.pages.slice(0, 8), "queued");
    await jobs(client, "source_page", current.pages.slice(8, 11), "running");
    await jobs(client, "candidate", current.candidates.slice(0, 4), "rate_limited");
    await jobs(client, "candidate", current.candidates.slice(4, 6), "failed");
    await jobs(client, "ingestion_run", [current.id], "succeeded");
    const sql = `${query.sql} WHERE source.source_id=$1::uuid`;
    const startedAt = performance.now(); const result = await client.query(sql, [documentId]); const elapsedMs = performance.now() - startedAt;
    assert.equal(result.rowCount, 1); const row = result.rows[0];
    for (const [field, expected] of Object.entries({ pageCount: 120, candidateCount: 1200, awaitingFinalStampCount: 1250, finalStampedCount: 600,
      submissionCount: 2, codexQueuedCount: 8, codexRunningCount: 3, codexRateLimitedCount: 4, codexFailedCount: 2, codexSucceededCount: 0 })) assert.equal(row[field], expected, field);
    assert.equal(row.runStatus, "completed"); assert.equal(row.lastActivityAt.toISOString(), "2030-01-02T00:00:00.000Z");
    const explain = (await client.query(`EXPLAIN(ANALYZE,FORMAT JSON) ${sql}`, [documentId])).rows[0]["QUERY PLAN"][0];
    assert.ok(elapsedMs < 5000); assert.ok(explain["Execution Time"] < 5000);
    // A newly queued run resets latest-run counts; older success cannot make it look complete.
    await client.query("INSERT INTO ingestion_runs(source_document_id,status,created_at) VALUES($1,'queued','2027-01-01T00:00:00Z')", [documentId]);
    const waiting = (await client.query(sql, [documentId])).rows[0];
    assert.equal(waiting.runStatus, "queued");
    for (const field of ["pageCount", "candidateCount", "awaitingFinalStampCount", "finalStampedCount", "submissionCount", "codexQueuedCount", "codexRunningCount", "codexRateLimitedCount", "codexFailedCount", "codexSucceededCount"]) assert.equal(waiting[field], 0, field);
    const report = { schemaVersion: "rockingest-workflow-sql-qualification.v1", sourceSha256: query.sourceSha256, sqlSha256: query.sqlSha256,
      elapsedMs, postgresExecutionMs: explain["Execution Time"], currentCandidates: 1200, currentPages: 120, priorCandidates: 600, priorPages: 40,
      exactCounts: row, newQueuedRunCounts: waiting };
    if (process.env.WORKSPACE_WORKFLOW_TEST_REPORT) await writeFile(process.env.WORKSPACE_WORKFLOW_TEST_REPORT, JSON.stringify(report, null, 2));
    process.stdout.write(`Workflow SQL ${query.sqlSha256}: ${elapsedMs.toFixed(1)} ms wall, ${Number(explain["Execution Time"]).toFixed(1)} ms PostgreSQL\n`);
  } finally { await client.query("ROLLBACK"); client.release(); await pool.end(); }
});

databaseTest("workflow SQL selects one latest web snapshot/check and excludes archived monitors", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const client = await pool.connect();
  try {
    const { sql } = await workflowSource(); await client.query("BEGIN"); await client.query("SET LOCAL statement_timeout='5s'");
    const webSourceId = randomUUID(); const url = `https://example.test/${webSourceId}`;
    await client.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Monitored fixture',$2,$2)", [webSourceId, url]);
    let latestDocument = "";
    for (let index = 0; index < 2; index++) {
      const id = await document(client, "web_snapshot"); latestDocument = id;
      await run(client, id, "2026-01-01T00:00:00Z", index + 1, (index + 1) * 3);
      await endWebFixture(client,webSourceId);
      const check = (await client.query("INSERT INTO web_source_checks(web_source_id,trigger_kind,status,requested_at) VALUES($1,'manual','completed',$2) RETURNING id",
        [webSourceId, `2026-01-0${index + 1}T00:00:00Z`])).rows[0].id;
      await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,source_document_id,status,manifest_sha256,manifest_storage_path,captured_at)
        VALUES($1,$2,$3,'completed',$4,'/isolated/manifest.json',$5)`, [webSourceId, check, id, sha256(id), `2026-01-0${index + 1}T00:00:00Z`]);
    }
    await endWebFixture(client,webSourceId);
    await client.query("INSERT INTO web_source_checks(web_source_id,trigger_kind,status,requested_at) VALUES($1,'manual','failed','2026-01-03T00:00:00Z')", [webSourceId]);
    const result = await client.query(`${sql} WHERE source.source_id=$1::uuid`, [webSourceId]);
    assert.equal(result.rowCount, 1); assert.equal(result.rows[0].documentId, latestDocument); assert.equal(result.rows[0].checkStatus, "failed");
    assert.equal(result.rows[0].pageCount, 2); assert.equal(result.rows[0].candidateCount, 6);
    await endWebFixture(client,webSourceId);
    const unchangedCheck = (await client.query("INSERT INTO web_source_checks(web_source_id,trigger_kind,status,requested_at) VALUES($1,'manual','completed','2026-01-04T00:00:00Z') RETURNING id", [webSourceId])).rows[0].id;
    await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,status,manifest_sha256,manifest_storage_path,captured_at)
      VALUES($1,$2,'completed',$3,'/isolated/unchanged.json','2026-01-04T00:00:00Z')`, [webSourceId, unchangedCheck, sha256(unchangedCheck)]);
    const unchanged = (await client.query(`${sql} WHERE source.source_id=$1::uuid`, [webSourceId])).rows[0];
    assert.equal(unchanged.documentId, latestDocument, "an unchanged observation retains the latest reviewable snapshot");
    assert.equal(unchanged.pageCount, 2);
    await client.query("UPDATE web_sources SET monitoring_status='archived' WHERE id=$1", [webSourceId]);
    assert.equal((await client.query(`${sql} WHERE source.source_id=$1::uuid`, [webSourceId])).rowCount, 0);
  } finally { await client.query("ROLLBACK"); client.release(); await pool.end(); }
});

databaseTest("a monitored source retains stamped proposal links across newer snapshots without exposing another source", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const client = await pool.connect();
  try {
    await client.query("BEGIN");
    const sourceId = randomUUID(); const reviewerId = randomUUID();
    await client.query("INSERT INTO reviewers(id,display_name) VALUES($1,'Snapshot reviewer')", [reviewerId]);
    await client.query("INSERT INTO web_sources(id,display_name,start_url,normalized_url) VALUES($1,'Snapshot fixture',$2,$2)", [sourceId, `https://example.test/${sourceId}`]);
    const oldDocument = await document(client, "web_snapshot"); const newDocument = await document(client, "web_snapshot");
    const foreignDocument = await document(client);
    const first = await run(client, oldDocument, "2026-01-01T00:00:00Z", 1, 1);
    const other = await run(client, foreignDocument, "2026-01-01T00:00:00Z", 1, 1);
    const [oldProposal] = await proposals(client, first.candidates, reviewerId, "applied");
    await proposals(client, other.candidates, reviewerId, "applied");
    for (const [index, doc] of [oldDocument, newDocument].entries()) {
      await endWebFixture(client,sourceId);
      const check = (await client.query("INSERT INTO web_source_checks(web_source_id,trigger_kind,status) VALUES($1,'manual','completed') RETURNING id", [sourceId])).rows[0].id;
      await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,source_document_id,status,manifest_sha256,manifest_storage_path,captured_at)
        VALUES($1,$2,$3,'completed',$4,'/isolated/snapshot.json',$5)`, [sourceId, check, doc, sha256(doc), `2026-01-0${index + 1}T00:00:00Z`]);
    }
    const sourceQueue = await listCodexCandidateDecisionProposals(client, { status: "all", sourceId });
    assert.deepEqual((sourceQueue.proposals as Array<{ id: string }>).map((item) => item.id), [oldProposal]);
    const oldLink = await listCodexCandidateDecisionProposals(client, { status: "all", sourceId, q: oldProposal });
    assert.equal((oldLink.pagination as { total: number }).total, 1);
    const foreignLink = await listCodexCandidateDecisionProposals(client, { status: "all", sourceId: foreignDocument, q: oldProposal });
    assert.deepEqual(foreignLink.proposals, []);
    await assert.rejects(listCodexCandidateDecisionProposals(client, { sourceId: "invalid" }));
  } finally { await client.query("ROLLBACK"); client.release(); await pool.end(); }
});
