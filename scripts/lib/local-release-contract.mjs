import { createHash } from "node:crypto";
import { releaseTargets, codexCliVersion } from "../release-build-contract.mjs";

export const LOCAL_INVENTORY_SCHEMA = "rockingest.oci-release-inventory.v4";
export const LOCAL_CUTOVER_PHASE = "evidence_review";
export const LOCAL_MIGRATION_CEILING = "045_source_queue_workflow.sql";
const HISTORICAL_EVIDENCE_REVIEW_CEILINGS = Object.freeze([
  "044_ocr_processing_generations.sql",
  "043_required_document_review.sql",
  "039_codex_account_login.sql",
  "038_priority_ingestion_checkpoints.sql",
]);
export const LOCAL_RELEASE_PHASES = Object.freeze({
  local_parser_releases: Object.freeze({ migrationCeiling: "030_local_parser_releases.sql", catalogProposalVersion: 1 }),
  evidence_review: Object.freeze({ migrationCeiling: LOCAL_MIGRATION_CEILING, catalogProposalVersion: 2 }),
});
export const HASH = /^[a-f0-9]{64}$/u;
export const COMMIT = /^[a-f0-9]{40}$/u;
export const DIGEST = /^sha256:[a-f0-9]{64}$/u;
export function requireValue(condition, message) {
  if (!condition) throw new Error(message);
}
export function exactKeys(value, keys) {
  return value !== null && typeof value === "object" && !Array.isArray(value) &&
    JSON.stringify(Object.keys(value).sort()) === JSON.stringify([...keys].sort());
}
export function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value !== null && typeof value === "object") return `{${Object.keys(value).sort()
    .map(key => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  return JSON.stringify(value);
}
export function sha256(value) { return createHash("sha256").update(value).digest("hex"); }
export function validSource(source) {
  return exactKeys(source, ["commit", "tree"]) && COMMIT.test(source.commit) && COMMIT.test(source.tree);
}
export function localReleaseTargets(registry) {
  requireValue(typeof registry === "string" &&
    /^(?:127\.0\.0\.1|169\.254\.74\.1|localhost):[1-9][0-9]{0,4}\/[a-z0-9][a-z0-9/_-]*$/u.test(registry) &&
    !registry.includes("//") && Number(registry.split(":")[1].split("/")[0]) <= 65535,
  "local registry must be an explicit loopback host:port/namespace");
  return releaseTargets.map(target => ({ ...target, repository: `${registry}/rockingest-${target.role}` }));
}
export function validateLocalInventory(value) {
  requireValue(exactKeys(value, ["schemaVersion", "createdAt", "source", "composeSha256", "codexCliVersion",
    "cutoverPhase", "migrationCeiling", "providerContracts", "artifacts", "registry", "verificationSha256"])
    && value.schemaVersion === LOCAL_INVENTORY_SCHEMA, "local_inventory_schema_invalid");
  requireValue(typeof value.createdAt === "string" && Number.isFinite(Date.parse(value.createdAt)) &&
    new Date(value.createdAt).toISOString() === value.createdAt, "local_inventory_date_invalid");
  requireValue(validSource(value.source) && HASH.test(value.composeSha256) && HASH.test(value.verificationSha256),
    "local_inventory_source_or_evidence_invalid");
  const phase = Object.hasOwn(LOCAL_RELEASE_PHASES, value.cutoverPhase) ? LOCAL_RELEASE_PHASES[value.cutoverPhase] : null;
  const compatibleMigration = phase && (value.migrationCeiling === phase.migrationCeiling ||
    (value.cutoverPhase === "evidence_review" && HISTORICAL_EVIDENCE_REVIEW_CEILINGS.includes(value.migrationCeiling)));
  requireValue(value.codexCliVersion === codexCliVersion && compatibleMigration,
    "local_inventory_runtime_invalid");
  const providers = value.providerContracts;
  requireValue(exactKeys(providers, ["browserBoundaryVersion", "catalogProposalVersion", "platformCommit", "rockdbCommit"])
    && providers.browserBoundaryVersion === 3 && providers.catalogProposalVersion === phase.catalogProposalVersion &&
    COMMIT.test(providers.platformCommit) && COMMIT.test(providers.rockdbCommit), "local_inventory_providers_invalid");
  const targets = localReleaseTargets(value.registry);
  requireValue(Array.isArray(value.artifacts) && value.artifacts.length === targets.length, "local_inventory_roles_invalid");
  for (const [index, target] of targets.entries()) {
    const artifact = value.artifacts[index];
    requireValue(exactKeys(artifact, ["role", "runtimeKey", "reference", "digest", "archive", "archiveBytes",
      "archiveSha256", "metadata", "metadataBytes", "metadataSha256", "attestations", "dockerfileSha256"])
      && artifact.role === target.role && artifact.runtimeKey === target.runtimeKey && DIGEST.test(artifact.digest)
      && artifact.reference === `${target.repository}@${artifact.digest}`
      && artifact.archive === `${target.role}.oci.tar` && artifact.metadata === `${target.role}.metadata.json`
      && Number.isSafeInteger(artifact.archiveBytes) && artifact.archiveBytes > 0
      && Number.isSafeInteger(artifact.metadataBytes) && artifact.metadataBytes > 0
      && [artifact.archiveSha256, artifact.metadataSha256, artifact.dockerfileSha256].every(v => HASH.test(v)),
    `local_inventory_artifact_invalid:${target.role}`);
    requireValue(exactKeys(artifact.attestations, ["sbom", "provenance"]), "local_inventory_attestations_invalid");
    for (const [kind, attestation] of Object.entries(artifact.attestations)) {
      requireValue(exactKeys(attestation, ["digest", "predicateType", "subjectDigest", "reference"])
        && DIGEST.test(attestation.digest) && DIGEST.test(attestation.subjectDigest)
        && attestation.reference === `${target.repository}@${attestation.digest}`
        && (kind === "sbom" ? attestation.predicateType === "https://spdx.dev/Document"
          : /^https:\/\/slsa\.dev\/provenance\/v[0-9.]+$/u.test(attestation.predicateType))
        && attestation.subjectDigest === artifact.attestations.sbom.subjectDigest,
      `local_inventory_attestation_invalid:${target.role}:${kind}`);
    }
  }
  return value;
}
export function validateLocalImageReceipt(receipt, inventory, role, principal) {
  const artifact = inventory.artifacts.find(item => item.role === role);
  const target = localReleaseTargets(inventory.registry).find(item => item.role === role);
  requireValue(artifact && target && exactKeys(receipt, ["schemaVersion", "verifiedAt", "source", "role",
    "immutableReference", "digest", "imageId", "dockerfile", "dockerfileSha256", "buildReceiptSha256", "signerPrincipal"])
    && receipt.schemaVersion === "rockingest.local-image.v1" && validSource(receipt.source)
    && receipt.source.commit === inventory.source.commit && receipt.source.tree === inventory.source.tree
    && receipt.role === role && receipt.immutableReference === artifact.reference && receipt.digest === artifact.digest
    && DIGEST.test(receipt.imageId) && receipt.dockerfile === target.dockerfile
    && receipt.dockerfileSha256 === artifact.dockerfileSha256
    && receipt.buildReceiptSha256 === artifact.metadataSha256
    && typeof receipt.verifiedAt === "string" && Number.isFinite(Date.parse(receipt.verifiedAt))
    && new Date(receipt.verifiedAt).toISOString() === receipt.verifiedAt
    && /^[a-z0-9][a-z0-9._-]{2,79}$/u.test(principal) && receipt.signerPrincipal === principal,
  `local_image_receipt_invalid:${role}`);
  return receipt;
}
