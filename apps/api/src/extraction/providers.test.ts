import assert from "node:assert/strict";
import { describe, it } from "node:test";

process.env.DATABASE_URL ??= "postgres://climbing:climbing@localhost:5432/climbing_guide_ingest";

const { DisabledStructuredExtractor, ProviderNotConfiguredExtractor, createStructuredExtractor } = await import("./providers.js");

const request = {
  task: "extract_route_candidates",
  schemaVersion: "candidate-payload-v1",
  text: "1. Midnight Arete 6b+ 25m 10 bolts"
} as const;

describe("structured extraction providers", () => {
  it("returns a schema-valid disabled result", async () => {
    const extractor = new DisabledStructuredExtractor();
    const result = await extractor.extract(request);

    assert.equal(result.provider, "disabled");
    assert.deepEqual(result.candidates, []);
    assert.equal(result.warnings.length, 1);
  });

  it("returns a schema-valid not-configured result", async () => {
    const extractor = new ProviderNotConfiguredExtractor("openai");
    const result = await extractor.extract(request);

    assert.equal(result.provider, "openai");
    assert.deepEqual(result.candidates, []);
    assert.equal(result.warnings.length, 1);
  });

  it("creates a disabled extractor from DB-backed settings", () => {
    const extractor = createStructuredExtractor({
      provider: "disabled",
      openAiModel: "gpt-5.6"
    });

    assert.ok(extractor instanceof DisabledStructuredExtractor);
  });

  it("creates a not-configured OpenAI extractor when the DB setting has no key", () => {
    const extractor = createStructuredExtractor({
      provider: "openai",
      openAiModel: "gpt-5.6"
    });

    assert.ok(extractor instanceof ProviderNotConfiguredExtractor);
  });
});
