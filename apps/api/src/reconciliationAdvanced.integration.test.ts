import {reviewedFixture} from './testing/reviewFixture.js';
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import pg from "pg";
import { canonicalEvidenceJson, type ReviewSubject } from "@topomare/rockingest-core";
import { ReconciliationService, reconciliationInternals } from "./reconciliationService.js";
import { ReviewSubjectService, assertCurrentSubjectStamp } from "./reviewSubjectService.js";
import { evidenceHash, registerEvidenceCitation } from "./evidenceReviewStore.js";
import { advanceReconciliationOnce, sourceReviewReadiness } from "./reconciliationCoordinator.js";

const databaseUrl = process.env.RECONCILIATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;
const actor = { topomareUserId: randomUUID(), displayName: "Isolated reconciliation reviewer" };
async function source(pool: pg.Pool, scope: string, name: string, documentId = randomUUID()) {
  const runId = randomUUID(); const candidateId = randomUUID();
  const exists = (await pool.query("SELECT id FROM source_documents WHERE id=$1", [documentId])).rows.length;
  if (!exists) await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
    VALUES($1,'immutable-fixture.pdf','application/pdf',$2,'/isolated/fixture.pdf')`, [documentId, evidenceHash(documentId)]);
  await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
  const payload = { entityType: "boulder_problem", name: { value: name }, grade: { value: "V7" },
    sourceIdentity: { hierarchy: [{ kind: "crag", name: scope }], hierarchyCertain: true, citationIds: [] } };
  await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,entity_type,display_name,raw_payload,source_citations)
    VALUES($1,$2,$3,'boulder_problem',$4,$5::jsonb,'[]'::jsonb)`, [candidateId, runId, documentId, name, JSON.stringify(payload)]);
  await reviewedFixture(pool,runId);
  return { documentId, runId, candidateId, payload };
}
async function approve(subjects: ReviewSubjectService, subject: ReviewSubject): Promise<ReviewSubject> {
  return subjects.stamp(actor, subject.subjectId, { requestId: randomUUID(), expectedRevision: subject.revision,
    expectedDependencySha256: subject.dependencySha256, decision: "approve", safetyAcknowledged:true });
}
async function sealFixture(pool: pg.Pool, subject: ReviewSubject): Promise<string> {
  const id = randomUUID(); const selection = { operation: "CREATE" }; const localRef = `cluster:${subject.subjectId}`;
  const envelope = { schemaVersion: 1, sourceSystem: "CLIMBING_INGEST", sourceRecordId: localRef, idempotencyKey: id,
    submittedByUserId: actor.topomareUserId, changes: [{ localRef, entityKind: "PROBLEM" }] };
  const evidence = { schemaVersion: "rockingest-subject-publication-evidence.v1", subject, request: { selection } };
  await pool.query(`INSERT INTO catalog_subject_publication_snapshots(id,subject_id,subject_kind,subject_revision,final_stamp_id,submitted_by_user_id,
    schema_version,envelope,envelope_canonical_json,envelope_sha256,evidence,evidence_canonical_json,evidence_sha256,selection)
    VALUES($1,$2,'reconciliation',$3,$4,$5,1,$6::jsonb,$7,$8,$9::jsonb,$10,$11,$12::jsonb)`,
  [id, subject.subjectId, subject.revision, subject.stamp!.id, actor.topomareUserId, JSON.stringify(envelope), canonicalEvidenceJson(envelope), evidenceHash(envelope),
    JSON.stringify(evidence), canonicalEvidenceJson(evidence), evidenceHash(evidence), JSON.stringify(selection)]);
  return id;
}

