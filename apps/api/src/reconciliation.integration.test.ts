import {reviewedFixture} from './testing/reviewFixture.js';
import assert from "node:assert/strict";
import { randomUUID, createHash } from "node:crypto";
import test from "node:test";
import pg from "pg";
import { ReconciliationService } from "./reconciliationService.js";
import { ReviewSubjectService, assertCurrentSubjectStamp } from "./reviewSubjectService.js";
import { registerEvidenceCitation } from "./evidenceReviewStore.js";

const databaseUrl = process.env.RECONCILIATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;
const actor = { topomareUserId: randomUUID(), displayName: "Isolated fixture reviewer" };

async function source(pool: pg.Pool, name: string, grade: string, entityType = "boulder_problem", gradeSystem?: string) {
  const documentId = randomUUID(); const runId = randomUUID(); const candidateId = randomUUID();
  const digest = createHash("sha256").update(documentId).digest("hex");
  await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'fixture.pdf','application/pdf',$2,'/isolated/fixture.pdf')`, [documentId, digest]);
  await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
  const raw = { entityType, name: { value: name }, ...(grade ? { grade: { value: grade } } : {}), ...(gradeSystem ? { gradeSystem } : {}),
    sourceIdentity: { hierarchy: [{ kind: "crag", name: "Pedra do Urso" }], hierarchyCertain: true, citationIds: [] } };
  await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,entity_type,display_name,raw_payload,source_citations)
    VALUES($1,$2,$3,$4,$5,$6::jsonb,'[]'::jsonb)`, [candidateId, runId, documentId, entityType, name, JSON.stringify(raw)]);
  await reviewedFixture(pool,runId);
  return { documentId, candidateId, runId };
}

databaseTest("Mecosdino retains both grades, rejects premature Final Stamp, and invalidates approval on new bibliography", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const reconciliation = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const a = await source(pool, "Mecosdino", "V7", "boulder_problem", "hueco_boulder"); const b = await source(pool, "Mecosdino", "V8", "boulder_problem", "hueco_boulder");
    const cluster = await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [a.candidateId, b.candidateId], reason: "Fixture identities reviewed" });
    assert.ok(cluster.publicationIssues.includes("unresolved_field_conflict"));
    await assert.rejects(subjects.stamp(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: cluster.revision,
      expectedDependencySha256: cluster.dependencySha256, decision: "approve" }), /Final Stamp blocked/);
    const work = await reconciliation.sourceWork(actor, { requestId: randomUUID(), title: "Pedra fixture edition family" });
    for (const [entry, year] of [[a, "2018"], [b, "2022"]] as const) {
      const citation = await registerEvidenceCitation(pool, { sourceDocumentId: entry.documentId, citation: { sourceLocator: { bibliography: year } } });
      await reconciliation.edition(actor, entry.documentId, { requestId: randomUUID(), expectedRevision: 0, sourceWorkId: work.id,
        editionLabel: year, date: { precision: "year", value: year }, reason: "Verified fixture bibliography", citationIds: [citation] });
    }
    const stale = await subjects.get(cluster.subjectId); assert.equal(stale.stale, true);
    const refreshed = await reconciliation.refresh(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: cluster.revision, reason: "Resolve against confirmed dates" });
    assert.equal((refreshed.payload.selectedValues as Record<string, unknown>).grade, "V8");
    assert.equal((refreshed.payload.selectedValues as Record<string, unknown>).gradeSystem, "hueco_boulder");
    const systemObservations = (await pool.query("SELECT observation_json FROM reconciliation_field_observations WHERE candidate_id=ANY($1::uuid[]) AND field_name='gradeSystem'", [[a.candidateId, b.candidateId]])).rows;
    assert.ok(systemObservations.length >= 2);
    assert.ok(systemObservations.every((row) => row.observation_json.value === "hueco_boulder"));
    const approved = await subjects.stamp(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: refreshed.revision,
      expectedDependencySha256: refreshed.dependencySha256, decision: "approve" });
    assert.equal(approved.stamp?.reviewerId, actor.topomareUserId);
    const exactStamp = approved.stamp!.id;
    await assertCurrentSubjectStamp(pool, cluster.subjectId, exactStamp);
    const bibliographyCitation = await registerEvidenceCitation(pool, { sourceDocumentId: b.documentId, citation: { sourceLocator: { correction: "2022-03-01" } } });
    await reconciliation.edition(actor, b.documentId, { requestId: randomUUID(), expectedRevision: 1, sourceWorkId: work.id,
      editionLabel: "Corrected edition date", date: { precision: "day", value: "2022-03-01" }, reason: "Corrected exact fixture publication date", citationIds: [bibliographyCitation] });
    await assert.rejects(assertCurrentSubjectStamp(pool, cluster.subjectId, exactStamp), /no longer current/);
    assert.equal((await pool.query("SELECT count(*)::int AS count FROM review_subject_stamps WHERE subject_id=$1", [cluster.subjectId])).rows[0].count, 1);
  } finally { await pool.end(); }
});

