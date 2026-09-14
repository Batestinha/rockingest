import { LOCAL_INVENTORY_SCHEMA, validateLocalInventory } from "./lib/local-release-contract.mjs";
export const releaseSchemaVersion = "rockingest.oci-release-inventory.v3";
export const codexCliVersion = "0.153.4";
export const releaseCutoverPhases = Object.freeze({
  subscription_additive: "027_workspace_and_codex_subscription.sql",
  api_control_retirement: "029_immutable_source_artifacts.sql"
});
const digestPattern = /^sha256:[a-f0-9]{64}$/u;

export const releaseTargets = Object.freeze([
  Object.freeze({ role: "database", runtimeKey: "ROCKINGEST_DATABASE_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-database",
    dockerfile: "ops/images/Dockerfile.database" }),
  Object.freeze({ role: "api", runtimeKey: "ROCKINGEST_API_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-api", dockerfile: "apps/api/Dockerfile" }),
  Object.freeze({ role: "web", runtimeKey: "ROCKINGEST_WEB_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-web", dockerfile: "apps/web/Dockerfile" }),
  Object.freeze({ role: "gateway", runtimeKey: "ROCKINGEST_GATEWAY_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-gateway",
    dockerfile: "ops/images/Dockerfile.gateway" }),
  Object.freeze({ role: "ingestion", runtimeKey: "ROCKINGEST_INGESTION_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-ingestion",
    dockerfile: "workers/ingestion/Dockerfile" }),
  Object.freeze({ role: "web-capture", runtimeKey: "ROCKINGEST_WEB_CAPTURE_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-web-capture",
    dockerfile: "workers/web_capture/Dockerfile" }),
  Object.freeze({ role: "automation", runtimeKey: "ROCKINGEST_AUTOMATION_IMAGE",
    repository: "ghcr.io/batestinha/rockingest-automation",
    dockerfile: "workers/auto_patch/Dockerfile" }),
]);

function invariant(condition, code) {
  if (!condition) throw new Error(code);
}

function exactKeys(value, expected) {
  return value !== null && typeof value === "object" && !Array.isArray(value) &&
    JSON.stringify(Object.keys(value).sort()) === JSON.stringify([...expected].sort());
}

function canonicalTimestamp(value) {
  return typeof value === "string" && Number.isFinite(Date.parse(value))
    && new Date(value).toISOString() === value;
}

