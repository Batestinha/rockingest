import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { resolveRuntimeSettings, runtimeSettingEntriesFromEnv } from "./runtimeSettings.js";

describe("runtime settings", () => {
  it("defaults to local-only LLM behavior without DB settings", () => {
    const settings = resolveRuntimeSettings();

    assert.equal(settings.llm.provider, "disabled");
    assert.equal(settings.worker.llmAssistMode, "disabled");
  });

  it("uses stored API keys to default provider and worker assist", () => {
    const settings = resolveRuntimeSettings({
      "llm.provider": "disabled",
      "llm.openai.apiKey": "sk-test",
      "worker.llmAssistMode": "disabled"
    });

    assert.equal(settings.llm.provider, "openai");
    assert.equal(settings.worker.llmAssistMode, "selective");
  });

  it("converts legacy env values into runtime settings", () => {
    const entries = runtimeSettingEntriesFromEnv({
      LLM_PROVIDER: "disabled",
      LLM_ASSIST_MODE: "disabled",
      OPENAI_API_KEY: "sk-test",
      LLM_MAX_PAGES_PER_RUN: "8"
    });
    const values = Object.fromEntries(entries.map((entry) => [entry.key, entry.value]));

    assert.equal(values["llm.provider"], "openai");
    assert.equal(values["worker.llmAssistMode"], "selective");
    assert.equal(values["worker.llmMaxPagesPerRun"], 8);
    assert.equal(entries.find((entry) => entry.key === "llm.openai.apiKey")?.sensitivity, "secret");
  });
});
