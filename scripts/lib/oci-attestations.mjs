import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";

const digestPattern = /^sha256:[a-f0-9]{64}$/u;
const spdxPredicate = "https://spdx.dev/Document";
const slsaPredicatePattern = /^https:\/\/slsa\.dev\/provenance\/v[0-9.]+$/u;
const inTotoStatementPattern = /^https:\/\/in-toto\.io\/Statement\/v[0-9.]+$/u;
const inTotoMediaType = "application/vnd.in-toto+json";
const attestationManifestArtifactType = "application/vnd.docker.attestation.manifest.v1+json";

function digestBytes(bytes) {
  return `sha256:${createHash("sha256").update(bytes).digest("hex")}`;
}

function parseJson(bytes, description) {
  try {
    return JSON.parse(bytes.toString("utf8"));
  } catch {
    throw new Error(`OCI ${description} is not valid JSON`);
  }
}

function descriptors(value) {
  return Array.isArray(value) ? value.filter((item) => item && typeof item === "object") : [];
}

function validStatement(statement, predicateType, subjectDigest, allowManifestSubjectBinding) {
  const predicate = statement.predicate;
  const expectedSubject = subjectDigest.slice("sha256:".length);
  const statementSubjects = descriptors(statement.subject);
  return inTotoStatementPattern.test(statement._type ?? "")
    && statement.predicateType === predicateType
    && predicate !== null
    && typeof predicate === "object"
    && !Array.isArray(predicate)
    && Object.keys(predicate).length > 0
    && Array.isArray(statement.subject)
    && (
      statementSubjects.some((subject) => (
        subject.digest !== null
        && typeof subject.digest === "object"
        && !Array.isArray(subject.digest)
        && subject.digest.sha256 === expectedSubject
      ))
      || (allowManifestSubjectBinding && statement.subject.length === 0)
    );
}

export async function findOciAttestations(indexBytes, readBlob, expectedRootDigest) {
  const index = parseJson(indexBytes, "layout index");
  const roots = descriptors(index.manifests);
  if (!roots.some((descriptor) => descriptor.digest === expectedRootDigest)) {
    throw new Error("OCI layout is not rooted at the image digest");
  }
  const pending = roots.map((descriptor) => ({ descriptor, inheritedSubject: null }));
  const visited = new Set();
  const found = new Map();
  while (pending.length) {
    const { descriptor, inheritedSubject } = pending.pop();
    if (!digestPattern.test(descriptor.digest ?? "") || visited.has(descriptor.digest)) continue;
    visited.add(descriptor.digest);
    const bytes = await readBlob(descriptor.digest);
    if (digestBytes(bytes) !== descriptor.digest) throw new Error("OCI descriptor digest mismatch");
    const document = parseJson(bytes, `blob ${descriptor.digest}`);
    const annotatedSubject = descriptor.annotations?.["vnd.docker.reference.digest"];
    const documentSubject = digestPattern.test(document.subject?.digest ?? "")
      ? document.subject.digest
      : null;
    const annotationSubject = digestPattern.test(annotatedSubject ?? "") ? annotatedSubject : null;
    if (documentSubject && annotationSubject && documentSubject !== annotationSubject) {
      throw new Error("OCI attestation manifest has conflicting subjects");
    }
    const subjectDigest = documentSubject ?? annotationSubject ?? inheritedSubject;
    for (const child of descriptors(document.manifests)) {
      pending.push({ descriptor: child, inheritedSubject: subjectDigest });
    }
    const attestationManifest = descriptor.annotations?.["vnd.docker.reference.type"] === "attestation-manifest"
      || document.artifactType === attestationManifestArtifactType
      || document.artifactType === inTotoMediaType;
    if (!attestationManifest) continue;
    for (const layer of descriptors(document.layers)) {
      if (layer.mediaType !== inTotoMediaType || !digestPattern.test(layer.digest ?? "")) continue;
      const layerBytes = await readBlob(layer.digest);
      if (digestBytes(layerBytes) !== layer.digest) throw new Error("OCI attestation layer digest mismatch");
      const statement = parseJson(layerBytes, `attestation layer ${layer.digest}`);
      const annotatedPredicate = layer.annotations?.["in-toto.io/predicate-type"];
      if (annotatedPredicate !== undefined && annotatedPredicate !== statement.predicateType) {
        throw new Error("OCI attestation predicate annotation does not match its statement");
      }
      const predicateType = statement.predicateType;
      const kind = predicateType === spdxPredicate
        ? "sbom"
        : slsaPredicatePattern.test(predicateType ?? "")
          ? "provenance"
          : null;
      if (!kind) continue;
      if (!digestPattern.test(subjectDigest ?? "")) throw new Error("OCI attestation has no digest-bound subject");
      const allowManifestSubjectBinding = documentSubject !== null || annotationSubject !== null;
      if (!validStatement(
        statement,
        predicateType,
        subjectDigest,
        allowManifestSubjectBinding
      )) {
        throw new Error(`OCI ${kind} attestation statement is incomplete or subject-mismatched`);
      }
      if (found.has(kind)) throw new Error(`OCI layout contains duplicate ${kind} attestations`);
      found.set(kind, {
        digest: descriptor.digest,
        predicateType,
        subjectDigest
      });
    }
  }
  if (!found.has("sbom") || !found.has("provenance")) {
    throw new Error("OCI layout is missing its SPDX SBOM or SLSA provenance attestation");
  }
  for (const record of found.values()) {
    if (!visited.has(record.subjectDigest)) {
      throw new Error("OCI attestation subject is not reachable from the image graph");
    }
  }
  return { sbom: found.get("sbom"), provenance: found.get("provenance") };
}

export async function readOciArchiveAttestations(archivePath, expectedRootDigest, repository) {
  const readEntry = (entry) => {
    const result = spawnSync("tar", ["-xOf", archivePath, entry], {
      encoding: null,
      maxBuffer: 32 * 1024 * 1024
    });
    if (result.error || result.status !== 0 || !Buffer.isBuffer(result.stdout)) {
      throw new Error(`could not read ${entry} from OCI archive`);
    }
    return result.stdout;
  };
  const indexBytes = readEntry("index.json");
  const located = await findOciAttestations(indexBytes, async (digest) => (
    readEntry(`blobs/sha256/${digest.slice("sha256:".length)}`)
  ), expectedRootDigest);
  return Object.fromEntries(Object.entries(located).map(([kind, record]) => [kind, {
    ...record,
    reference: `${repository}@${record.digest}`
  }]));
}

export const ociAttestationContract = Object.freeze({
  spdxPredicate,
  slsaPredicatePattern,
  digestPattern
});
