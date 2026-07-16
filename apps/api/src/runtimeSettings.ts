import type pg from "pg";

export type LlmProvider = "disabled" | "openai" | "gemini" | "anthropic";
export type LlmAssistMode = "disabled" | "selective" | "all_pages";
export type LlmReviewMode = "disabled" | "selective" | "all_pages";
export type AutoPatchProvider = "disabled" | "openai";
export type AutoPatchRiskLevel = "low" | "medium" | "high";
export type RuntimeSettingSensitivity = "plain" | "secret";

export interface OpenAiPricingSettings {
  currency: string;
  inputCostPerMillionTokens?: number;
  cachedInputCostPerMillionTokens?: number;
  outputCostPerMillionTokens?: number;
}

export interface RuntimeSettings {
  automation: {
    safeModeEnabled: boolean;
    safeModeReason?: string;
    maxHostLoad1m: number;
    minAvailableMemoryMb: number;
  };
  llm: {
    provider: LlmProvider;
    openAiModel: string;
    openAiPricing: OpenAiPricingSettings;
    monthlyBudgetEur: number;
    dailyBudgetEur: number;
    openAiApiKey?: string;
    geminiApiKey?: string;
    anthropicApiKey?: string;
  };
  worker: {
    llmAssistMode: LlmAssistMode;
    llmMaxPagesPerRun: number;
    llmMaxTasksPerRun: number;
    llmMinDeterministicConfidence: number;
    llmRequestTimeoutSeconds: number;
    llmIncludeImages: boolean;
    llmReviewMode: LlmReviewMode;
    llmReviewMaxPagesPerRun: number;
    llmReviewIncludeImages: boolean;
    llmReviewMinCandidateConfidence: number;
    llmReviewMinFindingSeverity: "low" | "medium" | "high";
    llmMaxSpendPerRunEur: number;
    llmMaxSpendPerDocumentEur: number;
    llmMaxSpendPerTextPageEur: number;
    llmMaxSpendPerImagePageEur: number;
    llmEstimatedTextTaskCostEur: number;
    llmEstimatedImageTaskCostEur: number;
    renderedTableExtractionEnabled: boolean;
    renderedTableMaxPagesPerRun: number;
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
    maxRunsPerDay: number;
    allowedRiskLevel: AutoPatchRiskLevel;
    provider: AutoPatchProvider;
    model: string;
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
    minAvailableMemoryMb: 1024
  },
  llm: {
    provider: "disabled",
    openAiModel: "gpt-5.6",
    openAiPricing: {
      currency: "usd"
    },
    monthlyBudgetEur: 25,
    dailyBudgetEur: 5
  },
  worker: {
    llmAssistMode: "disabled",
    llmMaxPagesPerRun: 20,
    llmMaxTasksPerRun: 12,
    llmMinDeterministicConfidence: 0.72,
    llmRequestTimeoutSeconds: 120,
    llmIncludeImages: true,
    llmReviewMode: "disabled",
    llmReviewMaxPagesPerRun: 10,
    llmReviewIncludeImages: true,
    llmReviewMinCandidateConfidence: 0.82,
    llmReviewMinFindingSeverity: "medium",
    llmMaxSpendPerRunEur: 2,
    llmMaxSpendPerDocumentEur: 1.5,
    llmMaxSpendPerTextPageEur: 0.03,
    llmMaxSpendPerImagePageEur: 0.10,
    llmEstimatedTextTaskCostEur: 0.03,
    llmEstimatedImageTaskCostEur: 0.10,
    renderedTableExtractionEnabled: true,
    renderedTableMaxPagesPerRun: 8,
    renderedTableMaxRotationsPerPage: 4,
    renderedTableSparseTextLineThreshold: 24
  },
  autoPatch: {
    enabled: false,
    autoQueueEligible: false,
    autoMergeEnabled: false,
    localMergeEnabled: false,
    autoApproveLowRisk: false,
    openPr: false,
    shadowModeEnabled: true,
    maxRunsPerDay: 3,
    allowedRiskLevel: "low",
    provider: "disabled",
    model: "gpt-5.6",
    baseBranch: "main",
    pollIntervalSeconds: 10
  }
};

