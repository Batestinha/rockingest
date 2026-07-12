import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { estimateOpenAiCost, openAiUsageMetadata } from "./usage.js";

describe("OpenAI usage accounting", () => {
  it("estimates cost with separate cached input pricing", () => {
    const cost = estimateOpenAiCost(
      {
        inputTokens: 1000,
        cachedInputTokens: 250,
        outputTokens: 500
      },
      {
        currency: "usd",
        inputCostPerMillionTokens: 2,
        cachedInputCostPerMillionTokens: 0.5,
        outputCostPerMillionTokens: 8
      }
    );

    assert.ok(cost);
    assert.equal(cost.currency, "usd");
    assert.equal(cost.inputCost, 0.0015);
    assert.equal(cost.cachedInputCost, 0.000125);
    assert.equal(cost.outputCost, 0.004);
    assert.equal(cost.totalCost, 0.005625);
  });

  it("extracts response usage metadata and preserves raw usage", () => {
    const usage = openAiUsageMetadata({
      configuredModel: "gpt-test",
      pricing: {
        currency: "eur",
        inputCostPerMillionTokens: 1,
        outputCostPerMillionTokens: 4
      },
      response: {
        id: "resp_123",
        created_at: 1783833600,
        model: "gpt-test-2026-07-12",
        service_tier: "default",
        usage: {
          input_tokens: 200,
          input_tokens_details: { cached_tokens: 50 },
          output_tokens: 100,
          output_tokens_details: { reasoning_tokens: 20 },
          total_tokens: 300
        }
      }
    });

    assert.ok(usage);
    assert.equal(usage.responseId, "resp_123");
    assert.equal(usage.model, "gpt-test-2026-07-12");
    assert.equal(usage.tokens.inputTokens, 200);
    assert.equal(usage.tokens.cachedInputTokens, 50);
    assert.equal(usage.tokens.reasoningTokens, 20);
    assert.equal(usage.estimatedCost?.currency, "eur");
    assert.deepEqual(usage.tokens.rawUsage, {
      input_tokens: 200,
      input_tokens_details: { cached_tokens: 50 },
      output_tokens: 100,
      output_tokens_details: { reasoning_tokens: 20 },
      total_tokens: 300
    });
  });
});
