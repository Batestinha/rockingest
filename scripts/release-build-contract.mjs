export const releaseSchemaVersion = "rockingest.oci-release-inventory.v1";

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
]);

function invariant(condition, code) {
  if (!condition) throw new Error(code);
}

export function validateInventoryShape(inventory) {
  invariant(inventory?.schemaVersion === releaseSchemaVersion, "inventory_schema_invalid");
  invariant(/^[a-f0-9]{40}$/u.test(inventory.source?.commit ?? "") &&
    /^[a-f0-9]{40}$/u.test(inventory.source?.tree ?? ""), "inventory_source_invalid");
  invariant(Array.isArray(inventory.artifacts) &&
    inventory.artifacts.length === releaseTargets.length, "inventory_artifacts_invalid");
  for (let index = 0; index < releaseTargets.length; index += 1) {
    const expected = releaseTargets[index];
    const artifact = inventory.artifacts[index];
    invariant(artifact?.role === expected.role && artifact.runtimeKey === expected.runtimeKey &&
      artifact.reference?.startsWith(`${expected.repository}@sha256:`) &&
      artifact.digest === artifact.reference.slice(artifact.reference.indexOf("@") + 1) &&
      /^sha256:[a-f0-9]{64}$/u.test(artifact.digest ?? "") &&
      artifact.archive === `${expected.role}.oci.tar` &&
      artifact.metadata === `${expected.role}.metadata.json` &&
      Number.isSafeInteger(artifact.archiveBytes) && artifact.archiveBytes > 0 &&
      /^[a-f0-9]{64}$/u.test(artifact.archiveSha256 ?? "") &&
      /^[a-f0-9]{64}$/u.test(artifact.metadataSha256 ?? ""),
    `inventory_artifact_invalid:${expected.role}`);
  }
  return inventory;
}
