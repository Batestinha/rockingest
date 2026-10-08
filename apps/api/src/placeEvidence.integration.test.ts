import {reviewedFixture} from './testing/reviewFixture.js';
import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import test from "node:test";
import pg from "pg";
import type { ReviewSubject } from "@topomare/rockingest-core";
import { ReconciliationService } from "./reconciliationService.js";
import { ReviewSubjectService, assertCurrentSubjectStamp } from "./reviewSubjectService.js";
import { PlaceEvidenceService } from "./placeEvidenceService.js";
import { listPlaceEvidenceItems } from "./placeEvidenceReads.js";
import { evidenceHash, registerEvidenceCitation } from "./evidenceReviewStore.js";
import { sourceReviewReadiness, sourceReviewReadinessPage } from "./reconciliationCoordinator.js";
import { prepareQrCaptureImport } from "./qrCaptureEvidence.js";
import { createSourceReviewReadinessCache } from "./sourceReviewReadinessCache.js";
import { sourceReviewGeneration } from "./sourceReviewGeneration.js";
import { compareSubjectPlaceObservations, type PlaceComparisonPage } from "./placeObservationComparisons.js";

const databaseUrl = process.env.RECONCILIATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;
const actor = { topomareUserId: randomUUID(), displayName: "Isolated spatial reviewer" };
async function fixture(pool: pg.Pool) {
  const documentId = randomUUID(); const runId = randomUUID(); const pageId = randomUUID();
  await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'map-fixture.pdf','application/pdf',$2,'/isolated/map.pdf')", [documentId, evidenceHash(documentId)]);
  await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
  await pool.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,width,height,text_content) VALUES($1,$2,$3,1,1000,1000,'Title: Immutable fixture\nCopyright 2022')", [pageId, documentId, runId]);
  const citationId = await registerEvidenceCitation(pool, { sourceDocumentId: documentId, sourcePageId: pageId, citation: { pageNumber: 1, sourceLocator: { fixture: true } } });
  const reconciliation = new ReconciliationService(pool);
  const work = await reconciliation.sourceWork(actor, { requestId: randomUUID(), title: "Immutable fixture edition" });
  const edition = await reconciliation.edition(actor, documentId, { requestId: randomUUID(), expectedRevision: 0, sourceWorkId: work.id,
    editionLabel: "2022", date: { precision: "year", value: "2022" }, reason: "Verified printed bibliography", citationIds: [citationId] });
  await reviewedFixture(pool,runId);
  return { documentId, runId, pageId, citationId, workId: String(work.id), editionId: String(edition.id) };
}
async function assetFixture(pool: pg.Pool, source: Awaited<ReturnType<typeof fixture>>) {
  const assetId = randomUUID(); const evidenceId = randomUUID(); const sha256 = evidenceHash(assetId);
  const canonicalPixelSha256 = evidenceHash([assetId, "pixels"]); const pixelDecoderSha256 = evidenceHash("isolated pinned decoder");
  await pool.query("INSERT INTO source_assets(id,source_document_id,source_page_id,asset_type,media_type,storage_path) VALUES($1,$2,$3,'source_crop','image/png','/isolated/map.png')", [assetId, source.documentId, source.pageId]);
  await pool.query(`INSERT INTO source_asset_evidence(id,source_asset_id,ingestion_run_id,source_document_id,source_page_id,sha256,original_sha256,
    byte_size,width,height,orientation_degrees,source_to_crop,source_locator) VALUES($1,$2,$3,$4,$5,$6,$6,100,1000,1000,0,'[1,0,0,1,0,0]','{"pageNumber":1}')`,
  [evidenceId, assetId, source.runId, source.documentId, source.pageId, sha256]);
  const payload = { schemaVersion: "rockingest-source-asset.v1", assetId, evidenceId, sha256, canonicalPixelSha256, pixelDecoderSha256,
    mimeType: "image/png", byteSize: 100, width: 1000, height: 1000, orientationDegrees: 0, sourceToCrop: [1, 0, 0, 1, 0, 0],
    sourceLocator: { pageNumber: 1 }, usageDeclaration: { visibility: "MEMBERS", allowed: true, description: "Fixture source usage verified" } };
  const attest = () => pool.query(`INSERT INTO source_asset_pixel_attestations(source_asset_id,sha256,canonical_pixel_sha256,pixel_decoder_sha256,mime_type,byte_size,width,height)
    VALUES($1,$2,$3,$4,'image/png',100,1000,1000)`, [assetId, sha256, canonicalPixelSha256, pixelDecoderSha256]);
  return { assetId, payload, attest };
}
async function approve(subjects: ReviewSubjectService, subject: ReviewSubject) {
  return subjects.stamp(actor, subject.subjectId, { requestId: randomUUID(), expectedRevision: subject.revision, expectedDependencySha256: subject.dependencySha256, decision: "approve", safetyAcknowledged:true });
}

