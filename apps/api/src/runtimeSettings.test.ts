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

  it("converts legacy env values into runtime settings", () => {
    const entries = runtimeSettingEntriesFromEnv({
      LLM_PROVIDER: "disabled",
      LLM_ASSIST_MODE: "disabled",
      OPENAI_API_KEY: "sk-test",
      LLM_MAX_PAGES_PER_RUN: "8",
      LLM_MAX_TASKS_PER_RUN: "12"
    });
    const values = Object.fromEntries(entries.map((entry) => [entry.key, entry.value]));

    assert.equal(values["llm.provider"], "openai");
    assert.equal(values["worker.llmAssistMode"], "selective");
    assert.equal(values["worker.llmMaxPagesPerRun"], 8);
    assert.equal(values["worker.llmMaxTasksPerRun"], 12);
    assert.equal(entries.find((entry) => entry.key === "llm.openai.apiKey")?.sensitivity, "secret");
  });
});
