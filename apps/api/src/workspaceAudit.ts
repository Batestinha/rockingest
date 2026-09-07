import type { WorkspaceActor } from "./workspaceAuthorization.js";

export type WorkspaceAuditClient = {
  query: (
    statement: string,
    values?: unknown[]
  ) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

const MAX_AUDIT_DETAILS_BYTES = 8_000;
const sensitiveKeyPattern = /(?:authorization|cookie|credential|password|secret|token|email|displayname)/iu;

function assertBoundedNonSecretDetails(value: unknown, path = "details", depth = 0): void {
  if (depth > 5) {
    throw new Error("Workspace audit details exceed the maximum nesting depth.");
  }
  if (value === null || typeof value === "string" || typeof value === "boolean") return;
  if (typeof value === "number" && Number.isFinite(value)) return;
  if (Array.isArray(value)) {
    if (value.length > 100) throw new Error("Workspace audit detail arrays are too large.");
    value.forEach((item, index) => assertBoundedNonSecretDetails(item, `${path}[${index}]`, depth + 1));
    return;
  }
  if (typeof value !== "object") {
    throw new Error(`Workspace audit ${path} contains an unsupported value.`);
  }
  for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
    if (sensitiveKeyPattern.test(key)) {
      throw new Error(`Workspace audit details may not contain sensitive key ${key}.`);
    }
    assertBoundedNonSecretDetails(child, `${path}.${key}`, depth + 1);
  }
}

export async function recordWorkspaceAuditEvent(
  client: WorkspaceAuditClient,
  input: {
    actor: WorkspaceActor;
    action: string;
    resourceType: string;
    resourceId: string;
    details?: Record<string, unknown>;
  }
): Promise<Record<string, unknown>> {
  const details = input.details ?? {};
  assertBoundedNonSecretDetails(details);
  if (Buffer.byteLength(JSON.stringify(details), "utf8") > MAX_AUDIT_DETAILS_BYTES) {
    throw new Error("Workspace audit details exceed the bounded payload size.");
  }
  const result = await client.query(
    `
      INSERT INTO workspace_audit_events (
        topomare_user_id, action, resource_type, resource_id, details_json
      )
      VALUES ($1, $2, $3, $4, $5)
      RETURNING
        id::text,
        topomare_user_id::text AS "topomareUserId",
        action,
        resource_type AS "resourceType",
        resource_id AS "resourceId",
        details_json AS details,
        occurred_at AS "occurredAt"
    `,
    [
      input.actor.topomareUserId,
      input.action,
      input.resourceType,
      input.resourceId,
      details
    ]
  );
  const event = result.rows[0];
  if (!event) throw new Error("Workspace audit event was not recorded.");
  return event;
}

export const workspaceAuditInternals = {
  assertBoundedNonSecretDetails,
  MAX_AUDIT_DETAILS_BYTES
};