databaseTest("cross-source comparisons retain complete evidence, comparable conflicts and exact generation-bound pagination without writes", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const reconciliation = new ReconciliationService(pool);
  try {
    const targetSource = await fixture(pool); const candidateId = randomUUID();
    await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,source_page_id,entity_type,raw_payload,source_citations)
      VALUES($1,$2,$3,$4,'crag','{"name":{"value":"Compared crag"},"sourceIdentity":{"hierarchy":[{"kind":"area","name":"Compared area"}],"hierarchyCertain":true,"citationIds":[]}}','[]')`,
    [candidateId, targetSource.runId, targetSource.documentId, targetSource.pageId]);
    await reviewedFixture(pool,targetSource.runId);
    const cluster = await approve(subjects, await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [candidateId], reason: "Reviewed comparison target identity" }));
    const target = { clusterId: cluster.subjectId, clusterRevision: cluster.revision, clusterStampId: cluster.stamp!.id };
    const dependency = { subjectId: cluster.subjectId, revision: cluster.revision, stampId: cluster.stamp!.id };
    const create = async (source: Awaited<ReturnType<typeof fixture>>, fields: Record<string, unknown> = {}, withTarget = true) => subjects.create(actor, {
      requestId: randomUUID(), subjectKind: "place_observation", payload: { schemaVersion: "rockingest-place-observations.v1", observations: [{
        id: randomUUID(), kind: "attribute", attribute: "walking_duration", subjectName: "Compared crag", sourceWording: "90 minutes from the north parking",
        value: 90, unit: "min", startingPoint: "North parking", disposition: "accepted", ...(withTarget ? { target } : {}),
        provenance: { sourceDocumentId: source.documentId, sourcePageId: source.pageId, sourceWorkId: source.workId, editionAssertionId: source.editionId,
          extractionVersion: "comparison-fixture", origin: "human_corrected", citationIds: [source.citationId] }, ...fields
      }] }, dependencies: withTarget ? [dependency] : [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Record explicitly cited source observation" });
    const source = await fixture(pool); const baseline = await approve(subjects, await create(source));
    const longWording = `Source says 1.5 hours. ${"The exact original source wording is retained. ".repeat(250)}`.trim();
    const equivalent = await approve(subjects, await create(await fixture(pool), { value: 1.5, unit: "horas", sourceWording: longWording, alternatives: ["90 min", "one and a half hours"], uncertainty: "Source estimate" }));
    const conflicting = await create(await fixture(pool), { value: 120, unit: "min" });
    const otherStart = await create(await fixture(pool), { startingPoint: "South parking" });
    const unknownUnit = await create(await fixture(pool), { unit: "seconds" });
    const otherCopySource = await fixture(pool);
    const duplicateEdition = await reconciliation.edition(actor, otherCopySource.documentId, { requestId: randomUUID(), expectedRevision: 1,
      sourceWorkId: source.workId, editionLabel: "2022", date: { precision: "month", value: "2022-04" }, reason: "Another scan of the same printed edition", citationIds: [otherCopySource.citationId] });
    const duplicate = await create({ ...otherCopySource, workId: source.workId, editionId: String(duplicateEdition.id) });
    const noTarget = await create(await fixture(pool), {}, false);
    const before = (await pool.query(`SELECT (SELECT count(*) FROM review_subject_revisions)::int AS revisions,
      (SELECT count(*) FROM review_subject_stamps)::int AS stamps,(SELECT count(*) FROM candidate_entities)::int AS candidates`)).rows[0];
    const first = await compareSubjectPlaceObservations(pool, baseline.subjectId, { expectedRevision: baseline.revision, limit: 2 });
    assert.equal(first.reference.approvalState, "current_approved"); assert.ok(first.nextCursor);
    const rows = [...first.rows]; let cursor: PlaceComparisonPage["nextCursor"] = first.nextCursor;
    for (let pages = 0; cursor && pages < 10; pages++) {
      const next: PlaceComparisonPage = await compareSubjectPlaceObservations(pool, baseline.subjectId, { expectedRevision: baseline.revision, limit: 2, ...cursor });
      assert.equal(next.generationSha256, first.generationSha256); rows.push(...next.rows); cursor = next.nextCursor;
    }
    assert.equal(cursor, null); assert.equal(rows.length, 5); assert.equal(new Set(rows.map((row) => row.evidence.subjectId)).size, 5);
    const byId = new Map(rows.map((row) => [row.evidence.subjectId, row]));
    const match = byId.get(equivalent.subjectId)!; const conflict = byId.get(conflicting.subjectId)!;
    assert.equal(match.comparison.status, "equivalent"); assert.equal(match.evidence.approvalState, "current_approved");
    assert.equal(match.evidence.observation.sourceWording, longWording);
    assert.deepEqual(match.evidence.observation.alternatives, ["90 min", "one and a half hours"]);
    assert.deepEqual(match.evidence.observation.provenance.citationIds, equivalent.citationIds);
    assert.equal(match.comparison.normalization?.right.sourceValue, 1.5); assert.equal(match.comparison.normalization?.right.unit, "min");
    assert.equal(conflict.comparison.status, "conflict"); assert.equal(conflict.evidence.approvalState, "draft");
    assert.equal(match.comparison.groupKey, conflict.comparison.groupKey);
    assert.ok(byId.get(otherStart.subjectId)!.comparison.reasons.includes("different_duration_start_or_approach"));
    assert.ok(byId.get(unknownUnit.subjectId)!.comparison.reasons.includes("unsupported_physical_units_or_value"));
    assert.ok(byId.get(duplicate.subjectId)!.comparison.reasons.includes("same_source_work_and_edition"));
    assert.equal(byId.get(duplicate.subjectId)!.comparison.independentSource, false);
    assert.equal(byId.get(duplicate.subjectId)!.evidence.source.date?.precision, "month");
    assert.ok(rows.filter((row) => row.comparison.status === "not_comparable").every((row) => row.comparison.groupKey === null));
    const noTargetPage = await compareSubjectPlaceObservations(pool, noTarget.subjectId, { expectedRevision: 1 });
    assert.deepEqual(noTargetPage.rows, []); assert.deepEqual(noTargetPage.issues, ["reviewed_target_required"]);
    await assert.rejects(compareSubjectPlaceObservations(pool, baseline.subjectId, { expectedRevision: 2 }), /changed|revision/i);
    await assert.rejects(compareSubjectPlaceObservations(pool, baseline.subjectId, { expectedRevision: 1, afterSubjectId: equivalent.subjectId }), /continuation requires/i);
    assert.deepEqual((await pool.query(`SELECT (SELECT count(*) FROM review_subject_revisions)::int AS revisions,
      (SELECT count(*) FROM review_subject_stamps)::int AS stamps,(SELECT count(*) FROM candidate_entities)::int AS candidates`)).rows[0], before);
    await subjects.revise(actor, conflicting.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...conflicting.payload, observations: (conflicting.payload.observations as Record<string, unknown>[]).map((item) => ({ ...item, value: 110 })) },
      dependencies: conflicting.dependencies, sourceDocumentIds: conflicting.sourceDocumentIds, citationIds: conflicting.citationIds, reason: "Correct the cited duration" });
    await assert.rejects(compareSubjectPlaceObservations(pool, baseline.subjectId, { expectedRevision: 1, ...first.nextCursor }), /restart the comparison/);
    await subjects.stamp(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: cluster.revision,
      expectedDependencySha256: cluster.dependencySha256, decision: "return", reason: "Recheck the common target identity" });
    const stale = await compareSubjectPlaceObservations(pool, baseline.subjectId, { expectedRevision: 1, limit: 25 });
    assert.equal(stale.reference.approvalState, "stale");
    assert.ok(stale.rows.every((row) => row.comparison.status === "not_comparable" && row.comparison.reasons.includes("stale_review_dependencies")));
  } finally { await pool.end(); }
});

async function qrCaptureFixture(pool: pg.Pool, source: Awaited<ReturnType<typeof fixture>>, cameraOnly = false) {
  const originalArtifactId = randomUUID(); const requestId = randomUUID(); const attemptId = randomUUID(); const artifactId = randomUUID();
  const rawUrl = `https://maps.app.goo.gl/${randomUUID()}`;
  const original = { decoded: true, recipe: "rotation_0", boundingBox: { x: 0.1, y: 0.1, width: 0.2, height: 0.2 },
    rawPayloadBase64: Buffer.from(rawUrl).toString("base64"), payloadSha256: evidenceHash(rawUrl),
    location: { rawPayload: rawUrl, captureUrl: rawUrl, status: "capture_required", semantics: "shortened_map_link", issues: [] } };
  original.payloadSha256 = createHash("sha256").update(rawUrl).digest("hex");
  await pool.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
    VALUES($1,$2,$3,'qr_observations_v1','fixture','1',$4::jsonb)`, [originalArtifactId, source.runId, source.pageId, JSON.stringify({ items: [original] })]);
  const request = { schemaVersion: "rockingest-qr-capture-request.v1", sourceArtifactId: originalArtifactId, itemIndex: 0,
    sourceDocumentId: source.documentId, sourcePageId: source.pageId, ingestionRunId: source.runId, requestedUrl: rawUrl, payloadSha256: original.payloadSha256 };
  await pool.query(`INSERT INTO qr_capture_requests(id,qr_artifact_id,qr_item_index,source_document_id,source_page_id,ingestion_run_id,request_json)
    VALUES($1,$2,0,$3,$4,$5,$6::jsonb)`, [requestId, originalArtifactId, source.documentId, source.pageId, source.runId, JSON.stringify(request)]);
  await pool.query("UPDATE qr_capture_requests SET state='running',attempt_count=1,claim_token=$2,lease_expires_at=now()+interval '5 minutes' WHERE id=$1", [requestId, randomUUID()]);
  const finalUrl = cameraOnly ? "https://www.google.com/maps/@38.8,-9,12z" : "https://maps.google.com/?q=38.8,-9";
  const manifest = { schemaVersion: "rockingest-qr-capture-evidence.v1", captureVersion: "qr-map-capture-v1", requestId, attemptNumber: 1, request,
    responses: [{ url: rawUrl, status: 302, headers: { location: finalUrl } }, { url: finalUrl, status: 200, headers: { "content-type": "text/html" } }],
    redirectChain: [rawUrl, finalUrl], finalUrl, responseSha256: evidenceHash("immutable response fixture"), responseStoragePath: "/isolated/qr-response.html", responseBytes: 10,
    failure: null, policy: { allowedHosts: ["maps.app.goo.gl", "maps.google.com", "www.google.com"], maxRedirects: 5, maxResponseBytes: 8388608, maxFetchSeconds: 300,
      networkPolicy: "existing-public-dns-and-connected-peer-validation", browserCredentials: false, cookies: false } };
  const captureEvidence = { requestId, attemptId, manifestSha256: evidenceHash(manifest), responseSha256: manifest.responseSha256, redirectChain: manifest.redirectChain, finalUrl };
  const coordinate = { kind: "coordinate", rawPayload: finalUrl, sourceText: finalUrl, status: cameraOnly ? "unresolved" : "coordinate_candidate",
    semantics: cameraOnly ? "camera_center" : "explicit_pin", datum: "WGS84", axisOrder: "longitude_latitude", coordinates: [-9, 38.8], issues: [], captureEvidence };
  const payload = { schemaVersion: "qr_capture_observation_v1", sourceDocumentId: source.documentId, sourcePageId: source.pageId, ingestionRunId: source.runId,
    originalQrArtifactId: originalArtifactId, originalQrItemIndex: 0, captureRequestId: requestId, captureAttemptId: attemptId, items: [coordinate], captureEvidence, failure: null };
  await pool.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
    VALUES($1,$2,$3,'qr_capture_observation_v1','bounded-qr-capture','qr-map-capture-v1',$4::jsonb)`, [artifactId, source.runId, source.pageId, JSON.stringify(payload)]);
  await pool.query(`INSERT INTO qr_capture_attempts(id,request_id,attempt_number,state,artifact_id,capture_manifest_sha256,capture_manifest_storage_path,capture_json)
    VALUES($1,$2,1,'succeeded',$3,$4,'/isolated/qr-manifest.json',$5::jsonb)`, [attemptId, requestId, artifactId, captureEvidence.manifestSha256, JSON.stringify(manifest)]);
  await pool.query("UPDATE qr_capture_requests SET state='succeeded',result_artifact_id=$2,claim_token=NULL,lease_expires_at=NULL WHERE id=$1", [requestId, artifactId]);
  return { originalArtifactId, artifactId, original, coordinate, payload, requestId, attemptId };
}