export function validateInventoryShape(inventory, { retainedLocal = false } = {}) {
  if (inventory?.schemaVersion === LOCAL_INVENTORY_SCHEMA) return validateLocalInventory(inventory);
  invariant(exactKeys(inventory, [
    "schemaVersion", "createdAt", "source", "composeSha256",
    "codexCliVersion", "cutoverPhase", "migrationCeiling", "providerContracts", "artifacts"
  ]) && inventory.schemaVersion === releaseSchemaVersion, "inventory_schema_invalid");
  invariant(canonicalTimestamp(inventory.createdAt),
  "inventory_created_at_invalid");
  invariant(exactKeys(inventory.source, ["commit", "tree"])
    && /^[a-f0-9]{40}$/u.test(inventory.source?.commit ?? "") &&
    /^[a-f0-9]{40}$/u.test(inventory.source?.tree ?? ""), "inventory_source_invalid");
  invariant(/^[a-f0-9]{64}$/u.test(inventory.composeSha256 ?? ""), "inventory_compose_invalid");
  invariant(inventory.codexCliVersion === codexCliVersion, "inventory_codex_version_invalid");
  invariant(Object.hasOwn(releaseCutoverPhases, inventory.cutoverPhase) &&
    inventory.migrationCeiling === releaseCutoverPhases[inventory.cutoverPhase],
  "inventory_cutover_invalid");
  invariant(exactKeys(inventory.providerContracts, [
    "browserBoundaryVersion", "catalogProposalVersion", "platformCommit", "rockdbCommit"
  ]) && inventory.providerContracts?.browserBoundaryVersion === 3 &&
    inventory.providerContracts?.catalogProposalVersion === 1 &&
    /^[a-f0-9]{40}$/u.test(inventory.providerContracts?.platformCommit ?? "") &&
    /^[a-f0-9]{40}$/u.test(inventory.providerContracts?.rockdbCommit ?? ""),
  "inventory_provider_contracts_invalid");
  invariant(Array.isArray(inventory.artifacts) &&
    inventory.artifacts.length === releaseTargets.length, "inventory_artifacts_invalid");
  for (let index = 0; index < releaseTargets.length; index += 1) {
    const expected = releaseTargets[index];
    const artifact = inventory.artifacts[index];
    if (retainedLocal) {
      invariant(exactKeys(artifact, ["role", "runtimeKey", "reference", "digest"])
        && artifact.role === expected.role && artifact.runtimeKey === expected.runtimeKey
        && digestPattern.test(artifact.digest ?? "")
        && artifact.reference === `${expected.repository}@${artifact.digest}`,
      `inventory_retained_artifact_invalid:${expected.role}`);
      continue;
    }
    const sbom = artifact?.attestations?.sbom;
    const provenance = artifact?.attestations?.provenance;
    invariant(exactKeys(artifact, [
      "role", "runtimeKey", "reference", "digest", "archive", "archiveBytes",
      "archiveSha256", "metadata", "metadataBytes", "metadataSha256", "attestations"
    ]) && exactKeys(artifact.attestations, ["sbom", "provenance"])
      && exactKeys(sbom, ["digest", "predicateType", "subjectDigest", "reference"])
      && exactKeys(provenance, ["digest", "predicateType", "subjectDigest", "reference"])
      && artifact?.role === expected.role && artifact.runtimeKey === expected.runtimeKey &&
      artifact.reference?.startsWith(`${expected.repository}@sha256:`) &&
      artifact.digest === artifact.reference.slice(artifact.reference.indexOf("@") + 1) &&
      digestPattern.test(artifact.digest ?? "") &&
      artifact.archive === `${expected.role}.oci.tar` &&
      artifact.metadata === `${expected.role}.metadata.json` &&
      Number.isSafeInteger(artifact.archiveBytes) && artifact.archiveBytes > 0 &&
      /^[a-f0-9]{64}$/u.test(artifact.archiveSha256 ?? "") &&
      /^[a-f0-9]{64}$/u.test(artifact.metadataSha256 ?? "") &&
      digestPattern.test(sbom?.digest ?? "") &&
      sbom?.reference === `${expected.repository}@${sbom?.digest}` &&
      sbom?.predicateType === "https://spdx.dev/Document" &&
      digestPattern.test(sbom?.subjectDigest ?? "") &&
      digestPattern.test(provenance?.digest ?? "") &&
      provenance?.reference === `${expected.repository}@${provenance?.digest}` &&
      /^https:\/\/slsa\.dev\/provenance\/v[0-9.]+$/u.test(provenance?.predicateType ?? "") &&
      digestPattern.test(provenance?.subjectDigest ?? "") &&
      sbom?.subjectDigest === provenance?.subjectDigest,
    `inventory_artifact_invalid:${expected.role}`);
  }
  return inventory;
}

export function validatePublicationIndex(index, inventory) {
  const expectedReceiptNames = releaseTargets.map((target) => `${target.role}.publication.json`);
  invariant(exactKeys(index, ["schemaVersion", "source", "receipts"])
    && exactKeys(index.source, ["commit", "tree"])
    && index.schemaVersion === "rockingest.oci-publication-index.v1"
    && index.source.commit === inventory.source.commit
    && index.source.tree === inventory.source.tree
    && JSON.stringify(index.receipts) === JSON.stringify(expectedReceiptNames),
  "publication_index_invalid");
  return index;
}

export function validatePublicationReceipt(receipt, target, artifact, source) {
  invariant(releaseTargets.includes(target)
    && exactKeys(receipt, [
      "schemaVersion", "publishedAt", "source", "role", "immutableTag",
      "immutableReference", "digest", "attestations", "attestationsVerified"
    ])
    && exactKeys(receipt.source, ["commit", "tree"])
    && receipt.schemaVersion === "rockingest.oci-publication-receipt.v1"
    && canonicalTimestamp(receipt.publishedAt)
    && receipt.source.commit === source.commit
    && receipt.source.tree === source.tree
    && receipt.role === target.role
    && receipt.digest === artifact.digest
    && receipt.immutableTag === `${target.repository}:rockingest-${source.tree}`
    && receipt.immutableReference === artifact.reference
    && receipt.attestationsVerified === true
    && JSON.stringify(receipt.attestations) === JSON.stringify(artifact.attestations),
  `publication_receipt_invalid:${target.role}`);
  return receipt;
}

