import assert from "node:assert/strict";
import { test } from "vitest";
import { evidenceDraftDependencies, validateEvidenceDraft } from "./evidenceDraft.js";
import { clampImagePoint, replaceImageVertex } from "./EvidenceImageEditor.js";
import { currentAssetApproval, matchesVisualAsset, visualAssetRequirements } from "./visualAssetBindings.js";
import type { ReviewSubjectDto } from "./evidenceApi.js";

const asset = { subjectId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", revision: 2, stampId: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" };
const target = { clusterId: "cccccccc-cccc-4ccc-8ccc-cccccccccccc", clusterRevision: 3, clusterStampId: "dddddddd-dddd-4ddd-8ddd-dddddddddddd" };
test("drawing edits retain source bounds and close both ends of a polygon", () => {
  assert.deepEqual(clampImagePoint([-0.2, 1.4]), [0, 1]);
  const ring: [number, number][][] = [[[0, 0], [1, 0], [1, 1], [0, 0]]];
  assert.deepEqual(replaceImageVertex(ring, 0, 0, [0.2, 0.3], true)[0], [[0.2, 0.3], [1, 0], [1, 1], [0.2, 0.3]]);
  assert.deepEqual(replaceImageVertex(ring, 0, 3, [0.4, 0.5], true)[0]?.[0], [0.4, 0.5]);
  assert.deepEqual(ring[0]?.[0], [0, 0]);
});
test("dependency assembly preserves exact reviewed versions and rejects conflicting bindings", () => {
  const payload = { assetSubjectId: asset.subjectId, assetStampId: asset.stampId, features: [{ target }, { target }] };
  assert.deepEqual(evidenceDraftDependencies(payload, [asset]), [asset, { subjectId: target.clusterId, revision: 3, stampId: target.clusterStampId }]);
  assert.throws(() => evidenceDraftDependencies(payload, [{ ...asset, stampId: target.clusterStampId }]), /exact reviewed source asset/);
  assert.throws(() => evidenceDraftDependencies({ ...payload, features: [{ target }, { target: { ...target, clusterRevision: 4 } }] }, [asset]), /conflicting revisions/);
  assert.deepEqual(evidenceDraftDependencies({ features: [] }, [asset]), []);
});
test("invalid geographic certainty and coordinate geometry remain visible draft errors", () => {
  assert.ok(validateEvidenceDraft("geographic_feature", { schemaVersion: "rockingest-geographic-feature.v1", kind: "parking", geometry: { type: "Point", coordinates: [181, 91] }, uncertaintyMeters: -1 }).length > 0);
  assert.ok(validateEvidenceDraft("candidate", {}).length > 0);
});
test("visual draft edits retain exact asset dependencies while replacing typed targets and legends", () => {
  const provenance = { sourceDocumentId: "source", sourcePageId: "page", assetId: "raster", cropSha256: "a".repeat(64) };
  const previous = { observations: [{ id: "observed", target, provenance }] };
  const supplied = [asset, { subjectId: target.clusterId, revision: target.clusterRevision, stampId: target.clusterStampId }];
  const nextTarget = { ...target, clusterRevision: 4, clusterStampId: asset.stampId };
  assert.deepEqual(evidenceDraftDependencies({ observations: [{ target: nextTarget, provenance }] }, supplied, previous), [
    { subjectId: target.clusterId, revision: 4, stampId: asset.stampId }, asset
  ]);
  assert.deepEqual(evidenceDraftDependencies({ observations: [{ provenance }] }, supplied, previous), [asset]);
  assert.deepEqual(evidenceDraftDependencies({ provenance }, [asset]), [asset]);
  assert.equal(visualAssetRequirements({ observations: [{ provenance }, { provenance }] }).length, 1);
  assert.equal(visualAssetRequirements({ observations: [{ provenance: { sourceDocumentId: "source", origin: "human_corrected" } }] }).length, 0);
});
test("visual asset selection checks exact crop, source and current approval without advancing dependencies", () => {
  const requirement = visualAssetRequirements({ provenance: { sourceDocumentId: "source", sourcePageId: "page", assetId: "raster", cropSha256: "a".repeat(64) } })[0]!;
  const image: ReviewSubjectDto = { subjectId: asset.subjectId, subjectKind: "topo_asset", revision: 2,
    payload: { assetId: "raster", sha256: "a".repeat(64), sourceLocator: { sourcePageId: "page" } }, dependencies: [], sourceDocumentIds: ["source"], citationIds: [],
    dependencySha256: "c".repeat(64), stale: false, staleReasons: [], publicationIssues: [], createdAt: new Date(0).toISOString(),
    stamp: { id: asset.stampId, reviewerId: target.clusterId, revision: 2, dependencySha256: "c".repeat(64), decision: "approve", safetyAcknowledged: false, reason: "", citationIds: [], createdAt: new Date(0).toISOString() } };
  assert.equal(matchesVisualAsset(requirement, image), true); assert.equal(currentAssetApproval(image), true);
  assert.equal(matchesVisualAsset({ ...requirement, cropSha256: "b".repeat(64) }, image), false);
  assert.equal(matchesVisualAsset({ ...requirement, sourcePageId: "other-page" }, image), false);
  assert.equal(matchesVisualAsset({ ...requirement, sourceDocumentId: "other-source" }, image), false);
  assert.equal(currentAssetApproval({ ...image, stale: true }), false);
  assert.equal(currentAssetApproval({ ...image, stamp: { ...image.stamp!, decision: "return" } }), false);
  assert.equal(currentAssetApproval({ ...image, revision: 3 }), false);
  assert.equal(currentAssetApproval({ ...image, stamp: { ...image.stamp!, dependencySha256: "d".repeat(64) } }), false);
  assert.deepEqual(asset, { subjectId: image.subjectId, revision: 2, stampId: image.stamp!.id });
});
