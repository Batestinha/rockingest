import {reviewedFixture} from './testing/reviewFixture.js';
import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import pg from "pg";
import Fastify from "fastify";
import sharp from "sharp";
import type { ReviewSubject } from "@topomare/rockingest-core";
import { ReconciliationService } from "./reconciliationService.js";
import { ReviewSubjectService } from "./reviewSubjectService.js";
import { evidenceHash, registerEvidenceCitation } from "./evidenceReviewStore.js";
import { SubjectPublicationService } from "./subjectPublicationService.js";
import { captureSubjectPublicationEvidence } from "./subjectPublicationEvidence.js";
import type { SubjectCatalogTransport } from "./subjectCatalogClient.js";
import { SubjectPublicationRequestSchema, type SubjectPublicationEnvelope } from "./subjectPublicationProjection.js";
import { SourceAssetAttestationService, loadAttestationSourceAsset, readSourceAssetBytes } from "./sourceAssetAttestation.js";
import { RockingestCatalogProvider } from "./rockingestCatalogProvider.js";
import { registerRockingestCatalogProviderRoutes } from "./routes/subjectPublications.js";
import { CatalogMediaCopyRequestV1Schema, CatalogProposalReviewDetailSchema, type CatalogProposalReviewDetail } from "./rockdb-contract/catalog.js";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { decodeImageEvidence } from "./sourcePixelDecoder.js";
import type { TopomareBrowserRequestContext } from "./topomareBrowser.js";

const databaseUrl = process.env.SUBJECT_PUBLICATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;
const actor = { topomareUserId: randomUUID(), displayName: "Isolated publication reviewer" };
const context: TopomareBrowserRequestContext = { host: "ingest.example.invalid", expectedOrigin: "https://ingest.example.invalid",
  origin: "https://ingest.example.invalid", cookie: "__Host-topomare-session=exact-human-cookie; __Host-topomare-csrf=isolated-csrf",
  csrf: "isolated-csrf", browserAuthorizationPresent: false };