databaseTest("Asset and Mapping stamps bind exact pixels, preserve rejected features and become stale transitively", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool);
  try {
    const source = await fixture(pool); const asset = await assetFixture(pool, source);
    const request = { requestId: randomUUID(), subjectKind: "topo_asset", payload: asset.payload, dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Review exact source crop" };
    await assert.rejects(subjects.create(actor, request), /canonical pixel attestation/);
    await asset.attest();
    const image = await approve(subjects, await subjects.create(actor, request));
    const mapping = await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_mapping",
      payload: { schemaVersion: "rockingest-topo-mapping.v1", assetSubjectId: image.subjectId, assetStampId: image.stamp!.id,
        features: [{ id: "leader-line", polylines: [[[0.1, 0.1], [0.9, 0.9]]], displayLabel: "", citationIds: [source.citationId], componentConfidences: {}, disposition: "unresolved" }] },
      dependencies: [{ subjectId: image.subjectId, revision: image.revision, stampId: image.stamp!.id }], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Review every detected component" });
    await assert.rejects(subjects.revise(actor, mapping.subjectId, { requestId: randomUUID(), expectedRevision: 1, payload: { ...mapping.payload, features: [] },
      dependencies: mapping.dependencies, sourceDocumentIds: mapping.sourceDocumentIds, citationIds: mapping.citationIds, reason: "Erase component" }), /explicit rejected, accepted or unresolved/);
    const rejected = await subjects.revise(actor, mapping.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...mapping.payload, features: (mapping.payload.features as Record<string, unknown>[]).map((feature) => ({ ...feature, disposition: "rejected" })) },
      dependencies: mapping.dependencies, sourceDocumentIds: mapping.sourceDocumentIds, citationIds: mapping.citationIds, reason: "Confirmed leader line is not a climbing route" });
    const stamped = await approve(subjects, rejected); await assertCurrentSubjectStamp(pool, stamped.subjectId, stamped.stamp!.id);
    await subjects.stamp(actor, image.subjectId, { requestId: randomUUID(), expectedRevision: 1, expectedDependencySha256: image.dependencySha256,
      decision: "return", reason: "Recheck original source crop" });
    await assert.rejects(assertCurrentSubjectStamp(pool, stamped.subjectId, stamped.stamp!.id), /no longer current/);
    const readiness = await sourceReviewReadiness(pool, [source.documentId]);
    assert.equal(readiness[0]!.complete, false); assert.ok(readiness[0]!.stale > 0);
    await assert.rejects(pool.query("UPDATE source_asset_pixel_attestations SET canonical_pixel_sha256=$2 WHERE source_asset_id=$1", [asset.assetId, "0".repeat(64)]), /immutable/);
  } finally { await pool.end(); }
});

databaseTest("visual legends and unnamed walking observations import with exact OCR provenance and edition scope", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const visualAsset = await assetFixture(pool, source); await visualAsset.attest();
    const stampedAsset = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", payload: visualAsset.payload,
      dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Verify the exact isolated OCR crop" }));
    const assetDependency = { subjectId: stampedAsset.subjectId, revision: stampedAsset.revision, stampId: stampedAsset.stamp!.id };
    const reviewId = randomUUID(); const crop = visualAsset.payload.sha256; const regionId = "legend-region";
    await pool.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,prompt_version,status)
      VALUES($1,$2,$3,$4,'codex','fixture','reviewed')`, [reviewId, source.runId, source.documentId, source.pageId]);
    await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'ocr_region_set_v2','fixture','1',$3::jsonb)`, [source.runId, source.pageId, JSON.stringify({ regions: [{ regionId, cropSha256: crop, boundingBox: { x: 0, y: 0, width: 1, height: 1 } }] })]);
    const provenance = { sourceDocumentId: source.documentId, sourcePageId: source.pageId, cropSha256: crop, boundingBox: { x: 0.1, y: 0.1, width: 0.3, height: 0.2 },
      runtimeReviewId: reviewId, regionId, extractionVersion: "fixture", origin: "codex_proposed", citationIds: [] };
    const sourceWording = `15 minutos ${"source observation ".repeat(700)}`.trim();
    const items = [{ id: "walk", kind: "attribute", subjectName: "", sourceWording, attribute: "walking_duration", value: 15, unit: "minutes", disposition: "unresolved", provenance }];
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'guidebook_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ sourceDocumentId: source.documentId, sourcePageId: source.pageId, items })])).rows[0].id;
    const input = { requestId: randomUUID() };
    await assert.rejects(place.importArtifact(actor, artifact, input), /every source page OCR adjudication/);
    await pool.query(`INSERT INTO ocr_adjudications(ingestion_run_id,source_document_id,source_page_id,region_id,runtime_review_id,sequence,action,crop_sha256,payload)
      VALUES($1,$2,$3,$4,$5,1,'suppress',$6,'{}')`, [source.runId, source.documentId, source.pageId, regionId, reviewId, crop]);
    await reviewedFixture(pool,source.runId);
    const imported = await place.importArtifact(actor, artifact, input);
    const observation = (imported.subjects as ReviewSubject[])[0]!;
    const item = (observation.payload.observations as Record<string, unknown>[])[0]!;
    assert.equal(item.subjectName, null); assert.equal(item.disposition, "unresolved");
    assert.equal(item.sourceWording, sourceWording);
    assert.deepEqual((item.provenance as Record<string, unknown>).boundingBox, [0.1, 0.1, 0.3, 0.2]);
    assert.equal((item.provenance as Record<string, unknown>).editionAssertionId, source.editionId);
    assert.equal((item.provenance as Record<string, unknown>).assetId, visualAsset.assetId);
    assert.ok(observation.publicationIssues.includes("visual_asset_stamp_required"));
    await assert.rejects(approve(subjects, observation), /visual_asset_stamp_required/);
    const boundImport = await place.importArtifact(actor, artifact, { requestId: randomUUID(), assetSubjectId: stampedAsset.subjectId, assetStampId: stampedAsset.stamp!.id });
    assert.deepEqual((boundImport.subjects as ReviewSubject[])[0]!.dependencies, [assetDependency]);
    assert.deepEqual(boundImport.itemIds, imported.itemIds);
    assert.equal((await pool.query("SELECT origin FROM place_evidence_items WHERE id=$1", [(imported.itemIds as string[])[0]])).rows[0].origin, "codex_proposed");
    await assert.rejects(subjects.revise(actor, observation.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...observation.payload, observations: [{ ...item, disposition: "accepted" }] }, dependencies: [], sourceDocumentIds: observation.sourceDocumentIds,
      citationIds: observation.citationIds, reason: "Missing source context" }), /Accepted observations require|Walking duration needs/);
    await assert.rejects(subjects.revise(actor, observation.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...observation.payload, observations: [{ ...item, provenance: { ...(item.provenance as Record<string, unknown>), cropSha256: "0".repeat(64) } }] },
      dependencies: [], sourceDocumentIds: observation.sourceDocumentIds, citationIds: observation.citationIds, reason: "Tampered visual crop" }), /immutable cited crop/);
    const legendArtifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'legend_hypotheses_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ items: [{ kind: "legend", id: "legend", provenance,
        symbols: [{ id: "parking", shape: "P", colours: ["blue"], label: "Parking", meaning: "Parking present", category: "facility", state: "active", truthValue: "true", disposition: "unresolved", citationIds: [] }] }] })])).rows[0].id;
    const legend = ((await place.importArtifact(actor, legendArtifact, { requestId: randomUUID(), assetSubjectId: stampedAsset.subjectId, assetStampId: stampedAsset.stamp!.id })).subjects as ReviewSubject[])[0]!;
    assert.equal(legend.subjectKind, "legend"); assert.equal(legend.payload.sourceWorkId, source.workId);
    assert.ok(legend.publicationIssues.includes("unresolved_legend_symbol"));
    const acceptedLegend = await approve(subjects, await subjects.revise(actor, legend.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...legend.payload, symbols: (legend.payload.symbols as Record<string, unknown>[]).map((symbol) => ({ ...symbol, disposition: "accepted" })) },
      dependencies: legend.dependencies, sourceDocumentIds: legend.sourceDocumentIds, citationIds: legend.citationIds, reason: "Verified printed symbol meaning" }));
    const other = await fixture(pool);
    await assert.rejects(subjects.create(actor, { requestId: randomUUID(), subjectKind: "place_observation", payload: {
      schemaVersion: "rockingest-place-observations.v1", observations: [{ id: "parking", kind: "pictogram", subjectName: "Different edition", sourceWording: "P",
        criterion: "Parking", value: "true", disposition: "accepted", legend: { subjectId: legend.subjectId, revision: acceptedLegend.revision, stampId: acceptedLegend.stamp!.id, symbolId: "parking" },
        provenance: { sourceDocumentId: other.documentId, sourceWorkId: other.workId, editionAssertionId: other.editionId, extractionVersion: "fixture",
          origin: "human_corrected", citationIds: [other.citationId] } }] },
    dependencies: [{ subjectId: legend.subjectId, revision: acceptedLegend.revision, stampId: acceptedLegend.stamp!.id }], sourceDocumentIds: [other.documentId],
    citationIds: [other.citationId], reason: "Attempt to reuse another edition's legend" }), /outside its declared edition and section/);
  } finally { await pool.end(); }
});