function configured(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function optionalString(value: unknown): string | undefined {
  return configured(value) ? value.trim() : undefined;
}

function settingString(values: Record<string, unknown>, key: string): string | undefined {
  return optionalString(values[key]);
}

function settingProvider(values: Record<string, unknown>, key: string): LlmProvider | undefined {
  const value = settingString(values, key);
  return value === "disabled" || value === "openai" || value === "gemini" || value === "anthropic"
    ? value
    : undefined;
}

function settingAssistMode(values: Record<string, unknown>, key: string): LlmAssistMode | undefined {
  const value = settingString(values, key);
  return value === "disabled" || value === "selective" || value === "all_pages" ? value : undefined;
}

function settingReviewMode(values: Record<string, unknown>, key: string): LlmReviewMode | undefined {
  const value = settingString(values, key);
  return value === "disabled" || value === "selective" || value === "all_pages" ? value : undefined;
}

function settingSeverity(values: Record<string, unknown>, key: string, fallback: "low" | "medium" | "high"): "low" | "medium" | "high" {
  const value = settingString(values, key);
  return value === "low" || value === "medium" || value === "high" ? value : fallback;
}

function settingAutoPatchProvider(values: Record<string, unknown>, key: string): AutoPatchProvider | undefined {
  const value = settingString(values, key);
  return value === "disabled" || value === "openai" ? value : undefined;
}

function settingRiskLevel(values: Record<string, unknown>, key: string, fallback: AutoPatchRiskLevel): AutoPatchRiskLevel {
  const value = settingString(values, key);
  return value === "low" || value === "medium" || value === "high" ? value : fallback;
}

function settingNumber(values: Record<string, unknown>, key: string, fallback: number): number {
  const value = values[key];
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function settingOptionalNonnegativeNumber(values: Record<string, unknown>, key: string): number | undefined {
  const value = values[key];
  if (value === undefined || value === null || value === "") {
    return undefined;
  }
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : undefined;
}

function settingBoolean(values: Record<string, unknown>, key: string, fallback: boolean): boolean {
  const value = values[key];
  if (typeof value === "boolean") {
    return value;
  }
  if (typeof value === "string") {
    return ["1", "true", "yes", "on"].includes(value.toLowerCase());
  }
  return fallback;
}

function derivedProvider(values: Record<string, unknown>): LlmProvider {
  if (configured(values["llm.openai.apiKey"])) {
    return "openai";
  }
  if (configured(values["llm.gemini.apiKey"])) {
    return "gemini";
  }
  if (configured(values["llm.anthropic.apiKey"])) {
    return "anthropic";
  }
  return "disabled";
}

export function resolveRuntimeSettings(values: Record<string, unknown> = {}): RuntimeSettings {
  const providerSetting = settingProvider(values, "llm.provider");
  const providerFromKeys = derivedProvider(values);
  const provider = providerFromKeys !== "disabled" && (!providerSetting || providerSetting === "disabled")
    ? providerFromKeys
    : providerSetting ?? DEFAULT_SETTINGS.llm.provider;

  const assistModeSetting = settingAssistMode(values, "worker.llmAssistMode");
  const llmAssistMode = providerFromKeys !== "disabled" && (!assistModeSetting || assistModeSetting === "disabled")
    ? "selective"
    : assistModeSetting ?? DEFAULT_SETTINGS.worker.llmAssistMode;
  const reviewModeSetting = settingReviewMode(values, "worker.llmReviewMode");
  const llmReviewMode = providerFromKeys !== "disabled" && !("worker.llmReviewMode" in values)
    ? "selective"
    : reviewModeSetting ?? DEFAULT_SETTINGS.worker.llmReviewMode;
  const openAiApiKey = settingString(values, "llm.openai.apiKey");
  const geminiApiKey = settingString(values, "llm.gemini.apiKey");
  const anthropicApiKey = settingString(values, "llm.anthropic.apiKey");
  const openAiInputCost = settingOptionalNonnegativeNumber(values, "llm.openai.pricing.inputCostPerMillionTokens");
  const openAiCachedInputCost = settingOptionalNonnegativeNumber(values, "llm.openai.pricing.cachedInputCostPerMillionTokens");
  const openAiOutputCost = settingOptionalNonnegativeNumber(values, "llm.openai.pricing.outputCostPerMillionTokens");
  const openAiPricing: OpenAiPricingSettings = {
    currency: settingString(values, "llm.openai.pricing.currency") ?? DEFAULT_SETTINGS.llm.openAiPricing.currency,
    ...(openAiInputCost !== undefined ? { inputCostPerMillionTokens: openAiInputCost } : {}),
    ...(openAiCachedInputCost !== undefined ? { cachedInputCostPerMillionTokens: openAiCachedInputCost } : {}),
    ...(openAiOutputCost !== undefined ? { outputCostPerMillionTokens: openAiOutputCost } : {})
  };

  const autoPatchProvider = settingAutoPatchProvider(values, "autoPatch.provider")
    ?? DEFAULT_SETTINGS.autoPatch.provider;
  const automationSafeModeReason = settingString(values, "automation.safeModeReason");

  return {
    automation: {
      safeModeEnabled: settingBoolean(
        values,
        "automation.safeModeEnabled",
        DEFAULT_SETTINGS.automation.safeModeEnabled
      ),
      ...(automationSafeModeReason ? { safeModeReason: automationSafeModeReason } : {}),
      maxHostLoad1m: Math.max(0, settingNumber(
        values,
        "automation.maxHostLoad1m",
        DEFAULT_SETTINGS.automation.maxHostLoad1m
      )),
      minAvailableMemoryMb: Math.max(0, Math.trunc(settingNumber(
        values,
        "automation.minAvailableMemoryMb",
        DEFAULT_SETTINGS.automation.minAvailableMemoryMb
      )))
    },
    llm: {
      provider,
      openAiModel: settingString(values, "llm.openai.model") ?? DEFAULT_SETTINGS.llm.openAiModel,
      openAiPricing,
      monthlyBudgetEur: settingOptionalNonnegativeNumber(values, "llm.monthlyBudgetEur") ?? DEFAULT_SETTINGS.llm.monthlyBudgetEur,
      dailyBudgetEur: settingOptionalNonnegativeNumber(values, "llm.dailyBudgetEur") ?? DEFAULT_SETTINGS.llm.dailyBudgetEur,
      ...(openAiApiKey ? { openAiApiKey } : {}),
      ...(geminiApiKey ? { geminiApiKey } : {}),
      ...(anthropicApiKey ? { anthropicApiKey } : {})
    },
    worker: {
      llmAssistMode,
      llmMaxPagesPerRun: Math.max(0, Math.trunc(settingNumber(
        values,
        "worker.llmMaxPagesPerRun",
        DEFAULT_SETTINGS.worker.llmMaxPagesPerRun
      ))),
      llmMaxTasksPerRun: Math.max(0, Math.trunc(settingNumber(
        values,
        "worker.llmMaxTasksPerRun",
        DEFAULT_SETTINGS.worker.llmMaxTasksPerRun
      ))),
      llmMinDeterministicConfidence: Math.min(1, Math.max(0, settingNumber(
        values,
        "worker.llmMinDeterministicConfidence",
        DEFAULT_SETTINGS.worker.llmMinDeterministicConfidence
      ))),
      llmRequestTimeoutSeconds: Math.max(1, settingNumber(
        values,
        "worker.llmRequestTimeoutSeconds",
        DEFAULT_SETTINGS.worker.llmRequestTimeoutSeconds
      )),
      llmIncludeImages: settingBoolean(
        values,
        "worker.llmIncludeImages",
        DEFAULT_SETTINGS.worker.llmIncludeImages
      ),
      llmReviewMode,
      llmReviewMaxPagesPerRun: Math.max(0, Math.trunc(settingNumber(
        values,
        "worker.llmReviewMaxPagesPerRun",
        DEFAULT_SETTINGS.worker.llmReviewMaxPagesPerRun
      ))),
      llmReviewIncludeImages: settingBoolean(
        values,
        "worker.llmReviewIncludeImages",
        DEFAULT_SETTINGS.worker.llmReviewIncludeImages
      ),
      llmReviewMinCandidateConfidence: Math.min(1, Math.max(0, settingNumber(
        values,
        "worker.llmReviewMinCandidateConfidence",
        DEFAULT_SETTINGS.worker.llmReviewMinCandidateConfidence
      ))),
      llmReviewMinFindingSeverity: settingSeverity(
        values,
        "worker.llmReviewMinFindingSeverity",
        DEFAULT_SETTINGS.worker.llmReviewMinFindingSeverity
      ),
      llmMaxSpendPerRunEur: settingOptionalNonnegativeNumber(values, "worker.llmMaxSpendPerRunEur")
        ?? DEFAULT_SETTINGS.worker.llmMaxSpendPerRunEur,
      llmMaxSpendPerDocumentEur: settingOptionalNonnegativeNumber(values, "worker.llmMaxSpendPerDocumentEur")
        ?? DEFAULT_SETTINGS.worker.llmMaxSpendPerDocumentEur,
      llmMaxSpendPerTextPageEur: settingOptionalNonnegativeNumber(values, "worker.llmMaxSpendPerTextPageEur")
        ?? DEFAULT_SETTINGS.worker.llmMaxSpendPerTextPageEur,
      llmMaxSpendPerImagePageEur: settingOptionalNonnegativeNumber(values, "worker.llmMaxSpendPerImagePageEur")
        ?? DEFAULT_SETTINGS.worker.llmMaxSpendPerImagePageEur,
      llmEstimatedTextTaskCostEur: settingOptionalNonnegativeNumber(values, "worker.llmEstimatedTextTaskCostEur")
        ?? DEFAULT_SETTINGS.worker.llmEstimatedTextTaskCostEur,
      llmEstimatedImageTaskCostEur: settingOptionalNonnegativeNumber(values, "worker.llmEstimatedImageTaskCostEur")
        ?? DEFAULT_SETTINGS.worker.llmEstimatedImageTaskCostEur,
      renderedTableExtractionEnabled: settingBoolean(
        values,
        "worker.renderedTableExtractionEnabled",
        DEFAULT_SETTINGS.worker.renderedTableExtractionEnabled
      ),
      renderedTableMaxPagesPerRun: Math.max(0, Math.trunc(settingNumber(
        values,
        "worker.renderedTableMaxPagesPerRun",
        DEFAULT_SETTINGS.worker.renderedTableMaxPagesPerRun
      ))),
      renderedTableMaxRotationsPerPage: Math.min(4, Math.max(1, Math.trunc(settingNumber(
        values,
        "worker.renderedTableMaxRotationsPerPage",
        DEFAULT_SETTINGS.worker.renderedTableMaxRotationsPerPage
      )))),
      renderedTableSparseTextLineThreshold: Math.max(0, Math.trunc(settingNumber(
        values,
        "worker.renderedTableSparseTextLineThreshold",
        DEFAULT_SETTINGS.worker.renderedTableSparseTextLineThreshold
      )))
    },
    autoPatch: {
      enabled: settingBoolean(values, "autoPatch.enabled", DEFAULT_SETTINGS.autoPatch.enabled),
      autoQueueEligible: settingBoolean(values, "autoPatch.autoQueueEligible", DEFAULT_SETTINGS.autoPatch.autoQueueEligible),
      autoMergeEnabled: settingBoolean(values, "autoPatch.autoMergeEnabled", DEFAULT_SETTINGS.autoPatch.autoMergeEnabled),
      localMergeEnabled: settingBoolean(values, "autoPatch.localMergeEnabled", DEFAULT_SETTINGS.autoPatch.localMergeEnabled),
      autoApproveLowRisk: settingBoolean(values, "autoPatch.autoApproveLowRisk", DEFAULT_SETTINGS.autoPatch.autoApproveLowRisk),
      openPr: settingBoolean(values, "autoPatch.openPr", DEFAULT_SETTINGS.autoPatch.openPr),
      shadowModeEnabled: settingBoolean(values, "autoPatch.shadowModeEnabled", DEFAULT_SETTINGS.autoPatch.shadowModeEnabled),
      maxRunsPerDay: Math.max(0, Math.trunc(settingNumber(
        values,
        "autoPatch.maxRunsPerDay",
        DEFAULT_SETTINGS.autoPatch.maxRunsPerDay
      ))),
      allowedRiskLevel: settingRiskLevel(
        values,
        "autoPatch.allowedRiskLevel",
        DEFAULT_SETTINGS.autoPatch.allowedRiskLevel
      ),
      provider: autoPatchProvider,
      model: settingString(values, "autoPatch.model")
        ?? settingString(values, "llm.openai.model")
        ?? DEFAULT_SETTINGS.autoPatch.model,
      baseBranch: settingString(values, "autoPatch.baseBranch") ?? DEFAULT_SETTINGS.autoPatch.baseBranch,
      pollIntervalSeconds: Math.max(1, settingNumber(
        values,
        "autoPatch.pollIntervalSeconds",
        DEFAULT_SETTINGS.autoPatch.pollIntervalSeconds
      ))
    }
  };
}

export async function loadRuntimeSettings(client: Queryable): Promise<RuntimeSettings> {
  try {
    const result = await client.query<{ key: string; valueJson: unknown }>(
      `SELECT key, value_json AS "valueJson" FROM runtime_settings`
    );
    return resolveRuntimeSettings(Object.fromEntries(result.rows.map((row) => [row.key, row.valueJson])));
  } catch (error) {
    if (isMissingRuntimeSettingsTable(error)) {
      return resolveRuntimeSettings();
    }
    throw error;
  }
}

export async function upsertRuntimeSetting(
  client: Queryable,
  entry: RuntimeSettingEntry,
  importedFromEnvAt?: Date
): Promise<void> {
  await client.query(
    `
      INSERT INTO runtime_settings (key, value_json, sensitivity, description, imported_from_env_at)
      VALUES ($1, $2::jsonb, $3, $4, $5)
      ON CONFLICT (key) DO UPDATE
      SET
        value_json = EXCLUDED.value_json,
        sensitivity = EXCLUDED.sensitivity,
        description = EXCLUDED.description,
        imported_from_env_at = EXCLUDED.imported_from_env_at,
        updated_at = now()
    `,
    [
      entry.key,
      JSON.stringify(entry.value),
      entry.sensitivity ?? "plain",
      entry.description ?? null,
      importedFromEnvAt ?? null
    ]
  );
}

export async function importRuntimeSettingsFromEnv(
  client: Queryable,
  env: NodeJS.ProcessEnv = process.env,
  importedFromEnvAt = new Date()
): Promise<RuntimeSettingEntry[]> {
  const entries = runtimeSettingEntriesFromEnv(env);
  for (const entry of entries) {
    await upsertRuntimeSetting(client, entry, importedFromEnvAt);
  }
  return entries;
}

export function runtimeSettingEntriesFromEnv(env: NodeJS.ProcessEnv): RuntimeSettingEntry[] {
  const rawValues: Record<string, unknown> = {
    "llm.provider": env.LLM_PROVIDER,
    "llm.openai.model": env.OPENAI_MODEL,
    "llm.openai.pricing.currency": env.OPENAI_COST_CURRENCY,
    "llm.openai.pricing.inputCostPerMillionTokens": env.OPENAI_INPUT_COST_PER_1M,
    "llm.openai.pricing.cachedInputCostPerMillionTokens": env.OPENAI_CACHED_INPUT_COST_PER_1M,
    "llm.openai.pricing.outputCostPerMillionTokens": env.OPENAI_OUTPUT_COST_PER_1M,
    "llm.openai.apiKey": env.OPENAI_API_KEY,
    "llm.gemini.apiKey": env.GEMINI_API_KEY,
    "llm.anthropic.apiKey": env.ANTHROPIC_API_KEY,
    "automation.safeModeEnabled": env.AUTOMATION_SAFE_MODE_ENABLED,
    "automation.safeModeReason": env.AUTOMATION_SAFE_MODE_REASON,
    "automation.maxHostLoad1m": env.AUTOMATION_MAX_HOST_LOAD_1M,
    "automation.minAvailableMemoryMb": env.AUTOMATION_MIN_AVAILABLE_MEMORY_MB,
    "worker.llmAssistMode": env.LLM_ASSIST_MODE,
    "worker.llmMaxPagesPerRun": env.LLM_MAX_PAGES_PER_RUN,
    "worker.llmMaxTasksPerRun": env.LLM_MAX_TASKS_PER_RUN,
    "worker.llmMinDeterministicConfidence": env.LLM_MIN_DETERMINISTIC_CONFIDENCE,
    "worker.llmRequestTimeoutSeconds": env.LLM_REQUEST_TIMEOUT_SECONDS,
    "worker.llmIncludeImages": env.LLM_INCLUDE_IMAGES,
    "worker.renderedTableExtractionEnabled": env.RENDERED_TABLE_EXTRACTION_ENABLED,
    "worker.renderedTableMaxPagesPerRun": env.RENDERED_TABLE_MAX_PAGES_PER_RUN,
    "worker.renderedTableMaxRotationsPerPage": env.RENDERED_TABLE_MAX_ROTATIONS_PER_PAGE,
    "worker.renderedTableSparseTextLineThreshold": env.RENDERED_TABLE_SPARSE_TEXT_LINE_THRESHOLD,
    "autoPatch.enabled": env.AUTO_PATCH_ENABLED,
    "autoPatch.autoQueueEligible": env.AUTO_PATCH_AUTO_QUEUE_ELIGIBLE,
    "autoPatch.autoMergeEnabled": env.AUTO_PATCH_AUTO_MERGE_ENABLED,
    "autoPatch.localMergeEnabled": env.AUTO_PATCH_LOCAL_MERGE_ENABLED,
    "autoPatch.autoApproveLowRisk": env.AUTO_PATCH_AUTO_APPROVE_LOW_RISK,
    "autoPatch.openPr": env.AUTO_PATCH_OPEN_PR,
    "autoPatch.shadowModeEnabled": env.AUTO_PATCH_SHADOW_MODE_ENABLED,
    "autoPatch.maxRunsPerDay": env.AUTO_PATCH_MAX_RUNS_PER_DAY,
    "autoPatch.allowedRiskLevel": env.AUTO_PATCH_ALLOWED_RISK_LEVEL,
    "autoPatch.provider": env.AUTO_PATCH_PROVIDER,
    "autoPatch.model": env.AUTO_PATCH_OPENAI_MODEL,
    "autoPatch.baseBranch": env.AUTO_PATCH_BASE_BRANCH,
    "autoPatch.pollIntervalSeconds": env.AUTO_PATCH_POLL_INTERVAL_SECONDS
  };
  const resolved = resolveRuntimeSettings(rawValues);
  const entries: RuntimeSettingEntry[] = [];

  if (resolved.llm.provider !== "disabled" || env.LLM_PROVIDER !== undefined) {
    entries.push({ key: "llm.provider", value: resolved.llm.provider, description: "Structured extraction provider." });
  }
  if (env.OPENAI_MODEL !== undefined) {
    entries.push({ key: "llm.openai.model", value: resolved.llm.openAiModel, description: "OpenAI model for structured extraction." });
  }
  for (const [envKey, settingKey, value, description] of [
    ["OPENAI_COST_CURRENCY", "llm.openai.pricing.currency", resolved.llm.openAiPricing.currency, "Currency for local OpenAI spend estimates."],
    ["OPENAI_INPUT_COST_PER_1M", "llm.openai.pricing.inputCostPerMillionTokens", resolved.llm.openAiPricing.inputCostPerMillionTokens, "OpenAI input token price per 1M tokens for local estimates."],
    ["OPENAI_CACHED_INPUT_COST_PER_1M", "llm.openai.pricing.cachedInputCostPerMillionTokens", resolved.llm.openAiPricing.cachedInputCostPerMillionTokens, "OpenAI cached input token price per 1M tokens for local estimates."],
    ["OPENAI_OUTPUT_COST_PER_1M", "llm.openai.pricing.outputCostPerMillionTokens", resolved.llm.openAiPricing.outputCostPerMillionTokens, "OpenAI output token price per 1M tokens for local estimates."]
  ] as const) {
    if (env[envKey] !== undefined && value !== undefined) {
      entries.push({ key: settingKey, value, description });
    }
  }
  for (const [envKey, settingKey, description] of [
    ["OPENAI_API_KEY", "llm.openai.apiKey", "OpenAI API key for structured extraction."],
    ["GEMINI_API_KEY", "llm.gemini.apiKey", "Gemini API key for structured extraction."],
    ["ANTHROPIC_API_KEY", "llm.anthropic.apiKey", "Anthropic API key for structured extraction."]
  ] as const) {
    const value = optionalString(env[envKey]);
    if (value) {
      entries.push({ key: settingKey, value, sensitivity: "secret", description });
    }
  }
  for (const [envKey, settingKey, value, description] of [
    ["AUTOMATION_SAFE_MODE_ENABLED", "automation.safeModeEnabled", resolved.automation.safeModeEnabled, "Whether background autonomous work should pause before claiming new work."],
    ["AUTOMATION_SAFE_MODE_REASON", "automation.safeModeReason", resolved.automation.safeModeReason ?? "", "Operator-visible reason for automation safe mode."],
    ["AUTOMATION_MAX_HOST_LOAD_1M", "automation.maxHostLoad1m", resolved.automation.maxHostLoad1m, "Maximum one-minute host load before autonomous work pauses. Set to 0 to disable."],
    ["AUTOMATION_MIN_AVAILABLE_MEMORY_MB", "automation.minAvailableMemoryMb", resolved.automation.minAvailableMemoryMb, "Minimum available host memory in MB before autonomous work pauses. Set to 0 to disable."]
  ] as const) {
    if (env[envKey] !== undefined) {
      entries.push({ key: settingKey, value, description });
    }
  }
  if (resolved.worker.llmAssistMode !== "disabled" || env.LLM_ASSIST_MODE !== undefined) {
    entries.push({ key: "worker.llmAssistMode", value: resolved.worker.llmAssistMode, description: "Worker LLM assistance mode." });
  }
  for (const [envKey, settingKey, value, description] of [
    ["LLM_MAX_PAGES_PER_RUN", "worker.llmMaxPagesPerRun", resolved.worker.llmMaxPagesPerRun, "Maximum pages per ingestion run sent for LLM assistance."],
    ["LLM_MAX_TASKS_PER_RUN", "worker.llmMaxTasksPerRun", resolved.worker.llmMaxTasksPerRun, "Maximum structured extraction tasks per ingestion run sent for LLM assistance."],
    ["LLM_MIN_DETERMINISTIC_CONFIDENCE", "worker.llmMinDeterministicConfidence", resolved.worker.llmMinDeterministicConfidence, "Minimum deterministic confidence before LLM triage is considered low-confidence."],
    ["LLM_REQUEST_TIMEOUT_SECONDS", "worker.llmRequestTimeoutSeconds", resolved.worker.llmRequestTimeoutSeconds, "Worker timeout for structured extraction requests."],
    ["LLM_INCLUDE_IMAGES", "worker.llmIncludeImages", resolved.worker.llmIncludeImages, "Whether worker LLM requests include page images when available."],
    ["RENDERED_TABLE_EXTRACTION_ENABLED", "worker.renderedTableExtractionEnabled", resolved.worker.renderedTableExtractionEnabled, "Whether the worker runs local rendered-page table extraction."],
    ["RENDERED_TABLE_MAX_PAGES_PER_RUN", "worker.renderedTableMaxPagesPerRun", resolved.worker.renderedTableMaxPagesPerRun, "Maximum pages per ingestion run that may invoke rendered-page table OCR."],
    ["RENDERED_TABLE_MAX_ROTATIONS_PER_PAGE", "worker.renderedTableMaxRotationsPerPage", resolved.worker.renderedTableMaxRotationsPerPage, "Maximum rendered page orientations to try per page."],
    ["RENDERED_TABLE_SPARSE_TEXT_LINE_THRESHOLD", "worker.renderedTableSparseTextLineThreshold", resolved.worker.renderedTableSparseTextLineThreshold, "Sparse text threshold for rendered-page table extraction."]
  ] as const) {
    if (env[envKey] !== undefined) {
      entries.push({ key: settingKey, value, description });
    }
  }

  for (const [envKey, settingKey, value, description] of [
    ["AUTO_PATCH_ENABLED", "autoPatch.enabled", resolved.autoPatch.enabled, "Whether the autonomous parser patch worker can claim queued patch runs."],
    ["AUTO_PATCH_AUTO_QUEUE_ELIGIBLE", "autoPatch.autoQueueEligible", resolved.autoPatch.autoQueueEligible, "Whether the autonomous parser patch worker can queue eligible parser gaps without a manual click."],
    ["AUTO_PATCH_AUTO_MERGE_ENABLED", "autoPatch.autoMergeEnabled", resolved.autoPatch.autoMergeEnabled, "Whether low-risk approved patch runs can be auto-merged."],
    ["AUTO_PATCH_LOCAL_MERGE_ENABLED", "autoPatch.localMergeEnabled", resolved.autoPatch.localMergeEnabled, "Whether low-risk approved patch runs can be merged directly into the local base branch by the deployer."],
    ["AUTO_PATCH_AUTO_APPROVE_LOW_RISK", "autoPatch.autoApproveLowRisk", resolved.autoPatch.autoApproveLowRisk, "Whether autonomously queued low-risk parser patches are approved for auto-merge after verification."],
    ["AUTO_PATCH_OPEN_PR", "autoPatch.openPr", resolved.autoPatch.openPr, "Whether verified auto patches should open draft PRs."],
    ["AUTO_PATCH_SHADOW_MODE_ENABLED", "autoPatch.shadowModeEnabled", resolved.autoPatch.shadowModeEnabled, "Whether auto patch runs record baseline-vs-patched shadow diff reports."],
    ["AUTO_PATCH_MAX_RUNS_PER_DAY", "autoPatch.maxRunsPerDay", resolved.autoPatch.maxRunsPerDay, "Maximum auto patch runs claimed per day."],
    ["AUTO_PATCH_ALLOWED_RISK_LEVEL", "autoPatch.allowedRiskLevel", resolved.autoPatch.allowedRiskLevel, "Maximum patch-run risk level the worker may claim."],
    ["AUTO_PATCH_PROVIDER", "autoPatch.provider", resolved.autoPatch.provider, "Patch synthesis provider."],
    ["AUTO_PATCH_OPENAI_MODEL", "autoPatch.model", resolved.autoPatch.model, "OpenAI model for patch synthesis."],
    ["AUTO_PATCH_BASE_BRANCH", "autoPatch.baseBranch", resolved.autoPatch.baseBranch, "Default base branch for generated parser patches."],
    ["AUTO_PATCH_POLL_INTERVAL_SECONDS", "autoPatch.pollIntervalSeconds", resolved.autoPatch.pollIntervalSeconds, "Auto patch worker polling interval."]
  ] as const) {
    if (env[envKey] !== undefined) {
      entries.push({ key: settingKey, value, description });
    }
  }

  return entries;
}

function isMissingRuntimeSettingsTable(error: unknown): boolean {
  return typeof error === "object" && error !== null && "code" in error && (error as { code?: unknown }).code === "42P01";
}