databaseTest("repeated source runs replace observations without adding a source or changing the cluster UUID", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const service = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const scope = randomUUID(); const a = await source(pool, scope, "Mecosdino"); const b = await source(pool, scope, "Mecosdino");
    const first = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: [a.documentId, b.documentId], applyUniqueMatches: true });
    const cluster = (first.clusters as ReviewSubject[])[0]!;
    assert.equal(cluster.payload.sourceCount, 2); assert.equal(cluster.payload.memberCandidateIds instanceof Array, true);
    const priorStamp = await approve(subjects, cluster);
    const next = await source(pool, scope, "Mecosdino", a.documentId);
    const second = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: [a.documentId, b.documentId], applyUniqueMatches: true });
    const refreshed = (second.clusters as ReviewSubject[])[0]!;
    assert.equal(refreshed.subjectId, cluster.subjectId); assert.equal(refreshed.payload.sourceCount, 2);
    assert.deepEqual(new Set(refreshed.payload.memberCandidateIds as string[]), new Set([next.candidateId, b.candidateId]));
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM candidate_entities WHERE id=$1", [a.candidateId])).rows[0].n, 1);
    assert.deepEqual((await pool.query("SELECT event_type FROM reconciliation_membership_events WHERE candidate_id=$1 ORDER BY sequence", [a.candidateId])).rows.map((row) => row.event_type), ["joined", "left"]);
    await assert.rejects(assertCurrentSubjectStamp(pool, cluster.subjectId, priorStamp.stamp!.id), /no longer current/);
    const third = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: [a.documentId, b.documentId], applyUniqueMatches: true });
    assert.equal((third.clusters as unknown[]).length, 0);
    assert.equal((await subjects.get(cluster.subjectId)).revision, refreshed.revision);
  } finally { await pool.end(); }
});

databaseTest("identity review exposes revision zero without mutating reads and binds immutable source citations on edit", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const service = new ReconciliationService(pool);
  try {
    const entry = await source(pool, randomUUID(), "Source route");
    const candidate = (await reconciliationInternals.candidates(pool, [entry.candidateId]))[0]!;
    assert.equal(candidate.identityRevision, 0); assert.equal(candidate.citations.length, 1);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM evidence_citations WHERE source_document_id=$1", [entry.documentId])).rows[0].n, 0);
    const input = { requestId: randomUUID(), expectedRevision: 0, identity: { ...candidate.identity, sourceLabel: "9", citationIds: candidate.citationIds }, reason: "Read explicit source-local route number" };
    const changed = await service.identity(actor, entry.candidateId, input);
    assert.equal(changed.revision, 1);
    assert.equal((await reconciliationInternals.candidates(pool, [entry.candidateId]))[0]!.identityRevision, 1);
    await assert.rejects(service.identity(actor, entry.candidateId, { ...input, requestId: randomUUID() }), /reviewed revision has changed/);
  } finally { await pool.end(); }
});