databaseTest("visual interpretation approval requires exact current asset approval and cannot erase its source locator", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool);
  try {
    const source = await fixture(pool);
    const createAsset = async () => {
      const asset = await assetFixture(pool, source); await asset.attest();
      return approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", payload: asset.payload,
        dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Verify immutable isolated raster bytes" }));
    };
    const asset = await createAsset(); const wrongAsset = await createAsset();
    const binding = (value: ReviewSubject) => ({ subjectId: value.subjectId, revision: value.revision, stampId: value.stamp!.id });
    const provenance = { sourceDocumentId: source.documentId, sourcePageId: source.pageId, sourceWorkId: source.workId,
      editionAssertionId: source.editionId, assetId: asset.payload.assetId, cropSha256: asset.payload.sha256,
      extractionVersion: "human-visual-fixture", origin: "human_corrected", citationIds: [source.citationId] };
    const approved: ReviewSubject[] = [];
    for (const subjectKind of ["legend", "place_observation"] as const) {
      const payload = subjectKind === "legend" ? { schemaVersion: "rockingest-legend.v1", sourceWorkId: source.workId, editionAssertionId: source.editionId,
        provenance, symbols: [{ id: "rock", shape: "G", colours: [], label: "Granite", meaning: "Granite", category: "rock", state: "active", disposition: "accepted", citationIds: [source.citationId] }] }
        : { schemaVersion: "rockingest-place-observations.v1", observations: [{ id: "rock", kind: "attribute", attribute: "rock", subjectName: "Fixture crag", sourceWording: "Granite",
          value: "granite", disposition: "accepted", provenance }] };
      const create = (dependencies: ReviewSubject["dependencies"]) => subjects.create(actor, { requestId: randomUUID(), subjectKind, payload,
        dependencies, sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Review source-attributed visual interpretation" });
      const draft = await create([]);
      assert.ok((await subjects.get(draft.subjectId)).publicationIssues.includes("visual_asset_stamp_required"));
      await assert.rejects(approve(subjects, draft), /visual_asset_stamp_required/);
      await assert.rejects(approve(subjects, await create([binding(wrongAsset)])), /visual_asset_stamp_required/);
      await assert.rejects(approve(subjects, await create([{ subjectId: asset.subjectId, revision: asset.revision }])), /visual_asset_stamp_required/);
      const revision = await subjects.revise(actor, draft.subjectId, { requestId: randomUUID(), expectedRevision: draft.revision,
        payload, dependencies: [binding(asset)], sourceDocumentIds: draft.sourceDocumentIds, citationIds: draft.citationIds, reason: "Bind the verified exact source raster" });
      const stamped = await approve(subjects, revision); approved.push(stamped);
      assert.equal(stamped.publicationIssues.includes("visual_asset_stamp_required"), false);
      assert.equal((await assertCurrentSubjectStamp(pool, stamped.subjectId, stamped.stamp!.id)).revision, revision.revision);
      const { assetId: _assetId, cropSha256: _cropSha256, ...strippedProvenance } = provenance;
      const stripped = subjectKind === "legend" ? { ...payload, provenance: strippedProvenance }
        : { ...payload, observations: (payload.observations as Record<string, unknown>[]).map((item) => ({ ...item, provenance: strippedProvenance })) };
      await assert.rejects(subjects.revise(actor, stamped.subjectId, { requestId: randomUUID(), expectedRevision: stamped.revision, payload: stripped,
        dependencies: [], sourceDocumentIds: stamped.sourceDocumentIds, citationIds: stamped.citationIds, reason: "Attempt to remove protected raster attribution" }), /immutable visual source locator/);
    }
    await subjects.stamp(actor, asset.subjectId, { requestId: randomUUID(), expectedRevision: asset.revision,
      expectedDependencySha256: asset.dependencySha256, decision: "return", reason: "Recheck the exact source crop and permission" });
    for (const interpretation of approved) {
      assert.equal((await subjects.get(interpretation.subjectId)).stale, true);
      await assert.rejects(assertCurrentSubjectStamp(pool, interpretation.subjectId, interpretation.stamp!.id), /no longer current/);
      assert.equal((await pool.query("SELECT count(*)::int AS n FROM review_subject_stamps WHERE subject_id=$1", [interpretation.subjectId])).rows[0].n, 1);
    }
  } finally { await pool.end(); }
});

databaseTest("unknown observations remain visible and never count as publishable; boolean meaning follows its stamped legend", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool);
  try {
    const source = await fixture(pool);
    const provenance = { sourceDocumentId: source.documentId, sourceWorkId: source.workId, editionAssertionId: source.editionId,
      extractionVersion: "human-source-reading-fixture", origin: "human_corrected", citationIds: [source.citationId] };
    const payload = { schemaVersion: "rockingest-place-observations.v1", observations: [{ id: "rock", kind: "attribute", attribute: "rock", subjectName: "Source crag",
      sourceWording: "The source does not establish the rock type", value: null, disposition: "accepted", provenance }] };
    const unknown = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "place_observation", payload,
      dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Record the source's explicit lack of a known value" }));
    assert.equal((unknown.payload.observations as Record<string, unknown>[])[0]!.value, null);
    assert.ok(unknown.publicationIssues.includes("unknown_attribute"));
    await assert.rejects(assertCurrentSubjectStamp(pool, unknown.subjectId, unknown.stamp!.id), /unknown_attribute/);
    const blocked = (await sourceReviewReadiness(pool, [source.documentId]))[0]!;
    assert.equal(blocked.blocked, 1); assert.equal(blocked.complete, false); assert.equal(blocked.currentApprovedPublishable, 0); assert.equal(blocked.pendingPublication, 0);
    const corrected = await approve(subjects, await subjects.revise(actor, unknown.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...payload, observations: [{ ...payload.observations[0], value: "granite", sourceWording: "The cited correction explicitly identifies granite" }] },
      dependencies: [], sourceDocumentIds: unknown.sourceDocumentIds, citationIds: unknown.citationIds, reason: "Correct only from the explicit cited source reading" }));
    assert.deepEqual(corrected.publicationIssues, []);
    const ready = (await sourceReviewReadiness(pool, [source.documentId]))[0]!;
    assert.equal(ready.currentApprovedPublishable, 1); assert.equal(ready.pendingPublication, 1); assert.equal(ready.publicationComplete, false);
    const legend = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "legend",
      payload: { schemaVersion: "rockingest-legend.v1", sourceWorkId: source.workId, editionAssertionId: source.editionId, provenance,
        symbols: [{ id: "parking", shape: "P", colours: [], label: "Parking", meaning: "Parking is explicitly present", category: "facility", state: "active", truthValue: "true", disposition: "accepted", citationIds: [source.citationId] }] },
      dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Confirm the cited legend definition" }));
    const legendBinding = { subjectId: legend.subjectId, revision: legend.revision, stampId: legend.stamp!.id, symbolId: "parking" };
    const createBoolean = (value: boolean) => subjects.create(actor, { requestId: randomUUID(), subjectKind: "place_observation",
      payload: { ...payload, observations: [{ ...payload.observations[0], attribute: "facilities", value, sourceWording: "P", legend: legendBinding }] },
      dependencies: [{ subjectId: legend.subjectId, revision: legend.revision, stampId: legend.stamp!.id }], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Interpret the exact source legend symbol" });
    await assert.rejects(createBoolean(false), /Boolean interpretation must follow the source legend/);
    assert.deepEqual((await createBoolean(true)).publicationIssues, []);
  } finally { await pool.end(); }
});

