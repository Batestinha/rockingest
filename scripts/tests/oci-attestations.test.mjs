import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { findOciAttestations } from "../lib/oci-attestations.mjs";

function blob(value) {
  const bytes = Buffer.from(JSON.stringify(value));
  return { bytes, digest: `sha256:${createHash("sha256").update(bytes).digest("hex")}` };
}

function statement(predicateType, subjectDigest, predicate) {
  return blob({
    _type: "https://in-toto.io/Statement/v1",
    subject: [{ name: "_", digest: { sha256: subjectDigest.slice("sha256:".length) } }],
    predicateType,
    predicate
  });
}

function subjectlessStatement(predicateType, predicate) {
  return blob({
    _type: "https://in-toto.io/Statement/v1",
    subject: [],
    predicateType,
    predicate
  });
}

test("finds real digest-addressed SPDX and SLSA attestations in an OCI graph", async () => {
  const subject = blob({ schemaVersion: 2, layers: [] });
  const sbomLayer = statement("https://spdx.dev/Document", subject.digest, {
    SPDXID: "SPDXRef-DOCUMENT",
    spdxVersion: "SPDX-2.3"
  });
  const provenanceLayer = statement("https://slsa.dev/provenance/v0.2", subject.digest, {
    builder: { id: "https://github.com/docker/buildx" },
    buildType: "https://mobyproject.org/buildkit@v1"
  });
  const attestation = blob({
    schemaVersion: 2,
    layers: [
      {
        mediaType: "application/vnd.in-toto+json",
        digest: sbomLayer.digest,
        annotations: { "in-toto.io/predicate-type": "https://spdx.dev/Document" }
      },
      {
        mediaType: "application/vnd.in-toto+json",
        digest: provenanceLayer.digest,
        annotations: { "in-toto.io/predicate-type": "https://slsa.dev/provenance/v0.2" }
      }
    ]
  });
  const index = Buffer.from(JSON.stringify({
    schemaVersion: 2,
    manifests: [
      { digest: subject.digest },
      {
      digest: attestation.digest,
      annotations: {
        "vnd.docker.reference.type": "attestation-manifest",
        "vnd.docker.reference.digest": subject.digest
      }
      }
    ]
  }));
  const blobs = new Map([
    [subject.digest, subject.bytes],
    [attestation.digest, attestation.bytes],
    [sbomLayer.digest, sbomLayer.bytes],
    [provenanceLayer.digest, provenanceLayer.bytes]
  ]);
  const result = await findOciAttestations(index, async (digest) => blobs.get(digest), subject.digest);

  assert.equal(result.sbom.digest, attestation.digest);
  assert.equal(result.sbom.subjectDigest, subject.digest);
  assert.equal(result.provenance.predicateType, "https://slsa.dev/provenance/v0.2");
});

test("accepts subjectless BuildKit statements bound by an OCI artifact subject", async () => {
  const subject = blob({ schemaVersion: 2, layers: [] });
  const sbomLayer = subjectlessStatement("https://spdx.dev/Document", {
    SPDXID: "SPDXRef-DOCUMENT",
    spdxVersion: "SPDX-2.3"
  });
  const provenanceLayer = subjectlessStatement("https://slsa.dev/provenance/v1", {
    buildDefinition: { buildType: "https://mobyproject.org/buildkit@v1" },
    runDetails: { builder: { id: "https://github.com/docker/buildx" } }
  });
  const attestation = blob({
    schemaVersion: 2,
    subject: { digest: subject.digest },
    artifactType: "application/vnd.docker.attestation.manifest.v1+json",
    layers: [
      {
        mediaType: "application/vnd.in-toto+json",
        digest: sbomLayer.digest,
        annotations: { "in-toto.io/predicate-type": "https://spdx.dev/Document" }
      },
      {
        mediaType: "application/vnd.in-toto+json",
        digest: provenanceLayer.digest,
        annotations: { "in-toto.io/predicate-type": "https://slsa.dev/provenance/v1" }
      }
    ]
  });
  const index = Buffer.from(JSON.stringify({
    schemaVersion: 2,
    manifests: [{ digest: subject.digest }, { digest: attestation.digest }]
  }));
  const blobs = new Map([
    [subject.digest, subject.bytes],
    [attestation.digest, attestation.bytes],
    [sbomLayer.digest, sbomLayer.bytes],
    [provenanceLayer.digest, provenanceLayer.bytes]
  ]);

  const result = await findOciAttestations(
    index,
    async (digest) => blobs.get(digest),
    subject.digest
  );
  assert.equal(result.sbom.subjectDigest, subject.digest);
  assert.equal(result.provenance.subjectDigest, subject.digest);
});