function transport() {
  const received: SubjectPublicationEnvelope[] = [], identities = new Map<string, string>();
  const controls = { failResponse: false, unavailable: false, mismatchedReceipt: false, actorId: actor.topomareUserId, reviewDetail: null as CatalogProposalReviewDetail | null };
  const catalog: SubjectCatalogTransport = {
    authorize: async given => { assert.deepEqual(given, context); return { schemaVersion: 1, authorized: true, applicationKey: "climbing-ingest",
      permissionKey: "climbing_ingest.review", topomareUserId: controls.actorId, accountStatus: "ACTIVE" }; },
    capabilities: async () => { throw new Error("fixture uses exact family preflight below"); },
    reviewProposal: async (proposalId, given) => { assert.deepEqual(given, context);
      if (controls.reviewDetail) assert.equal(proposalId, controls.reviewDetail.proposal.id); return controls.reviewDetail; },
    requireCapabilities: async (envelope, given) => { assert.deepEqual(given, context); if (envelope.schemaVersion === 2 && controls.unavailable) throw new Error("family unavailable"); },
    submit: async (envelope, given) => {
      assert.deepEqual(given, context); assert.equal(envelope.submittedByUserId, actor.topomareUserId);
      const previous = identities.get(envelope.idempotencyKey), id = previous ?? randomUUID(); identities.set(envelope.idempotencyKey, id);
      received.push(structuredClone(envelope));
      if (controls.failResponse) throw new Error("response lost after Catalog intake");
      return { id, state: "SUBMITTED", payloadSha256: controls.mismatchedReceipt ? "f".repeat(64) : evidenceHash(envelope), created: !previous };
    }
  };
  return { catalog, controls, received };
}
async function source(pool: pg.Pool, name: string, scope: string) {
  const documentId = randomUUID(), runId = randomUUID(), candidateId = randomUUID(), artifactId = randomUUID();
  await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
    VALUES($1,'isolated-guide.pdf','application/pdf',$2,'/isolated/source.pdf')`, [documentId, evidenceHash(documentId)]);
  await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
  const artifact = { sourceName: name, alternatives: [{ text: "6A", confidence: 0.8 }, { text: "6A+", confidence: 0.2 }], sourceCropSha256: evidenceHash(documentId) };
  await pool.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,artifact_type,extractor_name,extractor_version,payload)
    VALUES($1,$2,'candidate_hypotheses','isolated-fixture','1',$3::jsonb)`, [artifactId, runId, JSON.stringify(artifact)]);
  const raw = { entityType: "boulder_problem", name: { value: name }, grade: { value: "6A" },
    sourceIdentity: { hierarchy: [{ kind: "crag", name: scope }], hierarchyCertain: true, citationIds: [] } };
  await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,entity_type,display_name,raw_payload,source_citations)
    VALUES($1,$2,$3,'boulder_problem',$4,$5::jsonb,'[]'::jsonb)`, [candidateId, runId, documentId, name, JSON.stringify(raw)]);
  await reviewedFixture(pool,runId);
  return { documentId, runId, candidateId, artifactId, artifact, raw };
}
async function approve(subjects: ReviewSubjectService, subject: ReviewSubject) {
  return subjects.stamp(actor, subject.subjectId, { requestId: randomUUID(), expectedRevision: subject.revision,
    expectedDependencySha256: subject.dependencySha256, decision: "approve", safetyAcknowledged:true, reason: "Reviewed exact isolated evidence" });
}
function publicationRequest(subject: ReviewSubject, version: 1 | 2) {
  return SubjectPublicationRequestSchema.parse({ requestId: randomUUID(), expectedRevision: subject.revision, finalStampId: subject.stamp!.id,
    schemaVersion: version, selection: { visibility: "MEMBERS", boulder: { kind: "CATALOG", catalogEntityId: randomUUID(), catalogVersion: 1 } } });
}

databaseTest("actual multi-source seal preserves V1 bytes after response loss and source revision changes", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }), subjects = new ReviewSubjectService(pool), reconciliation = new ReconciliationService(pool);
  const { catalog, controls, received } = transport(), publication = new SubjectPublicationService(pool, catalog);
  try {
    const scope = randomUUID(), a = await source(pool, "Same source route", scope), b = await source(pool, "Same source route", scope);
    const cluster = await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [a.candidateId, b.candidateId], reason: "Exact source identity reviewed" });
    const stamped = await approve(subjects, cluster), request = publicationRequest(stamped, 1);
    const preview = await publication.preview(cluster.subjectId, request, context, actor.topomareUserId);
    assert.equal(preview.envelope.schemaVersion, 1); assert.equal(preview.envelope.provenance.filter(item => item.kind === "SOURCE_DOCUMENT").length, 2);
    controls.failResponse = true;
    await assert.rejects(publication.submit(cluster.subjectId, request, context, actor.topomareUserId), /response lost/);
    const sealed = (await pool.query("SELECT * FROM catalog_subject_publication_snapshots WHERE id=$1", [request.requestId])).rows[0];
    assert.equal(sealed.envelope_sha256, preview.envelopeSha256); assert.equal(sealed.evidence_sha256, preview.evidenceSha256);
    assert.equal(sealed.evidence.memberSources.length, 2); assert.equal(sealed.evidence.sourceDocuments.length, 2);
    assert.equal(sealed.evidence.candidates.length, 2);
    assert.deepEqual(sealed.evidence.candidates.find((item: { id: string }) => item.id === a.candidateId).raw_payload, a.raw);
    assert.deepEqual(sealed.evidence.extractionArtifacts.find((item: { id: string }) => item.id === a.artifactId).payload, a.artifact);
    assert.deepEqual(sealed.evidence.memberSourceBindings[0].candidateIds.sort(), [a.candidateId, b.candidateId].sort());
    assert.equal(sealed.evidence.ingestionRuns.length, 2);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM catalog_subject_publication_receipts WHERE snapshot_id=$1", [request.requestId])).rows[0].n, 0);
    await reconciliation.refresh(actor, cluster.subjectId, { requestId: randomUUID(), expectedRevision: stamped.revision, reason: "Later source review revision" });
    controls.failResponse = false;
    const replay = await publication.submit(cluster.subjectId, request, context, actor.topomareUserId);
    assert.equal(replay.replayed, true); assert.equal(canonicalJson(received[0]), canonicalJson(received[1]));
    assert.deepEqual((await publication.acceptedTargets(cluster.subjectId, context)).hints, []);
    const entities = [{ localRef: `cluster:${cluster.subjectId}`, entityId: randomUUID(), version: 4 }], now = new Date().toISOString();
    controls.reviewDetail = CatalogProposalReviewDetailSchema.parse({ envelope: received[0], archivedContract: false,
      activeIntake: "topomare.rockdb.catalog-proposal-envelope.v1", referencedCatalogEntities: [], decisions: [],
      proposal: { id: replay.centralProposalId, sourceSystem: "CLIMBING_INGEST", sourceRecordId: `cluster:${cluster.subjectId}`,
        sourceVersion: received[0]!.sourceVersion, state: "ACCEPTED", title: "Reviewed route", payloadSha256: replay.envelopeSha256,
        submittedBy: { userId: actor.topomareUserId, displayName: actor.displayName }, submittedAt: now, updatedAt: now,
        changes: { total: 1, places: 0, problems: 1, routes: 0, pitches: 0, topos: 0 }, evidenceCount: 3 },
      publication: { requestSha256: evidenceHash("isolated curator request"), resultSha256: evidenceHash({ proposalId: replay.centralProposalId, entities }),
        publishedBy: { userId: randomUUID(), displayName: "Isolated curator" }, publishedAt: now, entities } });
    const accepted = (await publication.acceptedTargets(cluster.subjectId, context)).hints[0]!;
    assert.equal(accepted.snapshotId, request.requestId); assert.equal(accepted.catalogEntityId, entities[0]!.entityId); assert.equal(accepted.catalogVersion, 4);
    assert.equal(accepted.subjectRevision, stamped.revision); // Later local revisions cannot rewrite the accepted historical mapping.
    await assert.rejects(publication.submit(cluster.subjectId, { ...request, requestId: randomUUID() }, context, actor.topomareUserId), /different sealed/);
    controls.actorId = randomUUID();
    await assert.rejects(publication.submit(cluster.subjectId, request, context, actor.topomareUserId), /inconsistent publication identities/);
    controls.actorId = actor.topomareUserId;
    await assert.rejects(publication.submit(cluster.subjectId, request, { ...context, csrf: "wrong" }), /CSRF/);
    await assert.rejects(pool.query("UPDATE catalog_subject_publication_snapshots SET subject_kind='tampered' WHERE id=$1", [request.requestId]));
    await assert.rejects(pool.query("DELETE FROM catalog_subject_publication_snapshots WHERE id=$1", [request.requestId]), /immutable/);
    await assert.rejects(pool.query(`INSERT INTO catalog_subject_publication_receipts(snapshot_id,central_proposal_id,central_state,central_payload_sha256,central_created)
      VALUES($1,$2,'SUBMITTED',$3,false)`, [request.requestId, randomUUID(), "0".repeat(64)]), /exactly one immutable envelope/);
  } finally { await pool.end(); }
});

databaseTest("topo dependency seals retain contributing cluster candidates and reject an oversized artifact without truncation", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }), subjects = new ReviewSubjectService(pool), reconciliation = new ReconciliationService(pool);
  try {
    const entry = await source(pool, "Contributing route", randomUUID());
    const cluster = await approve(subjects, await reconciliation.create(actor, { requestId: randomUUID(), candidateIds: [entry.candidateId], reason: "Source identity reviewed" }));
    const fixture: ReviewSubject = { ...cluster, subjectId: randomUUID(), subjectKind: "topo_mapping", payload: {},
      dependencies: [{ subjectId: cluster.subjectId, revision: cluster.revision, stampId: cluster.stamp!.id }] };
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
      const captured = await captureSubjectPublicationEvidence(client, fixture, [cluster], publicationRequest(fixture, 2), actor.topomareUserId);
      assert.deepEqual(captured.memberSources.map(item => item.candidateId), [entry.candidateId]);
      assert.deepEqual((captured.evidence.candidates as { raw_payload: unknown }[])[0]!.raw_payload, entry.raw);
      assert.deepEqual((captured.evidence.extractionArtifacts as { id:string; payload: unknown }[])
        .find(item=>item.id===entry.artifactId)!.payload, entry.artifact);
      await client.query("COMMIT");
    } finally { client.release(); }
    // A second immutable artifact can be large, but its full body must stay in PostgreSQL when it cannot fit in a complete seal.
    await pool.query(`INSERT INTO extraction_artifacts(ingestion_run_id,artifact_type,extractor_name,payload)
      VALUES($1,'large-source-proof','isolated-fixture',jsonb_build_object('completeEvidence',repeat('x',17*1024*1024)))`, [entry.runId]);
    const publication = new SubjectPublicationService(pool, transport().catalog);
    await assert.rejects(publication.preview(cluster.subjectId, publicationRequest(cluster, 1), context, actor.topomareUserId), /complete seal must fit within 16 MiB/);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM catalog_subject_publication_snapshots WHERE subject_id=$1", [cluster.subjectId])).rows[0].n, 0);
  } finally { await pool.end(); }
});

databaseTest("manual immutable crops and native attestations support exact stamped provider bytes, then fail closed on dependency changes", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }), directory = await mkdtemp(path.join(os.tmpdir(), "publication-source-"));
  const subjects = new ReviewSubjectService(pool), assets = new SourceAssetAttestationService(pool, directory);
  const { catalog, controls } = transport(), publication = new SubjectPublicationService(pool, catalog), provider = new RockingestCatalogProvider(pool, directory);
  const server = Fastify(), evidenceToken = "evidence-token-isolated-00000000000000000000", sourceToken = "source-token-isolated-0000000000000000000000";
  await registerRockingestCatalogProviderRoutes(server, provider, { evidenceToken, sourceToken });
  try {
    const knownImage = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAEUlEQVQImWMQ1Y38D8IMMAYAM+YGaW/gw7sAAAAASUVORK5CYII=", "base64");
    const pageBytes = await sharp(knownImage).withMetadata({ exif: { IFD0: { ImageDescription: randomUUID() } } }).png().toBuffer();
    const documentId = randomUUID(), pageId = randomUUID(), runId = randomUUID(), filename = path.join(directory, "page.png"); await writeFile(filename, pageBytes);
    await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'page.png','image/png',$2,$3)`, [documentId, createHash("sha256").update(pageBytes).digest("hex"), filename]);
    await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
    await pool.query(`INSERT INTO source_pages(id,source_document_id,page_number,width,height,image_storage_path,ingestion_run_id) VALUES($1,$2,1,2,2,$3,$4)`, [pageId, documentId, filename, runId]);
    const citationId = await registerEvidenceCitation(pool, { sourceDocumentId: documentId, sourcePageId: pageId, citation: { sourceLocator: { pageNumber: 1 } } });
    const cropRequest = { requestId: randomUUID(), rectangle: { x: 0, y: 0, width: 2, height: 1 }, orientationDegrees: 90 };
    const crop = await assets.crop(pageId, cropRequest) as Record<string, unknown>;
    assert.equal(crop.width, 1); assert.equal(crop.height, 2); assert.deepEqual(crop.sourceToCrop, [0, -1, 0, 1, 0, 0]);
    assert.deepEqual(await assets.crop(pageId, cropRequest), crop);
    const duplicate = await assets.crop(pageId, { ...cropRequest, requestId: randomUUID() }) as Record<string, unknown>;
    assert.equal(duplicate.assetId, crop.assetId); assert.deepEqual(await readFile(filename), pageBytes);
    await assert.rejects(assets.crop(pageId, { ...cropRequest, orientationDegrees: 180 }), /different pixels/);
    await assert.rejects(assets.crop(pageId, { ...cropRequest, requestId: randomUUID(), rectangle: { x: 2, y: 0, width: 1, height: 1 } }), /exceeds the source page/);
    const attested = await assets.attest(String(crop.assetId)); assert.equal(attested.width, 1); assert.equal(attested.height, 2);
    assert.equal((await assets.attest(attested.assetId)).attestationId, attested.attestationId);
    const { attestationId: _attestationId, sourceDocumentId: _sourceDocumentId, ...binding } = attested;
    const asset = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", dependencies: [],
      payload: { schemaVersion: "rockingest-source-asset.v1", ...binding, usageDeclaration: { visibility: "MEMBERS", allowed: true, description: "Isolated source usage reviewed" } },
      sourceDocumentIds: [documentId], citationIds: [citationId], reason: "Reviewed exact source crop" }));
    const map = await approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "access_map",
      dependencies: [{ subjectId: asset.subjectId, revision: asset.revision, stampId: asset.stamp!.id }],
      payload: { schemaVersion: "rockingest-access-map.v1", assetSubjectId: asset.subjectId, assetStampId: asset.stamp!.id, state: "image_only",
        features: [{ id: "source-track", kind: "approach", imageGeometry: { type: "LineString", coordinates: [[0.1, 0.1], [0.9, 0.9]] },
          label: "Track", alternatives: [], style: "dashed", arrows: [[0.5, 0.5]], connections: [], meaningConfirmed: false, disposition: "accepted", citationIds: [citationId] }] },
      sourceDocumentIds: [documentId], citationIds: [citationId], reason: "Source map image interpretation reviewed" }));
    const request = publicationRequest(map, 2); request.selection.name = "Reviewed source map"; request.selection.place = request.selection.boulder;
    delete request.selection.boulder;
    controls.unavailable = true;
    await assert.rejects(publication.submit(map.subjectId, request, context, actor.topomareUserId), /family unavailable/);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM catalog_subject_publication_snapshots WHERE id=$1", [request.requestId])).rows[0].n, 0);
    controls.unavailable = false;
    const result = await publication.submit(map.subjectId, request, context, actor.topomareUserId), history = (await publication.history(map.subjectId)).publications[0]!;
    assert.equal(history.requestId, request.requestId); assert.equal("evidence" in history, false); assert.equal("envelope" in history, false);
    const snapshot = await publication.snapshot(map.subjectId, result.snapshotId);
    const evidenceRequest = { schemaVersion: 1, contract: "topomare.rockingest.catalog-evidence.v1", requestId: randomUUID(), proposalId: result.centralProposalId,
      proposalPayloadSha256: result.envelopeSha256, sourceRecordId: snapshot.envelope.sourceRecordId, sourceVersion: snapshot.envelope.sourceVersion, localRef: snapshot.envelope.changes[0]!.localRef };
    const evidence = await provider.evidence(result.centralProposalId, evidenceRequest); assert.ok(evidence.rasterSource);
    const copyRequest = CatalogMediaCopyRequestV1Schema.parse({ schemaVersion: 1, requestId: randomUUID(), proposalId: result.centralProposalId,
      topoLocalRef: evidence.localRef, source: evidence.rasterSource });
    const copy = { schemaVersion: 1, contract: "topomare.rockingest.catalog-source.v1", copyRequest };
    assert.equal((await server.inject({ method: "POST", url: "/internal/v1/catalog-source", payload: copy })).statusCode, 401);
    assert.equal((await server.inject({ method: "POST", url: "/internal/v1/catalog-source", headers: { authorization: `Bearer ${evidenceToken}` }, payload: copy })).statusCode, 401);
    assert.equal((await server.inject({ method: "POST", url: "/internal/v1/catalog-source", headers: { authorization: `Bearer ${sourceToken}`, cookie: context.cookie }, payload: copy })).statusCode, 401);
    const copied = await server.inject({ method: "POST", url: "/internal/v1/catalog-source", headers: { authorization: `Bearer ${sourceToken}` }, payload: copy });
    assert.equal(copied.statusCode, 200, copied.body); assert.equal(createHash("sha256").update(copied.rawPayload).digest("hex"), attested.sha256);
    const decoded = await decodeImageEvidence(copied.rawPayload, 25_000_000);
    assert.equal(decoded.canonicalPixelSha256, attested.canonicalPixelSha256); assert.equal(decoded.pixelDecoderSha256, attested.pixelDecoderSha256);
    const receipt = JSON.parse(Buffer.from(String(copied.headers["x-topomare-rockingest-source-receipt"]), "base64url").toString());
    assert.equal(receipt.copyRequestSha256, evidenceHash(copyRequest)); assert.equal(receipt.assetStampId, asset.stamp!.id);
    const sourceAsset = await loadAttestationSourceAsset(pool, attested.assetId), outsideLink = path.join(directory, "link.png"); await symlink(sourceAsset.storage_path, outsideLink);
    await assert.rejects(readSourceAssetBytes(directory, { ...sourceAsset, storage_path: outsideLink }), /unavailable/);
    await assert.rejects(provider.source({ ...copy, copyRequest: { ...copyRequest, source: { ...copyRequest.source, sha256: "0".repeat(64) } } }));
    await subjects.revise(actor, asset.subjectId, { requestId: randomUUID(), expectedRevision: asset.revision, payload: asset.payload,
      dependencies: [], sourceDocumentIds: asset.sourceDocumentIds, citationIds: asset.citationIds, reason: "Later separate asset review" });
    await assert.rejects(provider.evidence(result.centralProposalId, evidenceRequest), /no longer current/);
    await assert.rejects(provider.source(copy), /no longer current/);
    assert.equal((await publication.submit(map.subjectId, request, context, actor.topomareUserId)).envelopeSha256, result.envelopeSha256);
    assert.equal((await pool.query("SELECT count(*)::int AS n FROM review_subject_stamps WHERE subject_id=$1", [asset.subjectId])).rows[0].n, 1);
  } finally { await server.close(); await pool.end(); await rm(directory, { recursive: true, force: true }); }
});