databaseTest("manual reconciliation review cannot stamp source candidates before final OCR adjudication", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const service = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const entry = await source(pool, randomUUID(), "OCR-gated route"); const pageId = randomUUID();
    await pool.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES($1,$2,$3,2,'Pending source interpretation')", [pageId, entry.documentId, entry.runId]);
    await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'ocr_region_set_v2','fixture','1',$3::jsonb)`, [entry.runId, pageId, JSON.stringify({ regions: [{ regionId: "needs-review", cropSha256: evidenceHash("pending crop") }] })]);
    const cluster = await service.create(actor, { requestId: randomUUID(), candidateIds: [entry.candidateId], reason: "Source identity reviewed while OCR is pending" });
    assert.ok(cluster.publicationIssues.includes("ocr_adjudications_pending"));
    await assert.rejects(approve(subjects, cluster), /Final Stamp blocked: ocr_adjudications_pending/);
  } finally { await pool.end(); }
});

databaseTest("ambiguous matches invalidate existing approval and require an exact human decision", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const service = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const scope = randomUUID(); const a = await source(pool, scope, "Bruce Loe"); const b = await source(pool, scope, "Bruce Lee");
    const ca = await service.create(actor, { requestId: randomUUID(), candidateIds: [a.candidateId], reason: "First edition" });
    const cb = await service.create(actor, { requestId: randomUUID(), candidateIds: [b.candidateId], reason: "Second edition" });
    const approved = await approve(subjects, ca);
    const matched = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: [a.documentId, b.documentId], applyUniqueMatches: true });
    const decision = (matched.matches as Array<{ matchId: string; identitySha256: string; status: string }>)[0]!;
    assert.equal(decision.status, "needs_match_review");
    await assert.rejects(assertCurrentSubjectStamp(pool, ca.subjectId, approved.stamp!.id), /no longer current/);
    const request = { requestId: randomUUID(), expectedIdentitySha256: decision.identitySha256, decision: "distinct", reason: "Separate routes visible in original source",
      citationIds: [...ca.citationIds, ...cb.citationIds], clusters: [{ clusterId: ca.subjectId, expectedRevision: 1 }, { clusterId: cb.subjectId, expectedRevision: 1 }] };
    await assert.rejects(service.reviewMatch(actor, decision.matchId, { ...request, expectedIdentitySha256: "0".repeat(64) }), /identity evidence changed/);
    const reviewed = await service.reviewMatch(actor, decision.matchId, request);
    assert.equal(reviewed.requiredAction, null);
    assert.equal((await subjects.get(ca.subjectId)).publicationIssues.length, 0);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM reconciliation_match_decisions WHERE actor_topomare_user_id=$1 AND operation_id=$2", [actor.topomareUserId, request.requestId])).rows[0].n, 1);
    const repeated = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: [a.documentId, b.documentId], applyUniqueMatches: true });
    assert.equal((repeated.matches as Array<{ status: string }>)[0]!.status, "no_match");
  } finally { await pool.end(); }
});

databaseTest("a sealed snapshot protects identity changes and submitted splits require a selected survivor", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const service = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const scope = randomUUID(); const a = await source(pool, scope, "Protected route"); const b = await source(pool, scope, "Protected route");
    const cluster = await service.create(actor, { requestId: randomUUID(), candidateIds: [a.candidateId, b.candidateId], reason: "Reviewed source identity" });
    const stamped = await approve(subjects, cluster); const snapshotId = await sealFixture(pool, stamped);
    const pending = (await sourceReviewReadiness(pool, [a.documentId]))[0]!;
    assert.equal(pending.currentApprovedPublishable, 1); assert.equal(pending.pendingPublication, 1); assert.equal(pending.submitted, 0);
    const priorBytes = (await pool.query("SELECT envelope_canonical_json,evidence_canonical_json FROM catalog_subject_publication_snapshots WHERE id=$1", [snapshotId])).rows[0];
    await pool.query(`INSERT INTO catalog_subject_publication_receipts(snapshot_id,central_proposal_id,central_state,central_payload_sha256,central_created)
      SELECT id,$2,'SUBMITTED',envelope_sha256,true FROM catalog_subject_publication_snapshots WHERE id=$1`, [snapshotId, randomUUID()]);
    const submitted = (await sourceReviewReadiness(pool, [a.documentId]))[0]!;
    assert.equal(submitted.submitted, 1); assert.equal(submitted.pendingPublication, 0); assert.equal(submitted.publicationComplete, true);
    const replacement = await source(pool, scope, "Protected route", a.documentId);
    assert.equal((await sourceReviewReadiness(pool, [a.documentId]))[0]!.submitted, 0);
    const machine = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: [a.documentId, b.documentId], applyUniqueMatches: true });
    assert.equal((machine.clusters as unknown[]).length, 0);
    assert.equal((machine.reviewNeeded as Array<{ reason: string }>)[0]!.reason, "sealed_or_submitted_identity_requires_review");
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM current_reconciliation_memberships WHERE candidate_id=$1", [replacement.candidateId])).rows[0].n, 0);
    const request = { requestId: randomUUID(), expectedRevision: 1, groups: [[a.candidateId], [b.candidateId]], reason: "Source identity correction", citationIds: cluster.citationIds };
    await assert.rejects(service.split(actor, cluster.subjectId, request), /explicit human review/);
    await assert.rejects(service.split(actor, cluster.subjectId, { ...request, confirmSubmittedHistory: true }), /explicit survivor selection/);
    const split = await service.split(actor, cluster.subjectId, { ...request, confirmSubmittedHistory: true, survivorGroupIndex: 1 });
    assert.equal(split.survivorClusterId, cluster.subjectId);
    assert.deepEqual((await subjects.get(cluster.subjectId)).payload.memberCandidateIds, [b.candidateId]);
    assert.deepEqual((await pool.query("SELECT envelope_canonical_json,evidence_canonical_json FROM catalog_subject_publication_snapshots WHERE id=$1", [snapshotId])).rows[0], priorBytes);
  } finally { await pool.end(); }
});

databaseTest("the coordinator indexes a 1200-route guidebook by context, stays in shadow, and retains every source beyond20", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl });
  try {
    await pool.query("DELETE FROM runtime_settings WHERE key=ANY($1::text[])", [["reconciliation.automaticMatchingEnabled", "reconciliation.shadowModeEnabled"]]);
    assert.equal((await advanceReconciliationOnce(pool)).status, "disabled");
    const scope = randomUUID(); const large = await source(pool, `${scope}:0`, "Route0");
    await pool.query(`INSERT INTO candidate_entities(ingestion_run_id,source_document_id,entity_type,display_name,raw_payload,source_citations)
      SELECT $1,$2,'boulder_problem','Route'||n,jsonb_build_object('name',jsonb_build_object('value','Route'||n),'sourceIdentity',
        jsonb_build_object('hierarchy',jsonb_build_array(jsonb_build_object('kind','crag','name',$3||':'||(n/20))), 'hierarchyCertain',true,'citationIds','[]'::jsonb)),'[]'::jsonb
      FROM generate_series(1,1199) n`, [large.runId, large.documentId, scope]);
    const manySources = [];
    for (let i = 0; i < 21; i += 1) manySources.push(await source(pool, `${scope}:many`, "Shared across21documents"));
    const before = (await pool.query("SELECT count(*)::int AS n FROM reconciliation_membership_events")).rows[0].n;
    await pool.query("INSERT INTO runtime_settings(key,value_json) VALUES('reconciliation.automaticMatchingEnabled','true'::jsonb)");
    let indexedSteps = 0;
    for (let i = 0; i < 200; i += 1) {
      const result = await advanceReconciliationOnce(pool);
      if (result.status !== "indexing") break;
      assert.ok(Number(result.indexedCandidates) <= 100); indexedSteps += 1;
    }
    assert.ok(indexedSteps >= 12);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM reconciliation_candidate_match_inputs WHERE ingestion_run_id=$1 AND current_generation", [large.runId])).rows[0].n, 1200);
    const previousRun = async (runId: string) => {
      const predecessor = (await pool.query("SELECT max(ingestion_run_id::text)::uuid AS id FROM current_reconciliation_source_inputs WHERE ingestion_run_id<$1", [runId])).rows[0].id;
      await pool.query("UPDATE reconciliation_coordinator_state SET last_run_id=$1 WHERE singleton", [predecessor]);
    };
    for (let i = 0; i < 60; i += 1) { await previousRun(large.runId); const result = await advanceReconciliationOnce(pool); assert.ok(["shadow_evaluated", "unchanged"].includes(String(result.status))); }
    assert.equal((await pool.query("SELECT count(DISTINCT context_sha256)::int AS n FROM reconciliation_run_receipts WHERE ingestion_run_id=$1 AND shadow_mode AND NOT coalesce((result_json->>'blocked')::boolean,false)", [large.runId])).rows[0].n, 60);
    await previousRun(manySources[0]!.runId);
    const many = await advanceReconciliationOnce(pool);
    const manyResult = many.result ?? (await pool.query("SELECT result_json FROM reconciliation_run_receipts WHERE ingestion_run_id=$1 AND shadow_mode ORDER BY created_at DESC LIMIT 1", [manySources[0]!.runId])).rows[0].result_json;
    assert.equal(((manyResult as Record<string, unknown>).sourceDocumentIds as string[]).length, 21);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM reconciliation_membership_events")).rows[0].n, before);
    await previousRun(manySources[0]!.runId); assert.equal((await advanceReconciliationOnce(pool)).status, "unchanged");
    const readiness = await sourceReviewReadiness(pool, [large.documentId]);
    assert.equal(readiness[0]!.unclusteredCandidates, 1200); assert.equal(readiness[0]!.complete, false);
    await pool.query("INSERT INTO runtime_settings(key,value_json) VALUES('reconciliation.shadowModeEnabled','false'::jsonb) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json");
    await previousRun(manySources[0]!.runId);
    const applied = await advanceReconciliationOnce(pool);
    const clusters = (applied.result as Record<string, unknown>).clusters as ReviewSubject[];
    assert.equal(clusters.length, 1); assert.equal(clusters[0]!.payload.sourceCount, 21); assert.equal(clusters[0]!.stamp, null);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM review_subject_revisions WHERE subject_id=$1 AND actor_topomare_user_id IS NOT NULL", [clusters[0]!.subjectId])).rows[0].n, 0);
  } finally {
    await pool.query("UPDATE runtime_settings SET value_json='false'::jsonb WHERE key='reconciliation.automaticMatchingEnabled'");
    await pool.end();
  }
});

databaseTest("an oversized single context produces a visible blocker without silently dropping competing candidates", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl });
  try {
    const scope = randomUUID(); const entry = await source(pool, scope, "Route0");
    await pool.query(`INSERT INTO candidate_entities(ingestion_run_id,source_document_id,entity_type,display_name,raw_payload,source_citations)
      SELECT $1,$2,'boulder_problem','Route'||n,jsonb_build_object('name',jsonb_build_object('value','Route'||n),'sourceIdentity',
        jsonb_build_object('hierarchy',jsonb_build_array(jsonb_build_object('kind','crag','name',$3::text)), 'hierarchyCertain',true,'citationIds','[]'::jsonb)),'[]'::jsonb
      FROM generate_series(1,1000) n`, [entry.runId, entry.documentId, scope]);
    await pool.query("INSERT INTO runtime_settings(key,value_json) VALUES('reconciliation.automaticMatchingEnabled','true'::jsonb) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json");
    for (let i = 0; i < 200; i += 1) {
      const result = await advanceReconciliationOnce(pool);
      if (result.ingestionRunId === entry.runId && result.indexingComplete === true) break;
    }
    const predecessor = (await pool.query("SELECT max(ingestion_run_id::text)::uuid AS id FROM current_reconciliation_source_inputs WHERE ingestion_run_id<$1", [entry.runId])).rows[0].id;
    await pool.query("UPDATE reconciliation_coordinator_state SET last_run_id=$1 WHERE singleton", [predecessor]);
    const result = await advanceReconciliationOnce(pool);
    assert.equal(result.status, "blocked"); assert.equal((result.result as Record<string, unknown>).code, "matching_context_limit");
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM current_reconciliation_memberships m JOIN candidate_entities c ON c.id=m.candidate_id WHERE c.source_document_id=$1", [entry.documentId])).rows[0].n, 0);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM reconciliation_run_receipts WHERE ingestion_run_id=$1 AND result_json->>'code'='matching_context_limit'", [entry.runId])).rows[0].n, 1);
  } finally {
    await pool.query("UPDATE runtime_settings SET value_json='false'::jsonb WHERE key='reconciliation.automaticMatchingEnabled'");
    await pool.end();
  }
});

databaseTest("historical backfill is bounded, source-selected, replayable and excludes existing approval and older OCR generations", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const service = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  try {
    const scope = randomUUID(); const eligible = [];
    for (let index = 0; index < 3; index += 1) eligible.push(await source(pool, scope, `Unreviewed route ${index}`));
    const outside = await source(pool, randomUUID(), "Outside selected source set");
    const historical = await source(pool, scope, "Old extraction"); const current = await source(pool, scope, "Current extraction", historical.documentId);
    eligible.push(current);
    const legacy = await source(pool, scope, "Existing legacy Final Stamp");
    await pool.query("INSERT INTO reviewers(id,display_name) VALUES($1,'Isolated backfill reviewer') ON CONFLICT DO NOTHING", [actor.topomareUserId]);
    const decision = (await pool.query("INSERT INTO review_decisions(candidate_entity_id,reviewer_id,decision,notes) VALUES($1,$2,'approved','Existing fixture approval') RETURNING id", [legacy.candidateId, actor.topomareUserId])).rows[0].id;
    const proposal = (await pool.query(`INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,proposed_decision_json,
      rationale,final_reviewer_id,final_decision_id,finalized_at) VALUES($1,'applied','approved','approved','{}','Existing fixture Final Stamp',$2,$3,now()) RETURNING id`, [legacy.candidateId, actor.topomareUserId, decision])).rows[0].id;
    const sealed = await source(pool, scope, "Sealed cluster");
    const cluster = await approve(subjects, await service.create(actor, { requestId: randomUUID(), candidateIds: [sealed.candidateId], reason: "Previously reviewed source" }));
    const snapshotId = await sealFixture(pool, cluster);
    const pending = await source(pool, scope, "Unfinished OCR page"); const pageId = randomUUID();
    await pool.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES($1,$2,$3,2,'Pending OCR')", [pageId, pending.documentId, pending.runId]);
    await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'ocr_region_set_v2','fixture','1','{"regions":[{"regionId":"unfinished"}]}')`, [pending.runId, pageId]);
    const sourceDocumentIds = [...eligible.map((entry) => entry.documentId), legacy.documentId, sealed.documentId, pending.documentId];
    const before = (await pool.query("SELECT envelope_canonical_json,evidence_canonical_json FROM catalog_subject_publication_snapshots WHERE id=$1", [snapshotId])).rows[0];
    await assert.rejects(service.backfill(actor, { requestId: randomUUID(), sourceDocumentIds, limit: 101 }), /less than or equal to 100/);
    const request = { requestId: randomUUID(), sourceDocumentIds, limit: 2 };
    const first = await service.backfill(actor, request); assert.deepEqual(await service.backfill(actor, request), first);
    assert.equal((first.clusters as ReviewSubject[]).length, 2);
    const second = await service.backfill(actor, { ...request, requestId: randomUUID(), afterCandidateId: first.nextAfterCandidateId });
    assert.equal((second.clusters as ReviewSubject[]).length, 2);
    const final = await service.backfill(actor, { ...request, requestId: randomUUID(), afterCandidateId: second.nextAfterCandidateId });
    assert.deepEqual(final.clusters, []); assert.equal(final.nextAfterCandidateId, null);
    const created = [...first.clusters as ReviewSubject[], ...second.clusters as ReviewSubject[]];
    assert.ok(created.every((subject) => subject.stamp === null));
    assert.deepEqual(new Set(created.flatMap((subject) => subject.payload.memberCandidateIds as string[])), new Set(eligible.map((entry) => entry.candidateId)));
    for (const entry of [outside, historical, legacy, pending]) assert.equal((await pool.query("SELECT 1 FROM current_reconciliation_memberships WHERE candidate_id=$1", [entry.candidateId])).rowCount, 0);
    assert.equal((await subjects.get(cluster.subjectId)).stamp!.id, cluster.stamp!.id);
    assert.deepEqual((await pool.query("SELECT envelope_canonical_json,evidence_canonical_json FROM catalog_subject_publication_snapshots WHERE id=$1", [snapshotId])).rows[0], before);
    assert.equal((await pool.query("SELECT final_decision_id FROM codex_candidate_decision_proposals WHERE id=$1", [proposal])).rows[0].final_decision_id, decision);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM review_subject_stamps WHERE subject_id=ANY($1::uuid[])", [created.map((subject) => subject.subjectId)])).rows[0].n, 0);
  } finally { await pool.end(); }
});