test("rejects a subjectless statement without an explicit manifest binding", async () => {
  const root = blob({ schemaVersion: 2, layers: [] });
  const sbomLayer = subjectlessStatement("https://spdx.dev/Document", {
    SPDXID: "SPDXRef-DOCUMENT"
  });
  const attestation = blob({
    schemaVersion: 2,
    artifactType: "application/vnd.docker.attestation.manifest.v1+json",
    layers: [{ mediaType: "application/vnd.in-toto+json", digest: sbomLayer.digest }]
  });
  const index = Buffer.from(JSON.stringify({
    schemaVersion: 2,
    manifests: [{ digest: root.digest }, { digest: attestation.digest }]
  }));
  const blobs = new Map([
    [root.digest, root.bytes],
    [attestation.digest, attestation.bytes],
    [sbomLayer.digest, sbomLayer.bytes]
  ]);

  await assert.rejects(
    findOciAttestations(index, async (digest) => blobs.get(digest), root.digest),
    /has no digest-bound subject/u
  );
});

test("rejects incomplete or digest-tampered attestation graphs", async () => {
  const root = blob({ schemaVersion: 2, manifests: [] });
  const index = Buffer.from(JSON.stringify({ schemaVersion: 2, manifests: [{ digest: root.digest }] }));
  await assert.rejects(
    findOciAttestations(index, async () => root.bytes, root.digest),
    /missing its SPDX SBOM or SLSA provenance/u
  );
  await assert.rejects(
    findOciAttestations(index, async () => Buffer.from("{}"), root.digest),
    /descriptor digest mismatch/u
  );
});

test("rejects an attestation whose claimed subject is outside the image graph", async () => {
  const root = blob({ schemaVersion: 2, layers: [] });
  const outside = `sha256:${"f".repeat(64)}`;
  const sbomLayer = statement("https://spdx.dev/Document", outside, { SPDXID: "SPDXRef-DOCUMENT" });
  const provenanceLayer = statement("https://slsa.dev/provenance/v1", outside, { buildDefinition: {} });
  const attestation = blob({
    schemaVersion: 2,
    layers: [
      { mediaType: "application/vnd.in-toto+json", digest: sbomLayer.digest },
      { mediaType: "application/vnd.in-toto+json", digest: provenanceLayer.digest }
    ]
  });
  const index = Buffer.from(JSON.stringify({
    schemaVersion: 2,
    manifests: [
      { digest: root.digest },
      {
        digest: attestation.digest,
        annotations: {
          "vnd.docker.reference.type": "attestation-manifest",
          "vnd.docker.reference.digest": outside
        }
      }
    ]
  }));
  const blobs = new Map([
    [root.digest, root.bytes],
    [attestation.digest, attestation.bytes],
    [sbomLayer.digest, sbomLayer.bytes],
    [provenanceLayer.digest, provenanceLayer.bytes]
  ]);
  await assert.rejects(
    findOciAttestations(index, async (digest) => blobs.get(digest), root.digest),
    /subject is not reachable/u
  );
});

test("rejects annotations that do not match complete in-toto statements", async () => {
  const root = blob({ schemaVersion: 2, layers: [] });
  const otherSubject = `sha256:${"e".repeat(64)}`;
  const mismatchedLayer = statement("https://spdx.dev/Document", otherSubject, {
    SPDXID: "SPDXRef-DOCUMENT"
  });
  const attestation = blob({
    schemaVersion: 2,
    subject: { digest: root.digest },
    artifactType: "application/vnd.docker.attestation.manifest.v1+json",
    layers: [{
      mediaType: "application/vnd.in-toto+json",
      digest: mismatchedLayer.digest,
      annotations: { "in-toto.io/predicate-type": "https://spdx.dev/Document" }
    }]
  });
  const index = Buffer.from(JSON.stringify({
    schemaVersion: 2,
    manifests: [{ digest: root.digest }, { digest: attestation.digest }]
  }));
  const blobs = new Map([
    [root.digest, root.bytes],
    [attestation.digest, attestation.bytes],
    [mismatchedLayer.digest, mismatchedLayer.bytes]
  ]);
  await assert.rejects(
    findOciAttestations(index, async (digest) => blobs.get(digest), root.digest),
    /statement is incomplete or subject-mismatched/u
  );
});
