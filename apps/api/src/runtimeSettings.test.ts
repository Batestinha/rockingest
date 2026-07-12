import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { resolveRuntimeSettings, runtimeSettingEntriesFromEnv } from "./runtimeSettings.js";

describe("runtime settings", () => {
  it("defaults to local-only LLM behavior without DB settings", () => {
    const settings = resolveRuntimeSettings();

    assert.equal(settings.llm.provider, "disabled");
    assert.equal(settings.worker.llmAssistMode, "disabled");
    assert.equal(settings.worker.llmReviewMode, "disabled");
  });

  it("uses stored API keys to default provider, worker assist, and runtime review", () => {
    const settings = resolveRuntimeSettings({
      "llm.provider": "disabled",
      "llm.openai.apiKey": "sk-test",
      "worker.llmAssistMode": "disabled",
      "worker.llmReviewMode": "disabled"
    });

    assert.equal(settings.llm.provider, "openai");
    assert.equal(settings.worker.llmAssistMode, "selective");
    assert.equal(settings.worker.llmReviewMode, "selective");
  });

  it("keeps explicit all-pages runtime review mode with an API key", () => {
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

  it("converts legacy env values into runtime settings", () => {
    const entries = runtimeSettingEntriesFromEnv({
      LLM_PROVIDER: "disabled",
      LLM_ASSIST_MODE: "disabled",
      OPENAI_API_KEY: "sk-test",
      OPENAI_COST_CURRENCY: "eur",
      OPENAI_INPUT_COST_PER_1M: "2.5",
      OPENAI_OUTPUT_COST_PER_1M: "10",
      LLM_MAX_PAGES_PER_RUN: "8",
      LLM_MAX_TASKS_PER_RUN: "12"
    });
    const values = Object.fromEntries(entries.map((entry) => [entry.key, entry.value]));

    assert.equal(values["llm.provider"], "openai");
    assert.equal(values["worker.llmAssistMode"], "selective");
    assert.equal(values["worker.llmMaxPagesPerRun"], 8);
    assert.equal(values["worker.llmMaxTasksPerRun"], 12);
    assert.equal(values["llm.openai.pricing.currency"], "eur");
    assert.equal(values["llm.openai.pricing.inputCostPerMillionTokens"], 2.5);
    assert.equal(values["llm.openai.pricing.outputCostPerMillionTokens"], 10);
    assert.equal(entries.find((entry) => entry.key === "llm.openai.apiKey")?.sensitivity, "secret");
  });
});
