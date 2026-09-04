import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  modelProxyInternals,
  parseTerminalUsage,
  unsupportedExternalModelContextPath
} from "./modelProxyServer.js";

describe("model proxy metering boundary", () => {
  it("extracts terminal JSON and streaming token classes", () => {
    const usage = {
      input_tokens: 100,
      input_tokens_details: { cached_tokens: 20, cache_write_tokens: 10 },
      output_tokens: 30,
      output_tokens_details: { reasoning_tokens: 12 }
    };
    const json = parseTerminalUsage(Buffer.from(JSON.stringify({ id: "resp_1", usage })), "application/json");
    assert.deepEqual(json.usage, {
      inputTokens: 100,
      cachedInputTokens: 20,
      cacheWriteTokens: 10,
      outputTokens: 30,
      reasoningTokens: 12
    });
    const event = Buffer.from(`event: response.completed\ndata: ${JSON.stringify({
      type: "response.completed",
      response: { id: "resp_2", usage }
    })}\n\n`);
    assert.equal(parseTerminalUsage(event, "text/event-stream").responseId, "resp_2");
    assert.equal(parseTerminalUsage(Buffer.from("data: [DONE]\n"), "text/event-stream").usage, null);
  });

  it("uses constant-length internal bearer comparisons", () => {
    assert.equal(modelProxyInternals.sameToken("Bearer abcdef", "abcdef"), true);
    assert.equal(modelProxyInternals.sameToken("Bearer abcdeg", "abcdef"), false);
    assert.equal(modelProxyInternals.sameToken("Bearer short", "much-longer"), false);
    assert.equal(modelProxyInternals.sameToken(undefined, "abcdef"), false);
  });

  it("rejects hidden server-side context while allowing fully serialized data", () => {
    assert.deepEqual(unsupportedExternalModelContextPath({
      tools: [{ type: "file_search", vector_store_ids: ["vs_hidden"] }]
    }), ["tools", 0, "type"]);
    assert.deepEqual(unsupportedExternalModelContextPath({
      input: [{ type: "input_image", image_url: "https://example.test/large.png" }]
    }), ["input", 0, "image_url"]);
    assert.deepEqual(unsupportedExternalModelContextPath({
      input: [{ type: "input_file", file_id: "file_hidden" }]
    }), ["input", 0, "file_id"]);
    assert.equal(unsupportedExternalModelContextPath({
      tools: [{ type: "function", name: "local_tool", parameters: { type: "object" } }],
      input: [{ type: "input_image", image_url: "data:image/png;base64,aGVsbG8=" }]
    }), null);
  });

  it("accepts only the standard service tier priced by the release catalog", () => {
    assert.equal(modelProxyInternals.parseResponsesBody({
      model: "gpt-5.6-luna",
      service_tier: "default"
    }).service_tier, "default");
    assert.throws(() => modelProxyInternals.parseResponsesBody({
      model: "gpt-5.6-luna",
      service_tier: "priority"
    }), /service_tier/u);
    assert.throws(() => modelProxyInternals.parseResponsesBody({
      model: "gpt-5.6-sol",
      service_tier: "auto"
    }), /service_tier/u);
  });

  it("bounds model-discovery responses used to validate credentials", async () => {
    const result = await modelProxyInternals.validateOpenAiCredential({
      secret: Buffer.from("test-secret", "utf8"),
      openAiOrigin: "https://api.openai.test",
      timeoutMs: 1_000,
      fetcher: async () => new Response(Buffer.alloc(16 * 1024 * 1024 + 1, 0x20), {
        status: 200,
        headers: { "content-type": "application/json" }
      })
    });

    assert.deepEqual(result, { valid: false, code: "upstream_unavailable" });
  });
});
