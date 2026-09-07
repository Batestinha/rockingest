import type pg from "pg";

export type AutoPatchRiskLevel = "low" | "medium" | "high";
export type RuntimeSettingSensitivity = "plain" | "secret";

export interface RuntimeSettings {
  automation: {
    safeModeEnabled: boolean;
    safeModeReason?: string;
    maxHostLoad1m: number;
    minAvailableMemoryMb: number;
  };
  worker: {
    renderedTableExtractionEnabled: boolean;
    renderedTableMaxRotationsPerPage: number;
    renderedTableSparseTextLineThreshold: number;
  };
  autoPatch: {
    enabled: boolean;
    autoQueueEligible: boolean;
    autoMergeEnabled: boolean;
    localMergeEnabled: boolean;
    autoApproveLowRisk: boolean;
    openPr: boolean;
    shadowModeEnabled: boolean;
    allowedRiskLevel: AutoPatchRiskLevel;
    baseBranch: string;
    pollIntervalSeconds: number;
  };
}

export interface RuntimeSettingEntry {
  key: string;
  value: unknown;
  sensitivity?: RuntimeSettingSensitivity;
  description?: string;
}

type Queryable = Pick<pg.Pool | pg.PoolClient, "query">;

const DEFAULT_SETTINGS: RuntimeSettings = {
  automation: {
    safeModeEnabled: false,
    maxHostLoad1m: 6,
    minAvailableMemoryMb: 1536
  },
  worker: {
    renderedTableExtractionEnabled: true,
    renderedTableMaxRotationsPerPage: 4,
    renderedTableSparseTextLineThreshold: 24
  },
  autoPatch: {
    enabled: true,
    autoQueueEligible: true,
    autoMergeEnabled: true,
    localMergeEnabled: false,
    autoApproveLowRisk: true,
    openPr: true,
    shadowModeEnabled: true,
    allowedRiskLevel: "high",
    baseBranch: "main",
    pollIntervalSeconds: 10
  }
};