databaseTest("geographic acceptance binds the completed worker artifact and refuses changed metrics or image geometry", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const raster = await assetFixture(pool, source); await raster.attest();
    const asset = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", payload: raster.payload,
      dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Reviewed source map asset" }));
    const map = await subjects.create(actor, { requestId: randomUUID(), subjectKind: "access_map", payload: {
      schemaVersion: "rockingest-access-map.v1", assetSubjectId: asset.subjectId, assetStampId: asset.stamp!.id, state: "image_only",
      features: [{ id: "parking", kind: "parking", imageGeometry: { type: "Point", coordinates: [0.25, 0.25] }, label: "P", disposition: "accepted", citationIds: [source.citationId] },
        { id: "road", kind: "road", imageGeometry: { type: "LineString", coordinates: [[0.1, 0.1], [0.2, 0.2]] }, label: "Road", disposition: "accepted", citationIds: [source.citationId] }] },
    dependencies: [{ subjectId: asset.subjectId, revision: 1, stampId: asset.stamp!.id }], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Confirmed printed parking symbol" });
    const anchors = [
      { id: "a", pixel: [0, 0], role: "fit", projectedCoordinates: [500000, 4300000] },
      { id: "b", pixel: [1000, 0], role: "fit", projectedCoordinates: [501000, 4300000] },
      { id: "c", pixel: [0, 1000], role: "fit", projectedCoordinates: [500000, 4301000] },
      { id: "check", pixel: [250, 250], role: "check", projectedCoordinates: [500250, 4300250] }
    ].map((anchor) => ({ ...anchor, coordinates: [-9, 38.8], crs: "EPSG:4326", reference: `Independent surveyed fixture ${anchor.id}`, uncertaintyMeters: 1 }));
    const input = { requestId: randomUUID(), expectedRevision: 1, assetId: raster.assetId, sourcePrecisionMeters: 1,
      anchors: anchors.map(({ projectedCoordinates: _projected, ...anchor }) => anchor) };
    await assert.rejects(place.createGeoreferenceJob(actor, map.subjectId, { ...input, uncertaintyMeters: 0 }), /Unrecognized key/);
    const job = await place.createGeoreferenceJob(actor, map.subjectId, input);
    await assert.rejects(place.importGeoreferenceJob(actor, map.subjectId, String(job.id), { requestId: randomUUID(), expectedRevision: 1 }), /not completed successfully/);
    const georeferencing = { schemaVersion: "rockingest-affine-georeference.v1", state: "georeference_proposed", sourceCrs: "IMAGE_PIXELS", targetCrs: "EPSG:4326", fitCrs: "EPSG:32629",
      axisOrder: "longitude_latitude", anchors: anchors.map((anchor) => ({ ...anchor, reviewerUserId: actor.topomareUserId })),
      coefficients: [1, 0, 500000, 0, 1, 4300000], validityExtent: [[0, 0], [1000, 0], [0, 1000]],
      fitResidualsMeters: ["a", "b", "c"].map((anchorId) => ({ anchorId, error: 0 })), independentCheckErrorsMeters: [{ anchorId: "check", error: 0 }],
      sourcePrecisionMeters: 1, uncertaintyMeters: 2, toleranceMeters: 10, engine: { fixture: "bounded worker output" }, issues: [] };
    const output = { schemaVersion: "affine_georeference_v1", sourceDocumentId: source.documentId, sourcePageId: source.pageId, subjectId: map.subjectId,
      expectedRevision: 1, computationJobId: job.id, georeferencing, geographicFeatures: [{ featureId: "parking", geometry: { type: "Point", coordinates: [-9, 38.8] }, uncertaintyMeters: 2 },
        { featureId: "road", geometry: { type: "LineString", coordinates: [[-9, 38.8], [-8.999, 38.801]] }, uncertaintyMeters: 2 }] };
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'affine_georeference_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify(output)])).rows[0].id;
    await pool.query("UPDATE evidence_computation_jobs SET state='succeeded',artifact_id=$2,attempt_count=1,completed_at=clock_timestamp() WHERE id=$1", [job.id, artifact]);
    const proposed = await place.importGeoreferenceJob(actor, map.subjectId, String(job.id), { requestId: randomUUID(), expectedRevision: 1 });
    assert.equal(proposed.payload.state, "georeference_proposed"); assert.ok(proposed.publicationIssues.includes("georeference_not_accepted"));
    const acceptedPayload = { ...proposed.payload, state: "georeference_accepted", georeferencing: { ...(proposed.payload.georeferencing as Record<string, unknown>), state: "georeference_accepted" } };
    const revision = { requestId: randomUUID(), expectedRevision: 2, payload: acceptedPayload, dependencies: proposed.dependencies,
      sourceDocumentIds: proposed.sourceDocumentIds, citationIds: proposed.citationIds, reason: "Independent checks reviewed within ten metres" };
    await assert.rejects(subjects.revise(actor, map.subjectId, { ...revision, payload: { ...acceptedPayload,
      georeferencing: { ...acceptedPayload.georeferencing, uncertaintyMeters: 0 } } }), /exact bounded worker output/);
    await assert.rejects(subjects.revise(actor, map.subjectId, { ...revision, payload: { ...acceptedPayload,
      features: (proposed.payload.features as Record<string, unknown>[]).map((feature) => ({ ...feature, imageGeometry: { type: "Point", coordinates: [0.3, 0.3] } })) } }), /geometry changed since computation/);
    const accepted = await approve(subjects, await subjects.revise(actor, map.subjectId, revision));
    await assertCurrentSubjectStamp(pool, map.subjectId, accepted.stamp!.id);
    const selection = { requestId: randomUUID(), expectedRevision: accepted.revision, mapStampId: accepted.stamp!.id, featureIds: ["parking", "road"] };
    const selected = await place.createGeographicFeatures(actor, map.subjectId, selection);
    const draft = (selected.subjects as ReviewSubject[])[0]!;
    assert.equal(draft.payload.disposition, "unresolved"); assert.equal(draft.stamp, null);
    assert.equal((selected.issues as Array<{ code: string }>)[0]!.code, "unsupported_geographic_meaning");
    assert.deepEqual(draft.payload.geometry, output.geographicFeatures[0]!.geometry);
    assert.deepEqual(await place.createGeographicFeatures(actor, map.subjectId, selection), selected);
    await assert.rejects(place.createGeographicFeatures(actor, map.subjectId, { ...selection, requestId: randomUUID(), geometry: { type: "Point", coordinates: [0, 0] } }), /Unrecognized key/);
    const point = await subjects.create(actor, { requestId: randomUUID(), subjectKind: "geographic_feature", payload: {
      schemaVersion: "rockingest-geographic-feature.v1", kind: "parking", label: "Parking", origin: "accepted_map_transform", crs: "EPSG:4326", axisOrder: "longitude_latitude",
      geometry: output.geographicFeatures[0]!.geometry, uncertaintyMeters: 2, mapSubjectId: map.subjectId, mapRevision: accepted.revision, mapStampId: accepted.stamp!.id,
      mapFeatureId: "parking", verifiedExplicitCoordinates: false, disposition: "accepted", provenance: { sourceDocumentId: source.documentId, sourcePageId: source.pageId,
        sourceWorkId: source.workId, editionAssertionId: source.editionId, extractionArtifactId: artifact, extractionVersion: "fixture", origin: "deterministic", citationIds: [source.citationId] } },
    dependencies: [{ subjectId: map.subjectId, revision: accepted.revision, stampId: accepted.stamp!.id }], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Reviewed exact transformed parking feature" });
    const stamped = await approve(subjects, point); await assertCurrentSubjectStamp(pool, point.subjectId, stamped.stamp!.id);
    const routeId = randomUUID();
    await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,entity_type,raw_payload,source_citations)
      VALUES($1,$2,$3,'boulder_problem','{"name":{"value":"A route, not the parent place"}}','[]')`, [routeId, source.runId, source.documentId]);
    const route = await approve(subjects, await new ReconciliationService(pool).create(actor, { requestId: randomUUID(), candidateIds: [routeId], reason: "Independent route target fixture" }));
    await assert.rejects(subjects.create(actor, { requestId: randomUUID(), subjectKind: "geographic_feature", payload: { ...point.payload,
      target: { clusterId: route.subjectId, clusterRevision: route.revision, clusterStampId: route.stamp!.id } }, dependencies: [...point.dependencies,
      { subjectId: route.subjectId, revision: route.revision, stampId: route.stamp!.id }], sourceDocumentIds: point.sourceDocumentIds, citationIds: point.citationIds,
    reason: "Attempt to bind geography to a route" }), /reviewed parent place/);
    await assert.rejects(pool.query("UPDATE evidence_computation_jobs SET request_json='{}' WHERE id=$1", [job.id]), /immutable/);
  } finally { await pool.end(); }
});

databaseTest("coordinate interpretation preserves unknown precision and requires independent human verification", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool);
    const observation = { status: "coordinate_candidate", crs: "EPSG:4326", axisOrder: "longitude_latitude", semantics: "destination", coordinates: [-9, 38.8], issues: [] };
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'coordinate_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ items: [observation] })])).rows[0].id;
    const awaitingImport = (await sourceReviewReadiness(pool, [source.documentId]))[0]!;
    assert.equal(awaitingImport.pendingEvidenceImports, 1); assert.equal(awaitingImport.complete, false);
    const imported = await place.importArtifact(actor, artifact, { requestId: randomUUID() });
    assert.equal((await sourceReviewReadiness(pool, [source.documentId]))[0]!.uninterpretedEvidenceItems, 1);
    const draft = await place.createCoordinateInterpretation(actor, (imported.itemIds as string[])[0]!, { requestId: randomUUID(), kind: "parking", label: "Printed parking point", reason: "Explicit source destination selected" });
    assert.equal(draft.payload.uncertaintyMeters, null); assert.equal(draft.payload.disposition, "unresolved"); assert.equal(draft.stamp, null);
    assert.ok(draft.publicationIssues.includes("explicit_coordinate_verification_required"));
    const revision = { requestId: randomUUID(), expectedRevision: 1, dependencies: draft.dependencies, sourceDocumentIds: draft.sourceDocumentIds,
      citationIds: draft.citationIds, reason: "Compared source destination with independent survey" };
    await assert.rejects(subjects.revise(actor, draft.subjectId, { ...revision, payload: { ...draft.payload, disposition: "accepted" } }), /measured uncertainty within ten metres/);
    const accepted = await subjects.revise(actor, draft.subjectId, { ...revision, payload: { ...draft.payload, disposition: "accepted", uncertaintyMeters: 2,
      verifiedExplicitCoordinates: true, explicitVerification: { sourcePrecisionMeters: 1, coordinates: [-9, 38.8], reference: "Independent survey fixture", uncertaintyMeters: 1 } } });
    const stamped = await approve(subjects, accepted); await assertCurrentSubjectStamp(pool, draft.subjectId, stamped.stamp!.id);
    assert.equal((await pool.query("SELECT disposition FROM place_interpretation_revision_items WHERE subject_id=$1 AND revision=2", [draft.subjectId])).rows[0].disposition, "accepted");
  } finally { await pool.end(); }
});

databaseTest("undecodable raw evidence can be explicitly rejected without inventing geography or publication", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const raw = { status: "undecodable", detectorVersion: "fixture", cropSha256: evidenceHash("unreadable QR") };
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'qr_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ items: [raw] })])).rows[0].id;
    const imported = await place.importArtifact(actor, artifact, { requestId: randomUUID() }); const itemId = (imported.itemIds as string[])[0]!;
    const rejected = await place.dismissItem(actor, itemId, { requestId: randomUUID(), reason: "No recoverable coordinates; reviewed as unreadable source evidence" });
    assert.equal(rejected.stamp, null); assert.equal((rejected.payload.observations as Array<{ disposition: string }>)[0]!.disposition, "rejected");
    await approve(subjects, rejected);
    const readiness = (await sourceReviewReadiness(pool, [source.documentId]))[0]!;
    assert.equal(readiness.complete, true); assert.equal(readiness.publicationComplete, true); assert.equal(readiness.currentApprovedPublishable, 0);
    assert.deepEqual((await pool.query("SELECT payload_json FROM place_evidence_items WHERE id=$1", [itemId])).rows[0].payload_json, raw);
    await assert.rejects(place.dismissItem(actor, itemId, { requestId: randomUUID(), reason: "Duplicate conflicting interpretation" }), /existing linked interpretation/);
  } finally { await pool.end(); }
});

databaseTest("readiness continuation completes 1200 current subjects and restarts on a human dependency change", async (t) => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool);
  try {
    const source = await fixture(pool); const raster = await assetFixture(pool, source); await raster.attest();
    const asset = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", payload: raster.payload, dependencies: [],
      sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Readiness performance fixture" }));
    const ids = Array.from({ length: 1199 }, () => randomUUID());
    await pool.query("INSERT INTO review_subjects(id,subject_kind) SELECT unnest($1::uuid[]),'topo_asset'", [ids]);
    await pool.query(`INSERT INTO review_subject_revisions(subject_id,revision,payload_json,dependencies_json,source_document_ids,citation_ids,evidence_context_json,
      dependency_sha256,origin,actor_topomare_user_id,reason) SELECT id,1,r.payload_json,r.dependencies_json,r.source_document_ids,r.citation_ids,r.evidence_context_json,
      r.dependency_sha256,'machine',NULL,'Readiness cardinality fixture' FROM unnest($1::uuid[]) id CROSS JOIN review_subject_revisions r WHERE r.subject_id=$2 AND r.revision=1`, [ids, asset.subjectId]);
    await pool.query(`INSERT INTO review_subject_stamps(subject_id,revision,dependencies_sha256,reviewer_topomare_user_id,decision)
      SELECT id,1,$2,$3,'approve' FROM unnest($1::uuid[]) id`, [ids, asset.dependencySha256, actor.topomareUserId]);
    const started = performance.now(); const cache = createSourceReviewReadinessCache(pool, { ttlMs: 0 });
    let current = await cache.get([source.documentId]);
    assert.equal(current.sources[0]!.totalSubjects, 1200); assert.ok(current.sources[0]!.checkedSubjects <= 500);
    assert.equal(current.status, "truncated"); assert.equal(current.sources[0]!.complete, false);
    let pages = 1; let prior = current.sources[0]!.checkedSubjects;
    const generation = await sourceReviewGeneration(pool);
    await pool.query("UPDATE reconciliation_coordinator_state SET updated_at=clock_timestamp() WHERE singleton");
    assert.equal(await sourceReviewGeneration(pool), generation, "Operational cursor writes must not prevent continuation");
    while (current.status === "truncated" && pages < 10) {
      current = await cache.get([source.documentId]); pages += 1;
      assert.ok(current.sources[0]!.checkedSubjects > prior && current.sources[0]!.checkedSubjects - prior <= 500);
      prior = current.sources[0]!.checkedSubjects;
    }
    assert.equal(current.status, "current"); assert.equal(current.sources[0]!.currentApproved, 1200);
    assert.equal(current.sources[0]!.complete, true); assert.equal(current.sources[0]!.publicationComplete, true);
    t.diagnostic(`1200 stamped asset subjects inspected in ${pages} bounded pages and ${Math.round(performance.now() - started)}ms`);
    cache.invalidate(); await cache.get([source.documentId]);
    const firstSubjectId = [...ids, asset.subjectId].sort()[0]!;
    const firstSubject = await subjects.get(firstSubjectId);
    await subjects.stamp(actor, firstSubjectId, { requestId: randomUUID(), expectedRevision: firstSubject.revision,
      expectedDependencySha256: firstSubject.dependencySha256, decision: "return", reason: "Recheck one source raster while a readiness pass is in progress" });
    current = await cache.get([source.documentId]); assert.ok(current.sources[0]!.checkedSubjects <= 500);
    assert.equal(current.sources[0]!.pending, 1); assert.equal(current.sources[0]!.complete, false);
    for (let page = 0; current.status === "truncated" && page < 10; page += 1) current = await cache.get([source.documentId]);
    assert.equal(current.status, "current"); assert.equal(current.sources[0]!.checkedSubjects, 1200);
    assert.equal(current.sources[0]!.currentApproved, 1199); assert.equal(current.sources[0]!.pending, 1); assert.equal(current.sources[0]!.complete, false);
  } finally { await pool.end(); }
});

databaseTest("evidence items link only current interpretation revisions with visible bounded truncation", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool);
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'coordinate_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId,
      JSON.stringify({ items: [{ status: "coordinate_candidate", datum: "WGS84", axisOrder: "longitude_latitude", coordinates: [-9, 38.8], issues: [] }] })])).rows[0].id;
    const itemId = ((await place.importArtifact(actor, artifact, { requestId: randomUUID() })).itemIds as string[])[0]!;
    const empty = (await listPlaceEvidenceItems(pool, source.documentId)).items[0]!;
    assert.deepEqual(empty.interpretations, []); assert.equal(empty.interpretationsTruncated, false);
    const draft = await place.createCoordinateInterpretation(actor, itemId, { requestId: randomUUID(), kind: "parking", label: "Source parking", reason: "Review destination" });
    await subjects.revise(actor, draft.subjectId, { requestId: randomUUID(), expectedRevision: 1, payload: { ...draft.payload, disposition: "rejected" },
      sourceDocumentIds: draft.sourceDocumentIds, citationIds: draft.citationIds, dependencies: draft.dependencies, reason: "Location does not identify the source parking" });
    const current = (await listPlaceEvidenceItems(pool, source.documentId, 1, 0)).items[0]!;
    assert.deepEqual(current.interpretations, [{ subjectId: draft.subjectId, subjectKind: "geographic_feature", revision: 2, disposition: "rejected" }]);
    assert.equal((await listPlaceEvidenceItems(pool, source.documentId, 1, 1)).items.length, 0);
    const ids = Array.from({ length: 11 }, () => randomUUID());
    await pool.query("INSERT INTO review_subjects(id,subject_kind) SELECT unnest($1::uuid[]),'geographic_feature'", [ids]);
    await pool.query(`INSERT INTO review_subject_revisions(subject_id,revision,payload_json,dependencies_json,source_document_ids,citation_ids,evidence_context_json,
      dependency_sha256,origin,actor_topomare_user_id,reason) SELECT id,1,r.payload_json,r.dependencies_json,r.source_document_ids,r.citation_ids,r.evidence_context_json,
      r.dependency_sha256,'machine',NULL,'Bounded navigation fixture' FROM unnest($1::uuid[]) id CROSS JOIN review_subject_revisions r WHERE r.subject_id=$2 AND r.revision=1`, [ids, draft.subjectId]);
    await pool.query("INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) SELECT unnest($1::uuid[]),1,$2,'unresolved'", [ids, itemId]);
    const bounded = (await listPlaceEvidenceItems(pool, source.documentId)).items[0]!;
    assert.equal(bounded.interpretations.length, 10); assert.equal(bounded.interpretationsTruncated, true);
    assert.equal(new Set(bounded.interpretations.map((link) => link.subjectId)).size, 10);
  } finally { await pool.end(); }
});

databaseTest("decoded QR artifacts open exact coordinate drafts while ambiguous payloads remain raw evidence", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const rawPayload = "https://maps.google.com/?q=38.8,-9";
    const location = { schemaVersion: "source-coordinate-v1", rawPayload, status: "coordinate_candidate", semantics: "explicit_pin",
      datum: "WGS84", axisOrder: "longitude_latitude", coordinates: [-9, 38.8], issues: [] };
    const qr = { decoded: true, recipe: "rotation_0", boundingBox: { x: 0.1, y: 0.1, width: 0.2, height: 0.2 }, polygon: [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
      rawPayloadBase64: Buffer.from(rawPayload).toString("base64"), payloadSha256: createHash("sha256").update(rawPayload).digest("hex"), location };
    const bad = [ { ...qr, decoded: false }, { ...qr, payloadSha256: "0".repeat(64) }, { ...qr, location: { ...location, semantics: "camera_center" } },
      { ...qr, location: { ...location, semantics: "search_text" } }, { ...qr, location: { ...location, status: "capture_required", semantics: "shortened_map_link" } },
      { ...qr, location: { ...location, datum: "unknown" } }, { ...qr, location: { ...location, axisOrder: "latitude_longitude" } } ];
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'qr_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ items: [qr, ...bad] })])).rows[0].id;
    const imported = await place.importArtifact(actor, artifact, { requestId: randomUUID() }); const ids = imported.itemIds as string[];
    const request = { requestId: randomUUID(), kind: "parking", label: "Source parking pin", reason: "Source legend identifies this QR destination" };
    const draft = await place.createCoordinateInterpretation(actor, ids[0]!, request);
    assert.equal(draft.payload.coordinateObservationId, ids[0]); assert.equal(draft.payload.uncertaintyMeters, null); assert.equal(draft.stamp, null);
    assert.deepEqual(draft.payload.geometry, { type: "Point", coordinates: [-9, 38.8] });
    assert.deepEqual(await place.createCoordinateInterpretation(actor, ids[0]!, request), draft);
    await assert.rejects(place.createCoordinateInterpretation(actor, ids[0]!, { ...request, requestId: randomUUID() }), /existing linked interpretation/);
    for (const id of ids.slice(1)) await assert.rejects(place.createCoordinateInterpretation(actor, id, { ...request, requestId: randomUUID() }), /decoded explicit destination coordinates/);
    const listed = (await listPlaceEvidenceItems(pool, source.documentId)).items;
    assert.equal(listed.filter((item) => item.coordinateInterpretation.eligible).length, 1);
    const accepted = await subjects.revise(actor, draft.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...draft.payload, disposition: "accepted", uncertaintyMeters: 2, verifiedExplicitCoordinates: true,
        explicitVerification: { sourcePrecisionMeters: 1, coordinates: [-9, 38.8], reference: "Independent surveyed parking fixture", uncertaintyMeters: 1 } },
      dependencies: draft.dependencies, sourceDocumentIds: draft.sourceDocumentIds, citationIds: draft.citationIds, reason: "Independently checked the exact decoded destination" });
    const stamped = await approve(subjects, accepted); await assertCurrentSubjectStamp(pool, stamped.subjectId, stamped.stamp!.id);
    assert.equal((await listPlaceEvidenceItems(pool, source.documentId)).items.find((item) => item.id === ids[0])!.interpretations[0]!.disposition, "accepted");
    assert.deepEqual((await pool.query("SELECT payload_json FROM place_evidence_items WHERE id=$1", [ids[0]])).rows[0].payload_json, qr);
    assert.equal((await sourceReviewReadiness(pool, [source.documentId]))[0]!.uninterpretedEvidenceItems, bad.length);
  } finally { await pool.end(); }
});

databaseTest("map import leaves decoded QR evidence in its separate location review", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const raster = await assetFixture(pool, source); await raster.attest();
    const asset = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", payload: raster.payload,
      dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Reviewed map raster" }));
    const rawPayload = "geo:38.8,-9";
    const qr = { decoded: true, recipe: "original", rawPayloadBase64: Buffer.from(rawPayload).toString("base64"), payloadSha256: createHash("sha256").update(rawPayload).digest("hex"),
      location: { rawPayload, status: "coordinate_candidate", semantics: "explicit_point", datum: "WGS84", axisOrder: "longitude_latitude", coordinates: [-9, 38.8], issues: [] } };
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'access_map_hypothesis_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId,
      JSON.stringify({ sourceDocumentId: source.documentId, assetId: raster.assetId, features: [], qrCodes: [qr] })])).rows[0].id;
    const imported = await place.importArtifact(actor, artifact, { requestId: randomUUID(), assetSubjectId: asset.subjectId, assetStampId: asset.stamp!.id });
    await approve(subjects, imported.subject as ReviewSubject);
    const items = (await listPlaceEvidenceItems(pool, source.documentId)).items;
    assert.equal(items.length, 1); assert.equal(items[0]!.kind, "qr"); assert.deepEqual(items[0]!.interpretations, []);
    assert.equal((await sourceReviewReadiness(pool, [source.documentId]))[0]!.uninterpretedEvidenceItems, 1);
    const point = await place.createCoordinateInterpretation(actor, items[0]!.id, { requestId: randomUUID(), kind: "trailhead", label: "QR trailhead", reason: "Reviewed map panel label" });
    assert.equal(point.subjectKind, "geographic_feature"); assert.equal(point.payload.coordinateObservationId, items[0]!.id);
  } finally { await pool.end(); }
});

databaseTest("topo-match imports preserve source geometry and require explicit current human route choices", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  const reconciliation = new ReconciliationService(pool);
  try {
    const source = await fixture(pool); const raster = await assetFixture(pool, source); await raster.attest();
    const asset = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", payload: raster.payload,
      dependencies: [], sourceDocumentIds: [source.documentId], citationIds: [source.citationId], reason: "Reviewed source topo raster" }));
    const candidateId = randomUUID();
    await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,source_page_id,entity_type,raw_payload,source_citations)
      VALUES($1,$2,$3,$4,'boulder_problem','{"name":{"value":"Visible route"},"sourceIdentity":{"hierarchy":[{"kind":"crag","name":"Source crag"}],"hierarchyCertain":true,"sourceLabel":"1","citationIds":[]}}','[]')`, [candidateId, source.runId, source.documentId, source.pageId]);
    await reviewedFixture(pool,source.runId);
    const cluster = await approve(subjects, await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [candidateId], reason: "Reviewed route identity" }));
    const features = [ { id: "line-one", polylines: [[[0.1, 0.1], [0.2, 0.3]], [[0.3, 0.4], [0.4, 0.6]]], displayLabel: "1", componentConfidences: { stroke: 0.8 }, citationIds: [], disposition: "unresolved" },
      { id: "unknown-line", polylines: [[[0.7, 0.1], [0.9, 0.9]]], displayLabel: "", componentConfidences: {}, citationIds: [], disposition: "unresolved" } ];
    const topoArtifactId = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'topo_hypothesis_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ assetId: raster.assetId, features })])).rows[0].id;
    const target = { clusterId: cluster.subjectId, clusterRevision: cluster.revision, clusterStampId: cluster.stamp!.id };
    const sourceStateSha256 = (await pool.query("SELECT input_sha256 FROM current_reconciliation_source_inputs WHERE ingestion_run_id=$1", [source.runId])).rows[0].input_sha256;
    const hypothesis = { schemaVersion: "topo_match_hypothesis_v1", sourceDocumentId: source.documentId, sourcePageId: source.pageId, ingestionRunId: source.runId,
      assetId: raster.assetId, topoArtifactId, sourceInputSha256: evidenceHash("complete immutable matcher inputs"), sourceStateSha256,
      matches: [{ featureId: "line-one", status: "proposed", candidateIds: [candidateId], sourceCandidateId: candidateId, basis: "exact_source_label", reconciliationTarget: target },
        { featureId: "unknown-line", status: "needs_match_review", candidateIds: [] }] };
    const matchArtifactId = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'topo_match_hypothesis_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify(hypothesis)])).rows[0].id;
    await assert.rejects(place.importArtifact(actor, matchArtifactId, { requestId: randomUUID() }), /exact source topo Asset Stamp/);
    const request = { requestId: randomUUID(), assetSubjectId: asset.subjectId, assetStampId: asset.stamp!.id };
    const imported = await place.importArtifact(actor, matchArtifactId, request); const draft = imported.subject as ReviewSubject;
    assert.deepEqual(await place.importArtifact(actor, matchArtifactId, request), imported);
    assert.equal(draft.payload.matchHypothesisArtifactId, matchArtifactId); assert.equal(draft.stamp, null);
    const importedFeatures = draft.payload.features as Array<Record<string, unknown>>;
    assert.deepEqual(importedFeatures.map((feature) => feature.polylines), features.map((feature) => feature.polylines));
    assert.ok(importedFeatures.every((feature) => feature.disposition === "unresolved" && feature.target === undefined));
    assert.equal(draft.dependencies.length, 1);
    assert.ok((imported.issues as string[]).includes("topo_matches_require_human_target_selection"));
    const chosen = await subjects.revise(actor, draft.subjectId, { requestId: randomUUID(), expectedRevision: 1,
      payload: { ...draft.payload, features: [{ ...importedFeatures[0], disposition: "mapped", target }, { ...importedFeatures[1], disposition: "rejected" }] },
      dependencies: [...draft.dependencies, { subjectId: cluster.subjectId, revision: cluster.revision, stampId: cluster.stamp!.id }],
      sourceDocumentIds: draft.sourceDocumentIds, citationIds: draft.citationIds, reason: "Human confirmed the visible label and rejected the unrelated line" });
    const stamped = await approve(subjects, chosen); await assertCurrentSubjectStamp(pool, stamped.subjectId, stamped.stamp!.id);
    await subjects.stamp(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: cluster.revision, expectedDependencySha256: cluster.dependencySha256,
      decision: "return", reason: "Recheck this proposed route identity" });
    await assert.rejects(place.importArtifact(actor, matchArtifactId, { ...request, requestId: randomUUID() }), /no longer current/);
    await reconciliation.identity(actor, candidateId, { requestId: randomUUID(), expectedRevision: 0,
      identity: { hierarchy: [{ kind: "crag", name: "Source crag" }], hierarchyCertain: true, sourceLabel: "2", citationIds: [source.citationId] }, reason: "Corrected printed label" });
    await assert.rejects(place.importArtifact(actor, matchArtifactId, { ...request, requestId: randomUUID() }), /rerun topo matching/);
  } finally { await pool.end(); }
});

