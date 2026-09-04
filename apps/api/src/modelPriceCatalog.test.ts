import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { describe, it } from "node:test";
import {
  parseModelPriceCatalog,
  requireEffectiveModelPriceCatalog,
  reserveWorstCaseMicroEur,
  settleUsageMicroEur
} from "./modelPriceCatalog.js";

const bytes = await readFile(new URL("../../../ops/production/model-price-catalog.v1.json", import.meta.url));
const loaded = parseModelPriceCatalog(bytes);

describe("release price catalog", () => {
  it("uses the exact official token rates and a ten percent FX margin", () => {
    assert.deepEqual(loaded.catalog.models["gpt-5.6-luna"], {
      inputUsdPerMillionTokens: 0.2,
      cachedInputUsdPerMillionTokens: 0.02,
      outputUsdPerMillionTokens: 1.2
    });
    assert.deepEqual(loaded.catalog.models["gpt-5.6-sol"], {
      inputUsdPerMillionTokens: 4,
      cachedInputUsdPerMillionTokens: 0.4,
      outputUsdPerMillionTokens: 20
    });
    assert.equal(loaded.catalog.fx.marginBasisPoints, 1000);
    assert.match(loaded.sha256, /^[a-f0-9]{64}$/u);
  });

  it("fails closed outside the effective interval or on a digest mismatch", () => {
    assert.doesNotThrow(() => requireEffectiveModelPriceCatalog(loaded, new Date("2026-09-10T00:00:00Z")));
    assert.throws(() => requireEffectiveModelPriceCatalog(loaded, new Date("2026-10-03T00:00:00Z")), /stale/u);
    assert.throws(() => parseModelPriceCatalog(bytes, "0".repeat(64)), /digest/u);
  });

  it("rejects future, stale, or overlong FX-backed catalog windows", () => {
    const catalog = JSON.parse(bytes.toString("utf8"));
    const encoded = (updates: Record<string, unknown>) => Buffer.from(JSON.stringify({
      ...catalog,
      ...updates
    }));
    assert.throws(() => parseModelPriceCatalog(encoded({
      fx: { ...catalog.fx, observedAt: "2026-09-03T15:00:01.000Z" }
    })), /postdates/u);
    assert.throws(() => parseModelPriceCatalog(encoded({
      fx: { ...catalog.fx, observedAt: "2026-09-02T14:59:59.000Z" }
    })), /stale/u);
    assert.throws(() => parseModelPriceCatalog(encoded({
      validUntil: "2026-10-05T15:00:01.000Z"
    })), /31 days/u);
    assert.throws(() => parseModelPriceCatalog(encoded({
      models: {
        ...catalog.models,
        "gpt-5.6-sol": {
          ...catalog.models["gpt-5.6-sol"],
          outputUsdPerMillionTokens: 19
        }
      }
    })), /outputUsdPerMillionTokens/u);
    assert.throws(() => parseModelPriceCatalog(encoded({
      fx: { ...catalog.fx, source: "https://example.test/rates" }
    })), /source/u);
  });

  it("reserves more than valid terminal usage and applies long-context pricing", () => {
    const reserved = reserveWorstCaseMicroEur({
      catalog: loaded.catalog,
      model: "gpt-5.6-sol",
      inputTokens: 100_000,
      maxOutputTokens: 16_000
    });
    const settled = settleUsageMicroEur({
      catalog: loaded.catalog,
      model: "gpt-5.6-sol",
      usage: {
        inputTokens: 100_000,
        cachedInputTokens: 20_000,
        cacheWriteTokens: 0,
        outputTokens: 4_000,
        reasoningTokens: 1_000
      }
    });
    assert.ok(reserved >= settled);
    const long = reserveWorstCaseMicroEur({
      catalog: loaded.catalog,
      model: "gpt-5.6-sol",
      inputTokens: 272_001,
      maxOutputTokens: 16_000
    });
    const short = reserveWorstCaseMicroEur({
      catalog: loaded.catalog,
      model: "gpt-5.6-sol",
      inputTokens: 272_000,
      maxOutputTokens: 16_000
    });
    assert.ok(long > short);
  });
});
