import assert from "node:assert/strict";
import { test } from "vitest";
import { evidenceDraftDependencies, validateEvidenceDraft } from "./evidenceDraft.js";
import { clampImagePoint, replaceImageVertex } from "./EvidenceImageEditor.js";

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
