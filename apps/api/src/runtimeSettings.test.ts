import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  resolveRuntimeSettings,
  runtimeSettingEntriesFromEnv,
  runtimeSettingsInternals,
  upsertRuntimeSetting
} from "./runtimeSettings.js";

describe("runtime settings after provider-control retirement", () => {
  it("exposes only host protection, deterministic parsing, and allowlisted patch controls", () => {
    const settings = resolveRuntimeSettings({
      "automation.safeModeEnabled": "true",
      "automation.safeModeReason": "maintenance",
      "automation.maxHostLoad1m": "4.5",
      "automation.minAvailableMemoryMb": "2048",
      "worker.renderedTableExtractionEnabled": "false",
      "worker.renderedTableMaxRotationsPerPage": "9",
      "autoPatch.baseBranch": "release",
      "autoPatch.openPr": "false"
    });
    assert.deepEqual(settings.automation, {
      safeModeEnabled: true,
      safeModeReason: "maintenance",
      maxHostLoad1m: 4.5,
      minAvailableMemoryMb: 2048
    });
    assert.equal(settings.worker.renderedTableExtractionEnabled, false);
    assert.equal(settings.worker.renderedTableMaxRotationsPerPage, 4);
    assert.equal(settings.autoPatch.baseBranch, "release");
    assert.equal(settings.autoPatch.openPr, false);
    assert.equal("llm" in settings, false);
    assert.equal("provider" in settings.autoPatch, false);
    assert.equal("model" in settings.autoPatch, false);
    assert.equal("maxRunsPerDay" in settings.autoPatch, false);
  });

  it("imports no API, provider, pricing, usage, or monetary settings", () => {
    const entries = runtimeSettingEntriesFromEnv({
      OPENAI_API_KEY: "forbidden",
      OPENAI_MODEL: "forbidden",
      OPENAI_INPUT_COST_PER_1M: "12",
      LLM_DAILY_BUDGET_EUR: "12",
      AUTO_PATCH_MODEL: "forbidden",
      AUTOMATION_SAFE_MODE_ENABLED: "true",
      RENDERED_TABLE_MAX_ROTATIONS_PER_PAGE: "2"
    });
    const values = Object.fromEntries(entries.map((entry) => [entry.key, entry.value]));
    assert.deepEqual(values, {
      "automation.safeModeEnabled": true,
      "worker.renderedTableMaxRotationsPerPage": 2
    });
  });

  it("rejects retired and secret direct writes", async () => {
    const client = {
      async query() { return { rowCount: 1, rows: [] }; }
    } as unknown as Parameters<typeof upsertRuntimeSetting>[0];
    for (const key of [
      "llm.openai.apiKey",
      "llm.provider",
      "worker.llmMaxSpendPerRunEur",
      "worker.renderedTableMaxPagesPerRun",
      "autoPatch.provider",
      "autoPatch.model",
      "autoPatch.maxRunsPerDay",
      "vendor.refreshToken"
    ]) {
      assert.equal(runtimeSettingsInternals.forbiddenRuntimeSetting(key), true);
      await assert.rejects(upsertRuntimeSetting(client, { key, value: "x" }), /retired/u);
    }
    await assert.rejects(
      upsertRuntimeSetting(client, { key: "automation.safeModeReason", value: "x", sensitivity: "secret" }),
      /retired/u
    );
  });

  it("normalizes release-owned automation invariants", async () => {
    const writes: unknown[][] = [];
    const client = {
      async query(_statement: string, values?: unknown[]) {
        writes.push(values ?? []);
        return { rowCount: 1, rows: [] };
      }
    } as unknown as Parameters<typeof upsertRuntimeSetting>[0];
    await upsertRuntimeSetting(client, { key: "autoPatch.enabled", value: false });
    await upsertRuntimeSetting(client, { key: "autoPatch.localMergeEnabled", value: true });
    assert.equal(writes[0]?.[1], "true");
    assert.equal(writes[1]?.[1], "false");
  });
});