function optionalString(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function settingNumber(values: Record<string, unknown>, key: string, fallback: number): number {
  const parsed = Number(values[key]);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function settingBoolean(values: Record<string, unknown>, key: string, fallback: boolean): boolean {
  const value = values[key];
  if (typeof value === "boolean") return value;
  if (typeof value === "string") return ["1", "true", "yes", "on"].includes(value.toLowerCase());
  return fallback;
}

export function resolveRuntimeSettings(values: Record<string, unknown> = {}): RuntimeSettings {
  const safeModeReason = optionalString(values["automation.safeModeReason"]);
  return {
    automation: {
      safeModeEnabled: settingBoolean(values, "automation.safeModeEnabled", false),
      ...(safeModeReason ? { safeModeReason } : {}),
      maxHostLoad1m: Math.min(128, Math.max(0, settingNumber(values, "automation.maxHostLoad1m", 6))),
      minAvailableMemoryMb: Math.min(
        1_048_576,
        Math.max(0, Math.trunc(settingNumber(values, "automation.minAvailableMemoryMb", 1536)))
      )
    },
    worker: {
      renderedTableExtractionEnabled: settingBoolean(
        values, "worker.renderedTableExtractionEnabled", true
      ),
      renderedTableMaxRotationsPerPage: Math.min(
        4,
        Math.max(1, Math.trunc(settingNumber(values, "worker.renderedTableMaxRotationsPerPage", 4)))
      ),
      renderedTableSparseTextLineThreshold: Math.max(
        0,
        Math.trunc(settingNumber(values, "worker.renderedTableSparseTextLineThreshold", 24))
      )
    },
    autoPatch: {
      enabled: true,
      autoQueueEligible: true,
      autoMergeEnabled: true,
      localMergeEnabled: false,
      autoApproveLowRisk: true,
      openPr: settingBoolean(values, "autoPatch.openPr", true),
      shadowModeEnabled: settingBoolean(values, "autoPatch.shadowModeEnabled", true),
      allowedRiskLevel: "high",
      baseBranch: optionalString(values["autoPatch.baseBranch"]) ?? "main",
      pollIntervalSeconds: Math.max(
        1,
        Math.trunc(settingNumber(values, "autoPatch.pollIntervalSeconds", 10))
      )
    }
  };
}

function isMissingRuntimeSettingsTable(error: unknown): boolean {
  return typeof error === "object" && error !== null && "code" in error
    && (error as { code?: unknown }).code === "42P01";
}

export async function loadRuntimeSettings(client: Queryable): Promise<RuntimeSettings> {
  try {
    const result = await client.query<{ key: string; valueJson: unknown }>(
      `SELECT key, value_json AS "valueJson" FROM runtime_settings`
    );
    return resolveRuntimeSettings(Object.fromEntries(result.rows.map((row) => [row.key, row.valueJson])));
  } catch (error) {
    if (isMissingRuntimeSettingsTable(error)) return resolveRuntimeSettings();
    throw error;
  }
}

function forbiddenRuntimeSetting(key: string): boolean {
  const lowered = key.toLowerCase();
  return lowered.startsWith("llm.")
    || lowered.startsWith("worker.llm")
    || lowered === "worker.renderedtablemaxpagesperrun"
    || ["autopatch.provider", "autopatch.model", "autopatch.maxrunsperday"].includes(lowered)
    || /api.?key|access.?token|refresh.?token|client.?secret|provider.?secret/u.test(lowered);
}

export async function upsertRuntimeSetting(
  client: Queryable,
  entry: RuntimeSettingEntry,
  importedFromEnvAt?: Date
): Promise<void> {
  if (forbiddenRuntimeSetting(entry.key) || entry.sensitivity === "secret") {
    throw new Error("Provider, pricing, metering, quota, and secret runtime settings are retired.");
  }
  const normalized = normalizeReleaseOwnedSetting(entry);
  await client.query(
    `
      INSERT INTO runtime_settings (key, value_json, sensitivity, description, imported_from_env_at)
      VALUES ($1, $2::jsonb, 'plain', $3, $4)
      ON CONFLICT (key) DO UPDATE
      SET value_json = EXCLUDED.value_json,
          sensitivity = 'plain',
          description = EXCLUDED.description,
          imported_from_env_at = EXCLUDED.imported_from_env_at,
          updated_at = now()
    `,
    [normalized.key, JSON.stringify(normalized.value), normalized.description ?? null, importedFromEnvAt ?? null]
  );
}

function normalizeReleaseOwnedSetting(entry: RuntimeSettingEntry): RuntimeSettingEntry {
  switch (entry.key) {
    case "autoPatch.enabled":
    case "autoPatch.autoQueueEligible":
    case "autoPatch.autoMergeEnabled":
    case "autoPatch.autoApproveLowRisk":
      return { ...entry, value: true, sensitivity: "plain" };
    case "autoPatch.localMergeEnabled":
      return { ...entry, value: false, sensitivity: "plain" };
    case "autoPatch.allowedRiskLevel":
      return { ...entry, value: "high", sensitivity: "plain" };
    default:
      return { ...entry, sensitivity: "plain" };
  }
}

export function runtimeSettingEntriesFromEnv(env: NodeJS.ProcessEnv): RuntimeSettingEntry[] {
  const raw: Array<[string, string, unknown, string]> = [
    ["AUTOMATION_SAFE_MODE_ENABLED", "automation.safeModeEnabled", env.AUTOMATION_SAFE_MODE_ENABLED, "Pause automation without hiding the workspace."],
    ["AUTOMATION_SAFE_MODE_REASON", "automation.safeModeReason", env.AUTOMATION_SAFE_MODE_REASON, "Bounded operator-facing safe-mode reason."],
    ["AUTOMATION_MAX_HOST_LOAD_1M", "automation.maxHostLoad1m", env.AUTOMATION_MAX_HOST_LOAD_1M, "One-minute load admission threshold."],
    ["AUTOMATION_MIN_AVAILABLE_MEMORY_MB", "automation.minAvailableMemoryMb", env.AUTOMATION_MIN_AVAILABLE_MEMORY_MB, "Memory admission threshold in MiB."],
    ["RENDERED_TABLE_EXTRACTION_ENABLED", "worker.renderedTableExtractionEnabled", env.RENDERED_TABLE_EXTRACTION_ENABLED, "Enable deterministic rendered-table extraction."],
    ["RENDERED_TABLE_MAX_ROTATIONS_PER_PAGE", "worker.renderedTableMaxRotationsPerPage", env.RENDERED_TABLE_MAX_ROTATIONS_PER_PAGE, "Bound deterministic page rotations."],
    ["RENDERED_TABLE_SPARSE_TEXT_LINE_THRESHOLD", "worker.renderedTableSparseTextLineThreshold", env.RENDERED_TABLE_SPARSE_TEXT_LINE_THRESHOLD, "Sparse-text render threshold."],
    ["AUTO_PATCH_OPEN_PR", "autoPatch.openPr", env.AUTO_PATCH_OPEN_PR, "Allow reviewed automation to open a pull request."],
    ["AUTO_PATCH_SHADOW_MODE_ENABLED", "autoPatch.shadowModeEnabled", env.AUTO_PATCH_SHADOW_MODE_ENABLED, "Keep patch execution in shadow mode."],
    ["AUTO_PATCH_BASE_BRANCH", "autoPatch.baseBranch", env.AUTO_PATCH_BASE_BRANCH, "Reviewed automation base branch."],
    ["AUTO_PATCH_POLL_INTERVAL_SECONDS", "autoPatch.pollIntervalSeconds", env.AUTO_PATCH_POLL_INTERVAL_SECONDS, "Automation poll interval."]
  ];
  const booleans = new Set([
    "automation.safeModeEnabled",
    "worker.renderedTableExtractionEnabled",
    "autoPatch.openPr",
    "autoPatch.shadowModeEnabled"
  ]);
  const numbers = new Set([
    "automation.maxHostLoad1m",
    "automation.minAvailableMemoryMb",
    "worker.renderedTableMaxRotationsPerPage",
    "worker.renderedTableSparseTextLineThreshold",
    "autoPatch.pollIntervalSeconds"
  ]);
  return raw.flatMap(([environmentKey, key, value, description]) => {
    if (value === undefined || value === "") return [];
    let parsed: unknown = value;
    if (booleans.has(key)) parsed = ["1", "true", "yes", "on"].includes(String(value).toLowerCase());
    if (numbers.has(key)) {
      const number = Number(value);
      if (!Number.isFinite(number)) throw new Error(`${environmentKey} must be numeric.`);
      parsed = number;
    }
    return [{ key, value: parsed, sensitivity: "plain" as const, description }];
  });
}

export async function importRuntimeSettingsFromEnv(
  client: Queryable,
  env: NodeJS.ProcessEnv = process.env,
  importedFromEnvAt = new Date()
): Promise<RuntimeSettingEntry[]> {
  const entries = runtimeSettingEntriesFromEnv(env);
  for (const entry of entries) await upsertRuntimeSetting(client, entry, importedFromEnvAt);
  return entries;
}

export const runtimeSettingsInternals = { DEFAULT_SETTINGS, forbiddenRuntimeSetting };
