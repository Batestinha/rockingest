export const releaseSchemaVersion = "rockingest.oci-release-inventory.v2";
export const codexCliVersion = "0.152.1";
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

export function validateReleasePriceCatalog(catalog, now = new Date()) {
  invariant(exactKeys(catalog, [
    "schemaVersion", "version", "effectiveFrom", "validUntil", "currency",
    "officialPricingSources", "fx", "longContext", "cacheWriteInputMultiplier", "models"
  ]), "price_catalog_shape_invalid");
  invariant(catalog.schemaVersion === "rockingest.model-price-catalog.v1" &&
    /^\d{4}-\d{2}-\d{2}\.[1-9][0-9]*$/u.test(catalog.version ?? "") &&
    catalog.currency === "USD", "price_catalog_identity_invalid");
  invariant(JSON.stringify(catalog.officialPricingSources) === JSON.stringify([
    "https://developers.openai.com/api/docs/models/gpt-5.6-luna",
    "https://developers.openai.com/api/docs/models/gpt-5.6-sol"
  ]), "price_catalog_sources_invalid");

  const effectiveFrom = Date.parse(catalog.effectiveFrom);
  const validUntil = Date.parse(catalog.validUntil);
  const instant = now.getTime();
  invariant(Number.isFinite(effectiveFrom) && Number.isFinite(validUntil) &&
    effectiveFrom < validUntil && validUntil - effectiveFrom <= 31 * 24 * 60 * 60 * 1000,
  "price_catalog_window_invalid");
  invariant(instant >= effectiveFrom, "price_catalog_not_effective");
  invariant(instant < validUntil, "price_catalog_stale");

  invariant(exactKeys(catalog.fx, [
    "source", "observedAt", "eurPerUsd", "marginBasisPoints"
  ]), "price_catalog_fx_invalid");
  const fxObservedAt = Date.parse(catalog.fx.observedAt);
  invariant(catalog.fx.source ===
    "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html" &&
    Number.isFinite(fxObservedAt) && fxObservedAt <= effectiveFrom &&
    effectiveFrom - fxObservedAt <= 24 * 60 * 60 * 1000 &&
    Number.isFinite(catalog.fx.eurPerUsd) && catalog.fx.eurPerUsd > 0 &&
    Number.isInteger(catalog.fx.marginBasisPoints) &&
    catalog.fx.marginBasisPoints >= 1000 && catalog.fx.marginBasisPoints <= 5000,
  "price_catalog_fx_invalid");
  invariant(exactKeys(catalog.longContext, [
    "inputTokenThreshold", "inputMultiplier", "outputMultiplier"
  ]) && catalog.longContext.inputTokenThreshold === 272000 &&
    catalog.longContext.inputMultiplier === 2 && catalog.longContext.outputMultiplier === 1.5 &&
    catalog.cacheWriteInputMultiplier === 1.25,
  "price_catalog_multipliers_invalid");
  invariant(exactKeys(catalog.models, ["gpt-5.6-luna", "gpt-5.6-sol"]),
    "price_catalog_models_invalid");
  const officialRates = {
    "gpt-5.6-luna": {
      inputUsdPerMillionTokens: 0.2,
      cachedInputUsdPerMillionTokens: 0.02,
      outputUsdPerMillionTokens: 1.2
    },
    "gpt-5.6-sol": {
      inputUsdPerMillionTokens: 4,
      cachedInputUsdPerMillionTokens: 0.4,
      outputUsdPerMillionTokens: 20
    }
  };
  for (const model of ["gpt-5.6-luna", "gpt-5.6-sol"]) {
    const rates = catalog.models[model];
    invariant(exactKeys(rates, [
      "inputUsdPerMillionTokens", "cachedInputUsdPerMillionTokens", "outputUsdPerMillionTokens"
    ]) && JSON.stringify(rates) === JSON.stringify(officialRates[model]),
    `price_catalog_rates_invalid:${model}`);
  }
  return catalog;
}

export function validateInventoryShape(inventory) {
  invariant(exactKeys(inventory, [
    "schemaVersion", "createdAt", "source", "composeSha256", "priceCatalog",
    "codexCliVersion", "providerContracts", "artifacts"
  ]) && inventory.schemaVersion === releaseSchemaVersion, "inventory_schema_invalid");
  invariant(canonicalTimestamp(inventory.createdAt),
  "inventory_created_at_invalid");
  invariant(exactKeys(inventory.source, ["commit", "tree"])
    && /^[a-f0-9]{40}$/u.test(inventory.source?.commit ?? "") &&
    /^[a-f0-9]{40}$/u.test(inventory.source?.tree ?? ""), "inventory_source_invalid");
  invariant(/^[a-f0-9]{64}$/u.test(inventory.composeSha256 ?? ""), "inventory_compose_invalid");
  invariant(exactKeys(inventory.priceCatalog, ["version", "sha256"])
    && /^[a-f0-9]{64}$/u.test(inventory.priceCatalog?.sha256 ?? "") &&
    /^\d{4}-\d{2}-\d{2}\.[1-9][0-9]*$/u.test(inventory.priceCatalog?.version ?? ""),
  "inventory_price_catalog_invalid");
  invariant(inventory.codexCliVersion === codexCliVersion, "inventory_codex_version_invalid");
  invariant(exactKeys(inventory.providerContracts, [
    "browserBoundaryVersion", "catalogProposalVersion", "platformCommit", "rockdbCommit"
  ]) && inventory.providerContracts?.browserBoundaryVersion === 2 &&
    inventory.providerContracts?.catalogProposalVersion === 1 &&
    /^[a-f0-9]{40}$/u.test(inventory.providerContracts?.platformCommit ?? "") &&
    /^[a-f0-9]{40}$/u.test(inventory.providerContracts?.rockdbCommit ?? ""),
  "inventory_provider_contracts_invalid");
  invariant(Array.isArray(inventory.artifacts) &&
    inventory.artifacts.length === releaseTargets.length, "inventory_artifacts_invalid");
  for (let index = 0; index < releaseTargets.length; index += 1) {
    const expected = releaseTargets[index];
    const artifact = inventory.artifacts[index];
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