databaseTest("raster-backed place publication requires the exact Asset Stamp and seals its immutable pixels", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }), directory = await mkdtemp(path.join(os.tmpdir(), "publication-place-raster-"));
  const subjects = new ReviewSubjectService(pool), assets = new SourceAssetAttestationService(pool, directory), reconciliation = new ReconciliationService(pool);
  const { catalog, received } = transport(), publication = new SubjectPublicationService(pool, catalog);
  try {
    const knownImage = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAEUlEQVQImWMQ1Y38D8IMMAYAM+YGaW/gw7sAAAAASUVORK5CYII=", "base64");
    const pageBytes = await sharp(knownImage).withMetadata({ exif: { IFD0: { ImageDescription: randomUUID() } } }).png().toBuffer();
    const documentId = randomUUID(), pageId = randomUUID(), runId = randomUUID(), filename = path.join(directory, "place.png");
    await writeFile(filename, pageBytes);
    await pool.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'place.png','image/png',$2,$3)`, [documentId, createHash("sha256").update(pageBytes).digest("hex"), filename]);
    await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
    await pool.query(`INSERT INTO source_pages(id,source_document_id,page_number,width,height,image_storage_path,ingestion_run_id)
      VALUES($1,$2,1,2,2,$3,$4)`, [pageId, documentId, filename, runId]);
    const citationId = await registerEvidenceCitation(pool, { sourceDocumentId: documentId, sourcePageId: pageId, citation: { sourceLocator: { pageNumber: 1 } } });
    const work = await reconciliation.sourceWork(actor, { requestId: randomUUID(), title: "Isolated visual place edition" });
    const edition = await reconciliation.edition(actor, documentId, { requestId: randomUUID(), expectedRevision: 0, sourceWorkId: work.id,
      editionLabel: "2022", date: { precision: "year", value: "2022" }, reason: "Reviewed the isolated source bibliography", citationIds: [citationId] });
    const createAsset = async (height: number) => {
      const crop = await assets.crop(pageId, { requestId: randomUUID(), rectangle: { x: 0, y: 0, width: 2, height }, orientationDegrees: 0 }) as Record<string, unknown>;
      const attested = await assets.attest(String(crop.assetId));
      const { attestationId: _attestationId, sourceDocumentId: _sourceDocumentId, ...binding } = attested;
      return approve(subjects, await subjects.create(actor, { requestId: randomUUID(), subjectKind: "topo_asset", dependencies: [],
        payload: { schemaVersion: "rockingest-source-asset.v1", ...binding,
          usageDeclaration: { visibility: "MEMBERS", allowed: true, description: "Isolated raster usage reviewed" } },
        sourceDocumentIds: [documentId], citationIds: [citationId], reason: "Reviewed the exact immutable source crop" }));
    };
    const asset = await createAsset(1), wrongAsset = await createAsset(2);
    assert.notEqual(asset.payload.assetId, wrongAsset.payload.assetId);
    assert.notEqual(asset.payload.sha256, wrongAsset.payload.sha256);
    const assetBinding = (value: ReviewSubject) => ({ subjectId: value.subjectId, revision: value.revision, stampId: value.stamp!.id });
    const payload = { schemaVersion: "rockingest-place-observations.v1", observations: [{ id: "rock", kind: "attribute", attribute: "rock",
      subjectName: "Isolated source crag", sourceWording: "Granite", value: "granite", disposition: "accepted",
      provenance: { sourceDocumentId: documentId, sourcePageId: pageId, sourceWorkId: work.id, editionAssertionId: edition.id,
        assetId: asset.payload.assetId, cropSha256: asset.payload.sha256, extractionVersion: "human-visual-fixture",
        origin: "human_corrected", citationIds: [citationId] } }] };
    const createObservation = (dependencies: ReviewSubject["dependencies"]) => subjects.create(actor, { requestId: randomUUID(),
      subjectKind: "place_observation", payload, dependencies, sourceDocumentIds: [documentId], citationIds: [citationId], reason: "Reviewed the source-attributed rock observation" });
    const requestFor = (subject: ReviewSubject) => {
      const request = publicationRequest(subject, 2); request.selection.place = request.selection.boulder; delete request.selection.boulder;
      return request;
    };
    const invalidDependencies: ReviewSubject["dependencies"][] = [[], [assetBinding(wrongAsset)], [{ subjectId: asset.subjectId, revision: asset.revision }]];
    for (const dependencies of invalidDependencies) {
      const draft = await createObservation(dependencies);
      await assert.rejects(approve(subjects, draft), /visual_asset_stamp_required/);
      // Model a retained pre-gate approval in this disposable fixture only. Publication must revalidate it.
      await pool.query(`INSERT INTO review_subject_stamps(subject_id,revision,dependencies_sha256,reviewer_topomare_user_id,decision,reason,citation_ids)
        VALUES($1,$2,$3,$4,'approve','Isolated historical stamp fixture',$5::text[])`,
      [draft.subjectId, draft.revision, draft.dependencySha256, actor.topomareUserId, draft.citationIds]);
      const historical = await subjects.get(draft.subjectId), request = requestFor(historical);
      await assert.rejects(publication.preview(draft.subjectId, request, context, actor.topomareUserId), /visual_asset_stamp_required/);
      await assert.rejects(publication.submit(draft.subjectId, request, context, actor.topomareUserId), /visual_asset_stamp_required/);
      assert.equal((await pool.query("SELECT count(*)::int AS n FROM catalog_subject_publication_snapshots WHERE subject_id=$1", [draft.subjectId])).rows[0].n, 0);
    }
    assert.equal(received.length, 0);
    const observation = await approve(subjects, await createObservation([assetBinding(asset)])), request = requestFor(observation);
    const preview = await publication.preview(observation.subjectId, request, context, actor.topomareUserId);
    const change = preview.envelope.changes[0]!;
    assert.equal(change.entityKind, "PLACE_CONTEXT");
    if (change.entityKind !== "PLACE_CONTEXT") throw new Error("Expected the strict place-context projection");
    assert.equal(change.observation.kind, "ATTRIBUTE");
    assert.equal(change.observation.sourceWording, "Granite");
    const result = await publication.submit(observation.subjectId, request, context, actor.topomareUserId);
    const snapshot = await publication.snapshot(observation.subjectId, result.snapshotId);
    assert.equal(result.envelopeSha256, preview.envelopeSha256); assert.equal(result.evidenceSha256, preview.evidenceSha256);
    const dependencies = snapshot.evidence.dependencies as ReviewSubject[];
    assert.equal(dependencies.length, 1); assert.deepEqual(dependencies[0]!.payload, asset.payload);
    assert.equal(dependencies[0]!.stamp!.id, asset.stamp!.id);
    const exactEvidence = snapshot.evidence.assetEvidence as Record<string, unknown>[];
    assert.equal(exactEvidence.length, 1); assert.equal(exactEvidence[0]!.source_asset_id, asset.payload.assetId);
    assert.equal(exactEvidence[0]!.sha256, asset.payload.sha256); assert.equal(exactEvidence[0]!.source_page_id, pageId);
    const pixels = snapshot.evidence.pixelAttestations as Record<string, unknown>[];
    assert.equal(pixels.length, 1); assert.equal(pixels[0]!.canonical_pixel_sha256, asset.payload.canonicalPixelSha256);
    assert.equal(pixels[0]!.pixel_decoder_sha256, asset.payload.pixelDecoderSha256);
    await subjects.stamp(actor, asset.subjectId, { requestId: randomUUID(), expectedRevision: asset.revision,
      expectedDependencySha256: asset.dependencySha256, decision: "return", reason: "Recheck the isolated crop approval" });
    await assert.rejects(publication.preview(observation.subjectId, { ...request, requestId: randomUUID() }, context, actor.topomareUserId), /no longer current/);
    const replay = await publication.submit(observation.subjectId, request, context, actor.topomareUserId);
    assert.equal(replay.replayed, true); assert.equal(replay.envelopeSha256, result.envelopeSha256);
    assert.deepEqual((await publication.snapshot(observation.subjectId, result.snapshotId)).evidence, snapshot.evidence);
    assert.deepEqual(await readFile(filename), pageBytes);
  } finally { await pool.end(); await rm(directory, { recursive: true, force: true }); }
});

databaseTest("QR evidence capture retains the original bytes, derived artifact and complete bounded attempt", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl }), client = await pool.connect();
  try {
    await client.query("BEGIN");
    if (!(await client.query("SELECT to_regclass('public.qr_capture_requests') AS relation")).rows[0].relation) {
      await client.query(await readFile(new URL("../../../db/migrations/037_qr_capture_requests.sql", import.meta.url), "utf8"));
    }
    const documentId = randomUUID(), runId = randomUUID(), pageId = randomUUID(), originalId = randomUUID(), resultId = randomUUID(), requestId = randomUUID(), attemptId = randomUUID();
    await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'qr-fixture.png','image/png',$2,'/isolated/qr-fixture.png')`, [documentId, evidenceHash(documentId)]);
    await client.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
    await client.query("INSERT INTO source_pages(id,source_document_id,page_number,ingestion_run_id) VALUES($1,$2,1,$3)", [pageId, documentId, runId]);
    const url = "https://maps.app.goo.gl/isolated-fixture", payloadSha256 = createHash("sha256").update(url).digest("hex");
    const raw = { items: [{ decoded: true, rawPayloadBase64: Buffer.from(url).toString("base64"), payloadSha256,
      location: { status: "capture_required", semantics: "shortened_map_link", captureUrl: url } }] };
    await client.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,payload)
      VALUES($1,$2,$3,'qr_observations_v1','isolated-fixture',$4::jsonb)`, [originalId, runId, pageId, JSON.stringify(raw)]);
    const requested = { schemaVersion: "rockingest-qr-capture-request.v1", sourceArtifactId: originalId, itemIndex: 0,
      sourceDocumentId: documentId, sourcePageId: pageId, ingestionRunId: runId, requestedUrl: url, payloadSha256 };
    await client.query(`INSERT INTO qr_capture_requests(id,qr_artifact_id,qr_item_index,ingestion_run_id,source_document_id,source_page_id,request_json)
      VALUES($1,$2,0,$3,$4,$5,$6::jsonb)`, [requestId, originalId, runId, documentId, pageId, JSON.stringify(requested)]);
    const captured = { originalQrArtifactId: originalId, itemIndex: 0, captureRequestId: requestId, captureAttemptId: attemptId,
      redirectChain: [{ url, status: 302, location: "https://www.google.com/maps?q=38.8,-9.2" }], finalUrl: "https://www.google.com/maps?q=38.8,-9.2" };
    await client.query(`INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,storage_path,payload)
      VALUES($1,$2,$3,'qr_capture_observation_v1','isolated-fixture','/isolated/qr-capture-manifest.json',$4::jsonb)`, [resultId, runId, pageId, JSON.stringify(captured)]);
    await client.query("UPDATE qr_capture_requests SET state='running',attempt_count=1,claim_token=$2,lease_expires_at=now()+interval '1 minute' WHERE id=$1", [requestId, randomUUID()]);
    await client.query(`INSERT INTO qr_capture_attempts(request_id,attempt_number,state,artifact_id,capture_manifest_sha256,capture_manifest_storage_path,capture_json,id)
      VALUES($1,1,'succeeded',$2,$3,'/isolated/qr-capture-manifest.json',$4::jsonb,$5)`, [requestId, resultId, evidenceHash(captured), JSON.stringify(captured), attemptId]);
    await client.query("UPDATE qr_capture_requests SET state='succeeded',result_artifact_id=$2,claim_token=NULL,lease_expires_at=NULL WHERE id=$1", [requestId, resultId]);
    const citationId = await registerEvidenceCitation(client, { sourceDocumentId: documentId, sourcePageId: pageId, extractionArtifactId: resultId, citation: { originalQrArtifactId: originalId } });
    const subject: ReviewSubject = { subjectId: randomUUID(), subjectKind: "geographic_feature", revision: 1,
      payload: { provenance: { extractionArtifactId: resultId } }, dependencies: [], sourceDocumentIds: [documentId], citationIds: [citationId],
      dependencySha256: evidenceHash(requestId), stale: false, staleReasons: [], publicationIssues: [], createdAt: new Date().toISOString(), stamp: null };
    const request = SubjectPublicationRequestSchema.parse({ requestId: randomUUID(), expectedRevision: 1, finalStampId: randomUUID(), schemaVersion: 2, selection: { visibility: "MEMBERS" } });
    const { evidence } = await captureSubjectPublicationEvidence(client, subject, [], request, actor.topomareUserId);
    assert.deepEqual((evidence.qrCaptureRequests as { request_json: unknown }[])[0]!.request_json, requested);
    assert.deepEqual((evidence.qrCaptureAttempts as { capture_json: unknown }[])[0]!.capture_json, captured);
    assert.deepEqual((evidence.extractionArtifacts as { id: string; payload: unknown }[]).find(item => item.id === originalId)!.payload, raw);
  } finally { await client.query("ROLLBACK").catch(() => undefined); client.release(); await pool.end(); }
});
