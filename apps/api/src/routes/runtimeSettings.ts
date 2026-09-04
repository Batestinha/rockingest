import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { requireInternalBearer } from "../internalAuthorization.js";
import { loadRuntimeSettings, upsertRuntimeSetting, type RuntimeSettings } from "../runtimeSettings.js";

const UpsertSettingBodySchema = z.object({
  value: z.unknown(),
  sensitivity: z.enum(["plain", "secret"]).default("plain"),
  description: z.string().optional()
});

function redactSetting(row: Record<string, unknown>): Record<string, unknown> {
  const sensitivity = row.sensitivity;
  if (sensitivity !== "secret") {
    return row;
  }
  return {
    ...row,
    valueJson: row.valueJson === null || row.valueJson === undefined || row.valueJson === ""
      ? null
      : { configured: true }
  };
}

function redactEffectiveSettings(settings: RuntimeSettings): RuntimeSettings {
  return settings;
}

export async function registerRuntimeSettingsRoutes(
  app: FastifyInstance,
  internalMutationToken?: string
): Promise<void> {
  app.get("/api/runtime-settings", async () => {
    const rows = await pool.query(
      `
        SELECT
          key,
          value_json AS "valueJson",
          sensitivity,
          description,
          imported_from_env_at AS "importedFromEnvAt",
          updated_at AS "updatedAt"
        FROM runtime_settings
        ORDER BY key ASC
      `
    );
    const effective = await loadRuntimeSettings(pool);
    return { settings: rows.rows.map(redactSetting), effective: redactEffectiveSettings(effective) };
  });

  app.put("/api/runtime-settings/:key", async (request, reply) => {
    if (!internalMutationToken) {
      return reply.code(503).send({ error: "internal_mutation_disabled" });
    }
    try {
      requireInternalBearer(request, internalMutationToken);
    } catch {
      return reply.code(401).send({ error: "internal_authorization_failed" });
    }
    const ParamsSchema = z.object({ key: z.string().min(1).max(160) });
    const params = ParamsSchema.parse(request.params);
    const body = UpsertSettingBodySchema.parse(request.body ?? {});
    await upsertRuntimeSetting(pool, {
      key: params.key,
      value: body.value,
      sensitivity: body.sensitivity,
      ...(body.description ? { description: body.description } : {})
    });
    return { ok: true, effective: redactEffectiveSettings(await loadRuntimeSettings(pool)) };
  });
}