databaseTest("captured short QR links preserve original bytes and exact capture evidence through human interpretation", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const subjects = new ReviewSubjectService(pool); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const captured = await qrCaptureFixture(pool, source);
    const input = { requestId: randomUUID() };
    // The derived artifact is importable before the original QR queue has been opened.
    const imported = await place.importArtifact(actor, captured.artifactId, input);
    assert.deepEqual(await place.importArtifact(actor, captured.artifactId, input), imported);
    assert.equal(imported.subject, null); assert.equal((imported.itemIds as string[]).length, 2);
    const items = (await listPlaceEvidenceItems(pool, source.documentId)).items;
    const parent = items.find((item) => item.kind === "qr")!; const child = items.find((item) => item.kind === "coordinate")!;
    assert.deepEqual(parent.payload, captured.original); assert.equal(child.coordinateInterpretation.eligible, true);
    assert.deepEqual(child.payload, { ...captured.coordinate, originalQrEvidenceItemId: parent.id });
    const originalImport = await place.importArtifact(actor, captured.originalArtifactId, { requestId: randomUUID() });
    assert.deepEqual(originalImport.itemIds, [parent.id]); assert.equal((await listPlaceEvidenceItems(pool, source.documentId)).items.length, 2);
    const storedArtifact = (await pool.query(`SELECT a.*,r.source_document_id FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id WHERE a.id=$1`, [captured.artifactId])).rows[0];
    await assert.rejects(prepareQrCaptureImport(pool, { ...storedArtifact, payload: { ...captured.payload,
      captureEvidence: { ...captured.payload.captureEvidence, responseSha256: "0".repeat(64) } } }), /exact immutable redirect/);
    await assert.rejects(prepareQrCaptureImport(pool, { ...storedArtifact, payload: { ...captured.payload, originalQrArtifactId: randomUUID() } }), /exact successful request/);
    const draft = await place.createCoordinateInterpretation(actor, child.id, { requestId: randomUUID(), kind: "parking", label: "Source QR parking", reason: "Reviewed printed QR label" });
    assert.equal(draft.stamp, null); assert.equal(draft.payload.uncertaintyMeters, null);
    assert.equal(draft.payload.coordinateObservationId, child.id);
    assert.equal((await sourceReviewReadiness(pool, [source.documentId]))[0]!.uninterpretedEvidenceItems, 0);
    const rejected = await subjects.revise(actor, draft.subjectId, { requestId: randomUUID(), expectedRevision: 1, payload: { ...draft.payload, disposition: "rejected" },
      dependencies: [], sourceDocumentIds: draft.sourceDocumentIds, citationIds: draft.citationIds, reason: "Reviewed destination does not represent this parking place" });
    const stamped = await approve(subjects, rejected);
    await assertCurrentSubjectStamp(pool, stamped.subjectId, stamped.stamp!.id);
    const readiness = (await sourceReviewReadiness(pool, [source.documentId]))[0]!;
    assert.equal(readiness.complete, true); assert.equal(readiness.currentApprovedPublishable, 0);
    for (const item of (await listPlaceEvidenceItems(pool, source.documentId)).items) {
      assert.equal(item.interpretations[0]!.subjectId, draft.subjectId); assert.equal(item.interpretations[0]!.revision, 2); assert.equal(item.interpretations[0]!.disposition, "rejected");
    }
    const sealedCitations = (await pool.query("SELECT extraction_artifact_id FROM evidence_citations WHERE id=ANY($1::text[])", [stamped.citationIds])).rows.map((row) => row.extraction_artifact_id);
    assert.ok(sealedCitations.includes(captured.artifactId)); assert.ok(sealedCitations.includes(captured.originalArtifactId));
    await assert.rejects(pool.query("UPDATE qr_capture_attempts SET capture_json='{}' WHERE id=$1", [captured.attemptId]), /immutable/);
  } finally { await pool.end(); }
});

