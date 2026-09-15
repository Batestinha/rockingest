import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import pg from "pg";
import type { ReviewSubject } from "@topomare/rockingest-core";
import { ReconciliationService } from "./reconciliationService.js";
import { ReviewSubjectService, assertCurrentSubjectStamp } from "./reviewSubjectService.js";
import { PlaceEvidenceService } from "./placeEvidenceService.js";
import { evidenceHash, registerEvidenceCitation } from "./evidenceReviewStore.js";
import { sourceReviewReadiness } from "./reconciliationCoordinator.js";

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
  return subjects.stamp(actor, subject.subjectId, { requestId: randomUUID(), expectedRevision: subject.revision, expectedDependencySha256: subject.dependencySha256, decision: "approve" });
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
    const source = await fixture(pool); const reviewId = randomUUID(); const crop = evidenceHash("source region"); const regionId = "legend-region";
    await pool.query(`INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,prompt_version,status)
      VALUES($1,$2,$3,$4,'codex','fixture','reviewed')`, [reviewId, source.runId, source.documentId, source.pageId]);
    await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'ocr_region_set_v2','fixture','1',$3::jsonb)`, [source.runId, source.pageId, JSON.stringify({ regions: [{ regionId, cropSha256: crop, boundingBox: { x: 0, y: 0, width: 1, height: 1 } }] })]);
    const provenance = { sourceDocumentId: source.documentId, sourcePageId: source.pageId, cropSha256: crop, boundingBox: { x: 0.1, y: 0.1, width: 0.3, height: 0.2 },
      runtimeReviewId: reviewId, regionId, extractionVersion: "fixture", origin: "codex_proposed", citationIds: [] };
    const items = [{ id: "walk", kind: "attribute", subjectName: "", sourceWording: "15 minutos", attribute: "walking_duration", value: 15, unit: "minutes", disposition: "unresolved", provenance }];
    const artifact = (await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'guidebook_observations_v1','fixture','1',$3::jsonb) RETURNING id`, [source.runId, source.pageId, JSON.stringify({ sourceDocumentId: source.documentId, sourcePageId: source.pageId, items })])).rows[0].id;
    const input = { requestId: randomUUID() };
    await assert.rejects(place.importArtifact(actor, artifact, input), /every source page OCR adjudication/);
    await pool.query(`INSERT INTO ocr_adjudications(ingestion_run_id,source_document_id,source_page_id,region_id,runtime_review_id,sequence,action,crop_sha256,payload)
      VALUES($1,$2,$3,$4,$5,1,'suppress',$6,'{}')`, [source.runId, source.documentId, source.pageId, regionId, reviewId, crop]);
    const imported = await place.importArtifact(actor, artifact, input);
    const observation = (imported.subjects as ReviewSubject[])[0]!;
    const item = (observation.payload.observations as Record<string, unknown>[])[0]!;
    assert.equal(item.subjectName, null); assert.equal(item.disposition, "unresolved");
    assert.deepEqual((item.provenance as Record<string, unknown>).boundingBox, [0.1, 0.1, 0.3, 0.2]);
    assert.equal((item.provenance as Record<string, unknown>).editionAssertionId, source.editionId);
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
    const legend = ((await place.importArtifact(actor, legendArtifact, { requestId: randomUUID() })).subjects as ReviewSubject[])[0]!;
    assert.equal(legend.subjectKind, "legend"); assert.equal(legend.payload.sourceWorkId, source.workId);
    assert.ok(legend.publicationIssues.includes("unresolved_legend_symbol"));
  } finally { await pool.end(); }
});