databaseTest("merge/split preserves the oldest UUID, immutable history, exact replay and transaction rollback", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const reconciliation = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const a = await source(pool, "Shared route", "6A"); const b = await source(pool, "Shared route", "6A");
    const older = await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [a.candidateId], reason: "First source" });
    const newer = await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [b.candidateId], reason: "Second source" });
    const oldStamp = await subjects.stamp(actor, older.subjectId, { requestId: randomUUID(), expectedRevision: 1, expectedDependencySha256: older.dependencySha256, decision: "approve" });
    const request = { requestId: randomUUID(), clusters: [{ clusterId: newer.subjectId, expectedRevision: 1 }, { clusterId: older.subjectId, expectedRevision: 1 }],
      reason: "Both sources depict the same route", citationIds: [...older.citationIds, ...newer.citationIds] };
    const merged = await reconciliation.merge(actor, request);
    assert.equal(merged.cluster.subjectId, older.subjectId); assert.equal(merged.cluster.revision, 2);
    assert.deepEqual(await reconciliation.merge(actor, request), merged);
    await assert.rejects(reconciliation.merge(actor, { ...request, reason: "Changed replay" }), /different operation/);
    assert.equal((await subjects.get(newer.subjectId)).payload.state, "merged");
    await assert.rejects(assertCurrentSubjectStamp(pool, older.subjectId, oldStamp.stamp!.id), /no longer current/);
    const before = (await pool.query("SELECT count(*)::int AS count FROM reconciliation_membership_events WHERE cluster_id=$1", [older.subjectId])).rows[0].count;
    await assert.rejects(reconciliation.split(actor, older.subjectId, { requestId: randomUUID(), expectedRevision: 2,
      groups: [[a.candidateId], [a.candidateId]], reason: "Invalid split", citationIds: merged.cluster.citationIds }), /partition/);
    assert.equal((await pool.query("SELECT count(*)::int AS count FROM reconciliation_membership_events WHERE cluster_id=$1", [older.subjectId])).rows[0].count, before);
    const split = await reconciliation.split(actor, older.subjectId, { requestId: randomUUID(), expectedRevision: 2,
      groups: [[a.candidateId], [b.candidateId]], survivorGroupIndex: 1, reason: "Reviewer corrects the merge", citationIds: merged.cluster.citationIds });
    assert.equal(split.survivorClusterId, older.subjectId);
    assert.deepEqual((await subjects.get(older.subjectId)).payload.memberCandidateIds, [b.candidateId]);
    assert.equal(split.clusters.length, 2);
    assert.equal((await pool.query("SELECT count(*)::int AS count FROM reconciliation_lineage_events WHERE predecessor_cluster_id=$1", [older.subjectId])).rows[0].count, 1);
    await assert.rejects(pool.query("UPDATE review_subject_revisions SET reason='tampered' WHERE subject_id=$1", [older.subjectId]), /immutable/);
    await assert.rejects(pool.query("DELETE FROM reconciliation_membership_events WHERE cluster_id=$1", [older.subjectId]), /immutable/);
  } finally { await pool.end(); }
});

databaseTest("concurrent edits have a single winner and stale revision error; safety acknowledgement remains explicit", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const reconciliation = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const a = await source(pool, "Spring restriction", "", "access_note");
    const cluster = await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [a.candidateId], reason: "Safety evidence fixture" });
    await assert.rejects(subjects.stamp(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: 1, expectedDependencySha256: cluster.dependencySha256, decision: "approve" }), /explicit human acknowledgement/);
    const results = await Promise.allSettled([1, 2].map((attempt) => reconciliation.refresh(actor, cluster.subjectId,
      { requestId: randomUUID(), expectedRevision: 1, reason: `Concurrent fixture refresh ${attempt}` })));
    assert.equal(results.filter((result) => result.status === "fulfilled").length, 1);
    const rejected = results.find((result) => result.status === "rejected") as PromiseRejectedResult;
    assert.equal(rejected.reason.code, "stale_revision");
    const current = await subjects.get(cluster.subjectId);
    const approved = await subjects.stamp(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: 2,
      expectedDependencySha256: current.dependencySha256, decision: "approve", safetyAcknowledged: true });
    assert.equal(approved.stamp?.safetyAcknowledged, true);
  } finally { await pool.end(); }
});