databaseTest("a captured map camera remains unresolved and rejection accounts for both QR observations", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const captured = await qrCaptureFixture(pool, source, true);
    await place.importArtifact(actor, captured.originalArtifactId, { requestId: randomUUID() });
    await place.importArtifact(actor, captured.artifactId, { requestId: randomUUID() });
    const items = (await listPlaceEvidenceItems(pool, source.documentId)).items;
    assert.equal(items.length, 2); assert.ok(items.every((item) => !item.coordinateInterpretation.eligible));
    const child = items.find((item) => item.kind === "coordinate")!;
    await assert.rejects(place.createCoordinateInterpretation(actor, child.id, { requestId: randomUUID(), kind: "parking", label: "Camera only", reason: "Check exact source semantics" }), /explicit destination coordinates/);
    const subject = await place.dismissItem(actor, child.id, { requestId: randomUUID(), reason: "This captured URL positions a map camera and specifies no destination" });
    for (const item of (await listPlaceEvidenceItems(pool, source.documentId)).items) assert.equal(item.interpretations[0]!.subjectId, subject.subjectId);
    assert.equal((await sourceReviewReadiness(pool, [source.documentId]))[0]!.uninterpretedEvidenceItems, 0);
  } finally { await pool.end(); }
});

databaseTest("identical coordinate wording on different source pages retains both locators and reuses exact legacy occurrences", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }); const place = new PlaceEvidenceService(pool);
  try {
    const source = await fixture(pool); const secondPage = randomUUID();
    await pool.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,width,height,text_content) VALUES($1,$2,$3,2,1000,1000,'Repeated coordinate')", [secondPage, source.documentId, source.runId]);
    const coordinate = { sourceText: "38.8 N, 9 W", coordinates: [-9, 38.8], datum: "WGS84", axisOrder: "longitude_latitude", status: "coordinate_candidate", issues: [] };
    const artifacts: string[] = [];
    await reviewedFixture(pool,source.runId);
    for (const pageId of [source.pageId, secondPage]) {
      artifacts.push((await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
        VALUES($1,$2,'coordinate_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, pageId, JSON.stringify({ items: [coordinate] })])).rows[0].id);
    }
    const legacyId = (await pool.query(`INSERT INTO place_evidence_items(source_document_id,source_page_id,extraction_artifact_id,item_kind,schema_version,payload_json,payload_sha256,citation_ids,origin)
      VALUES($1,$2,$3,'coordinate','source-coordinate-v1',$4::jsonb,$5,$6,'deterministic') RETURNING id`, [source.documentId, source.pageId, artifacts[0], JSON.stringify(coordinate), evidenceHash(coordinate), [source.citationId]])).rows[0].id;
    const first = await place.importArtifact(actor, artifacts[0]!, { requestId: randomUUID() });
    const second = await place.importArtifact(actor, artifacts[1]!, { requestId: randomUUID() });
    assert.deepEqual(first.itemIds, [legacyId]); assert.notDeepEqual(first.itemIds, second.itemIds);
    const rows = (await pool.query("SELECT source_page_id,extraction_artifact_id,payload_json FROM place_evidence_items WHERE source_document_id=$1 ORDER BY source_page_id", [source.documentId])).rows;
    assert.equal(rows.length, 2); assert.deepEqual(new Set(rows.map((row) => row.source_page_id)), new Set([source.pageId, secondPage]));
    assert.ok(rows.every((row) => JSON.stringify(row.payload_json) === JSON.stringify(rows[0].payload_json)));
    assert.deepEqual((await place.importArtifact(actor, artifacts[1]!, { requestId: randomUUID() })).itemIds, second.itemIds);
    assert.equal((await sourceReviewReadiness(pool, [source.documentId]))[0]!.pendingEvidenceImports, 0);
  } finally { await pool.end(); }
});

