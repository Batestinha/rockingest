import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { resolveRuntimeSettings, runtimeSettingEntriesFromEnv, upsertRuntimeSetting } from "./runtimeSettings.js";

describe("runtime settings", () => {
  it("defaults to Codex-local review and patch automation without DB settings", () => {
    const settings = resolveRuntimeSettings();

    assert.equal(settings.llm.provider, "codex_local");
    assert.equal(settings.worker.llmAssistMode, "disabled");
    assert.equal(settings.worker.llmReviewMode, "all_pages");
    assert.equal(settings.llm.monthlyBudgetEur, 200);
    assert.equal(settings.llm.dailyBudgetEur, 20);
    assert.equal(settings.automation.safeModeEnabled, false);
    assert.equal(settings.automation.maxHostLoad1m, 6);
    assert.equal(settings.automation.minAvailableMemoryMb, 1536);
    assert.equal(settings.worker.llmMaxSpendPerRunEur, 2);
    assert.equal(settings.worker.llmMaxSpendPerDocumentEur, 1.5);
    assert.equal(settings.worker.renderedTableExtractionEnabled, true);
    assert.equal(settings.worker.renderedTableMaxPagesPerRun, 8);
    assert.equal(settings.worker.renderedTableMaxRotationsPerPage, 4);
    assert.equal(settings.worker.renderedTableSparseTextLineThreshold, 24);
    assert.equal(settings.autoPatch.enabled, true);
    assert.equal(settings.autoPatch.autoQueueEligible, true);
    assert.equal(settings.autoPatch.provider, "codex_local");
    assert.equal(settings.autoPatch.autoMergeEnabled, true);
    assert.equal(settings.autoPatch.localMergeEnabled, false);
    assert.equal(settings.autoPatch.autoApproveLowRisk, true);
    assert.equal(settings.autoPatch.allowedRiskLevel, "high");
    assert.equal(settings.autoPatch.maxRunsPerDay, 0);
    assert.equal(settings.autoPatch.model, "gpt-5.6-sol");
    assert.equal(settings.autoPatch.baseBranch, "main");
  });

  it("does not inherit the generic LLM model for Codex-local auto-patch", () => {
    const settings = resolveRuntimeSettings({
      "llm.openai.model": "gpt-5.6"
    });

    assert.equal(settings.llm.openAiModel, "gpt-5.6");
    assert.equal(settings.autoPatch.model, "gpt-5.6-sol");
  });

  it("ignores stored API keys and legacy disable values for Codex review", () => {
    const settings = resolveRuntimeSettings({
      "llm.provider": "disabled",
      "llm.openai.apiKey": "sk-test",
      "worker.llmAssistMode": "disabled",
      "worker.llmReviewMode": "disabled"
    });

    assert.equal(settings.llm.provider, "codex_local");
    assert.equal(settings.worker.llmAssistMode, "disabled");
    assert.equal(settings.worker.llmReviewMode, "all_pages");
  });

  it("keeps Codex runtime review required when stale settings try to disable it", () => {
    const settings = resolveRuntimeSettings({
      "llm.openai.apiKey": "sk-test",
      "worker.llmReviewMode": "disabled"
    });

    assert.equal(settings.worker.llmReviewMode, "all_pages");
  });

  it("keeps Codex runtime review required when all-pages is explicit", () => {
    const settings = resolveRuntimeSettings({
      "llm.openai.apiKey": "sk-test",
      "worker.llmReviewMode": "all_pages"
    });

    assert.equal(settings.worker.llmReviewMode, "all_pages");
  });

  it("resolves DB-backed OpenAI pricing settings", () => {
    const settings = resolveRuntimeSettings({
      "llm.openai.pricing.currency": "eur",
      "llm.openai.pricing.inputCostPerMillionTokens": "2.5",
      "llm.openai.pricing.cachedInputCostPerMillionTokens": 0.25,
      "llm.openai.pricing.outputCostPerMillionTokens": "10"
    });

    assert.deepEqual(settings.llm.openAiPricing, {
      currency: "eur",
      inputCostPerMillionTokens: 2.5,
      cachedInputCostPerMillionTokens: 0.25,
      outputCostPerMillionTokens: 10
    });
  });

  it("keeps the release-owned model ceilings while resolving per-run limits", () => {
    const settings = resolveRuntimeSettings({
      "llm.monthlyBudgetEur": "40",
      "llm.dailyBudgetEur": "6",
      "worker.llmMaxSpendPerRunEur": "2.5",
      "worker.llmMaxSpendPerDocumentEur": "1.25",
      "worker.llmMaxSpendPerTextPageEur": "0.04",
      "worker.llmMaxSpendPerImagePageEur": "0.12",
      "worker.llmEstimatedTextTaskCostEur": "0.02",
      "worker.llmEstimatedImageTaskCostEur": "0.08"
    });

    assert.equal(settings.llm.monthlyBudgetEur, 200);
    assert.equal(settings.llm.dailyBudgetEur, 20);
    assert.equal(settings.worker.llmMaxSpendPerRunEur, 2.5);
    assert.equal(settings.worker.llmMaxSpendPerDocumentEur, 1.25);
    assert.equal(settings.worker.llmMaxSpendPerTextPageEur, 0.04);
    assert.equal(settings.worker.llmMaxSpendPerImagePageEur, 0.12);
    assert.equal(settings.worker.llmEstimatedTextTaskCostEur, 0.02);
    assert.equal(settings.worker.llmEstimatedImageTaskCostEur, 0.08);
  });

  it("resolves DB-backed rendered table extraction settings", () => {
    const settings = resolveRuntimeSettings({
      "worker.renderedTableExtractionEnabled": "false",
      "worker.renderedTableMaxPagesPerRun": "3",
      "worker.renderedTableMaxRotationsPerPage": "9",
      "worker.renderedTableSparseTextLineThreshold": "12"
    });

    assert.equal(settings.worker.renderedTableExtractionEnabled, false);
    assert.equal(settings.worker.renderedTableMaxPagesPerRun, 3);
    assert.equal(settings.worker.renderedTableMaxRotationsPerPage, 4);
    assert.equal(settings.worker.renderedTableSparseTextLineThreshold, 12);
  });

  it("resolves DB-backed auto-patch rollout settings", () => {
    const settings = resolveRuntimeSettings({
      "autoPatch.enabled": "false",
      "autoPatch.autoQueueEligible": "true",
      "autoPatch.autoMergeEnabled": true,
      "autoPatch.localMergeEnabled": "true",
      "autoPatch.autoApproveLowRisk": "1",
      "autoPatch.openPr": "1",
      "autoPatch.shadowModeEnabled": "false",
      "autoPatch.maxRunsPerDay": "7",
      "autoPatch.allowedRiskLevel": "medium",
      "autoPatch.provider": "disabled",
      "autoPatch.model": "gpt-5.6-codex",
      "autoPatch.baseBranch": "develop",
      "autoPatch.pollIntervalSeconds": "15"
    });

    assert.equal(settings.autoPatch.enabled, true);
    assert.equal(settings.autoPatch.autoQueueEligible, true);
    assert.equal(settings.autoPatch.autoMergeEnabled, true);
    assert.equal(settings.autoPatch.localMergeEnabled, false);
    assert.equal(settings.autoPatch.autoApproveLowRisk, true);
    assert.equal(settings.autoPatch.openPr, true);
    assert.equal(settings.autoPatch.shadowModeEnabled, false);
    assert.equal(settings.autoPatch.maxRunsPerDay, 0);
    assert.equal(settings.autoPatch.allowedRiskLevel, "high");
    assert.equal(settings.autoPatch.provider, "codex_local");
    assert.equal(settings.autoPatch.model, "gpt-5.6-codex");
    assert.equal(settings.autoPatch.baseBranch, "develop");
    assert.equal(settings.autoPatch.pollIntervalSeconds, 15);
  });

  it("resolves DB-backed automation safety settings", () => {
    const settings = resolveRuntimeSettings({
      "automation.safeModeEnabled": "true",
      "automation.safeModeReason": "operator maintenance",
      "automation.maxHostLoad1m": "4.5",
      "automation.minAvailableMemoryMb": "2048"
    });

    assert.equal(settings.automation.safeModeEnabled, true);
    assert.equal(settings.automation.safeModeReason, "operator maintenance");
    assert.equal(settings.automation.maxHostLoad1m, 6);
    assert.equal(settings.automation.minAvailableMemoryMb, 1536);
  });

  it("imports supported env values and ignores legacy Codex-disable settings", () => {
    const entries = runtimeSettingEntriesFromEnv({
      LLM_PROVIDER: "disabled",
      AUTOMATION_SAFE_MODE_ENABLED: "true",
      AUTOMATION_SAFE_MODE_REASON: "maintenance",
      AUTOMATION_MAX_HOST_LOAD_1M: "5",
      AUTOMATION_MIN_AVAILABLE_MEMORY_MB: "1536",
      LLM_ASSIST_MODE: "disabled",
      OPENAI_API_KEY: "sk-test",
      OPENAI_COST_CURRENCY: "eur",
      OPENAI_INPUT_COST_PER_1M: "2.5",
      OPENAI_OUTPUT_COST_PER_1M: "10",
      LLM_MAX_PAGES_PER_RUN: "8",
      LLM_MAX_TASKS_PER_RUN: "12",
      RENDERED_TABLE_EXTRACTION_ENABLED: "true",
      RENDERED_TABLE_MAX_PAGES_PER_RUN: "4",
      RENDERED_TABLE_MAX_ROTATIONS_PER_PAGE: "2",
      RENDERED_TABLE_SPARSE_TEXT_LINE_THRESHOLD: "10",
      AUTO_PATCH_ENABLED: "false",
      AUTO_PATCH_PROVIDER: "disabled",
      AUTO_PATCH_ALLOWED_RISK_LEVEL: "medium",
      AUTO_PATCH_MAX_RUNS_PER_DAY: "4",
      AUTO_PATCH_OPEN_PR: "true",
      AUTO_PATCH_AUTO_QUEUE_ELIGIBLE: "true",
      AUTO_PATCH_AUTO_APPROVE_LOW_RISK: "true",
      AUTO_PATCH_LOCAL_MERGE_ENABLED: "true",
      AUTO_PATCH_AUTO_MERGE_ENABLED: "false",
      AUTO_PATCH_MODEL: "codex-review"
    });
    const values = Object.fromEntries(entries.map((entry) => [entry.key, entry.value]));

    assert.equal(values["llm.provider"], undefined);
    assert.equal(values["automation.safeModeEnabled"], true);
    assert.equal(values["automation.safeModeReason"], "maintenance");
    assert.equal(values["automation.maxHostLoad1m"], 6);
    assert.equal(values["automation.minAvailableMemoryMb"], 1536);
    assert.equal(values["worker.llmAssistMode"], undefined);
    assert.equal(values["worker.llmMaxPagesPerRun"], 8);
    assert.equal(values["worker.llmMaxTasksPerRun"], 12);
    assert.equal(values["worker.renderedTableExtractionEnabled"], true);
    assert.equal(values["worker.renderedTableMaxPagesPerRun"], 4);
    assert.equal(values["worker.renderedTableMaxRotationsPerPage"], 2);
    assert.equal(values["worker.renderedTableSparseTextLineThreshold"], 10);
    assert.equal(values["llm.openai.pricing.currency"], "eur");
    assert.equal(values["llm.openai.pricing.inputCostPerMillionTokens"], 2.5);
    assert.equal(values["llm.openai.pricing.outputCostPerMillionTokens"], 10);
    assert.equal(values["autoPatch.openPr"], true);
    assert.equal(values["autoPatch.model"], "codex-review");
    assert.equal(values["autoPatch.enabled"], undefined);
    assert.equal(values["autoPatch.provider"], undefined);
    assert.equal(values["autoPatch.allowedRiskLevel"], undefined);
    assert.equal(values["autoPatch.maxRunsPerDay"], undefined);
    assert.equal(values["autoPatch.autoQueueEligible"], undefined);
    assert.equal(values["autoPatch.autoApproveLowRisk"], undefined);
    assert.equal(values["autoPatch.localMergeEnabled"], undefined);
    assert.equal(values["autoPatch.autoMergeEnabled"], undefined);
    assert.equal(entries.some((entry) => entry.key === "llm.openai.apiKey"), false);
  });

  it("normalizes direct setting writes for required Codex paths", async () => {
    const writes: unknown[][] = [];
    const client = {
      async query(_statement: string, values?: unknown[]) {
        writes.push(values ?? []);
        return { rowCount: 1, rows: [] };
      }
    } as unknown as Parameters<typeof upsertRuntimeSetting>[0];

    await upsertRuntimeSetting(client, { key: "autoPatch.enabled", value: false });
    await upsertRuntimeSetting(client, { key: "autoPatch.provider", value: "disabled" });
    await upsertRuntimeSetting(client, { key: "worker.llmReviewMode", value: "disabled" });
    await upsertRuntimeSetting(client, { key: "llm.dailyBudgetEur", value: 999 });
    await upsertRuntimeSetting(client, { key: "automation.maxHostLoad1m", value: 99 });

    assert.equal(writes[0]?.[1], "true");
    assert.equal(writes[1]?.[1], "\"codex_local\"");
    assert.equal(writes[2]?.[1], "\"all_pages\"");
    assert.equal(writes[3]?.[1], "20");
    assert.equal(writes[4]?.[1], "6");

    await assert.rejects(
      upsertRuntimeSetting(client, { key: "llm.openai.apiKey", value: "must-not-persist" }),
      /encrypted credential API/u
    );
  });
});