export function validateRetainedImageReceipt(receipt, target, artifact, source) {
  invariant(exactKeys(receipt, ["schemaVersion", "verifiedAt", "source", "role",
    "immutableReference", "digest", "imageId", "sourceDeploymentCommit",
    "originalImageSignatureVerified", "certificateIdentity", "certificateIssuer", "nativeVerificationSha256"])
    && receipt.schemaVersion === "rockingest.retained-image-acceptance.v1"
    && canonicalTimestamp(receipt.verifiedAt)
    && exactKeys(receipt.source, ["commit", "tree"])
    && receipt.source.commit === source.commit && receipt.source.tree === source.tree
    && receipt.role === target.role && receipt.immutableReference === artifact.reference
    && receipt.digest === artifact.digest && digestPattern.test(receipt.imageId)
    && /^[a-f0-9]{40}$/u.test(receipt.sourceDeploymentCommit)
    && receipt.originalImageSignatureVerified === true
    && receipt.certificateIdentity === "https://github.com/Batestinha/rockingest/.github/workflows/release-deploy.yml@refs/heads/main"
    && receipt.certificateIssuer === "https://token.actions.githubusercontent.com"
    && /^[a-f0-9]{64}$/u.test(receipt.nativeVerificationSha256),
  `retained_image_receipt_invalid:${target.role}`);
  return receipt;
}

// A required local API addition is not an originally keyless-signed image.
// Its exact build/base/probe evidence is covered by the existing trusted local
// signatures over the inventory and complete deployment bundle.
export function validateLocalApiImageReceipt(receipt, target, artifact, source, principal) {
  invariant(target.role === "api" && exactKeys(receipt, ["schemaVersion", "verifiedAt", "source", "role",
    "immutableReference", "digest", "imageId", "baseReference", "baseImageId",
    "probeSha256", "buildReceiptSha256", "signerPrincipal"])
    && receipt.schemaVersion === "rockingest.local-api-probe-image.v1"
    && canonicalTimestamp(receipt.verifiedAt) && exactKeys(receipt.source, ["commit", "tree"])
    && receipt.source.commit === source.commit && receipt.source.tree === source.tree
    && receipt.role === "api" && receipt.immutableReference === artifact.reference
    && receipt.digest === artifact.digest && digestPattern.test(receipt.imageId)
    && digestPattern.test(receipt.baseImageId)
    && receipt.baseReference.startsWith(`${target.repository}@`)
    && digestPattern.test(receipt.baseReference.slice(target.repository.length + 1))
    && receipt.immutableReference === `${target.repository}@${receipt.digest}`
    && /^[a-f0-9]{64}$/u.test(receipt.probeSha256)
    && /^[a-f0-9]{64}$/u.test(receipt.buildReceiptSha256)
    && /^[a-z0-9][a-z0-9._-]{2,79}$/u.test(principal ?? "")
    && receipt.signerPrincipal === principal, "local_api_image_receipt_invalid");
  return receipt;
}

// Browser API, web and gateway builds may use the provisioned local release authority. The
// signed inventory and bundle bind the build receipt, exact source and image;
// no GitHub certificate or original-image attestation is asserted.
export function validateLocalBrowserImageReceipt(receipt, target, artifact, source, principal) {
  invariant(["api", "web", "gateway"].includes(target.role) && exactKeys(receipt, ["schemaVersion", "verifiedAt", "source", "role",
    "immutableReference", "digest", "imageId", "dockerfile", "dockerfileSha256", "buildReceiptSha256", "signerPrincipal"])
    && receipt.schemaVersion === "rockingest.local-browser-image.v1"
    && canonicalTimestamp(receipt.verifiedAt) && exactKeys(receipt.source, ["commit", "tree"])
    && receipt.source.commit === source.commit && receipt.source.tree === source.tree
    && receipt.role === target.role && receipt.immutableReference === artifact.reference
    && receipt.digest === artifact.digest && digestPattern.test(receipt.imageId)
    && receipt.immutableReference === `${target.repository}@${receipt.digest}`
    && receipt.dockerfile === (target.role === "gateway" ? "ops/images/Dockerfile.gateway" : `apps/${target.role}/Dockerfile`)
    && /^[a-f0-9]{64}$/u.test(receipt.dockerfileSha256)
    && /^[a-f0-9]{64}$/u.test(receipt.buildReceiptSha256)
    && /^[a-z0-9][a-z0-9._-]{2,79}$/u.test(principal ?? "")
    && receipt.signerPrincipal === principal, "local_browser_image_receipt_invalid");
  return receipt;
}