databaseTest("readiness generation sees same-timestamp source edits and rejects changes during a page", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl });
  try {
    const source = await fixture(pool); const candidateId = randomUUID();
    await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,source_page_id,entity_type,raw_payload,source_citations)
      VALUES($1,$2,$3,$4,'boulder_problem','{"name":{"value":"Original"}}','[]')`, [candidateId, source.runId, source.documentId, source.pageId]);
    const before = await sourceReviewGeneration(pool);
    const timestamp = (await pool.query("SELECT updated_at FROM candidate_entities WHERE id=$1", [candidateId])).rows[0].updated_at;
    await pool.query("UPDATE candidate_entities SET raw_payload='{\"name\":{\"value\":\"Corrected\"}}' WHERE id=$1", [candidateId]);
    assert.equal(String((await pool.query("SELECT updated_at FROM candidate_entities WHERE id=$1", [candidateId])).rows[0].updated_at), String(timestamp));
    assert.notEqual(await sourceReviewGeneration(pool), before);
    let changed = false;
    const interleaved = { query: async (statement: string, values?: unknown[]) => {
      const result = await pool.query(statement, values);
      if (!changed && statement.startsWith("WITH counts AS")) {
        changed = true;
        await pool.query("UPDATE candidate_entities SET raw_payload='{\"name\":{\"value\":\"Changed during inspection\"}}' WHERE id=$1", [candidateId]);
      }
      return result;
    } };
    await assert.rejects(sourceReviewReadinessPage(interleaved, [source.documentId]), /changed while readiness was being inspected/);
    assert.equal(changed, true);
  } finally { await pool.end(); }
});
