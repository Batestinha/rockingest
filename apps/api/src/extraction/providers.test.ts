import assert from "node:assert/strict";
import { describe, it } from "node:test";

process.env.DATABASE_URL ??= "postgres://climbing:climbing@localhost:5432/climbing_guide_ingest";

const {
  DisabledStructuredExtractor,
  ProviderNotConfiguredExtractor,
  createStructuredExtractor,
  salvageStructuredExtractionResult
} = await import("./providers.js");
const {
  DisabledRuntimeReviewer,
  ProviderNotConfiguredRuntimeReviewer,
  createRuntimeReviewer
} = await import("./runtimeReview.js");

const request = {
  task: "extract_route_candidates",
  schemaVersion: "candidate-payload-v1",
  text: "1. Midnight Arete 6b+ 25m 10 bolts"
} as const;

const reviewRequest = {
  sourceDocumentId: "11111111-1111-4111-8111-111111111111",
  sourcePageId: "22222222-2222-4222-8222-222222222222",
  pageNumber: 1,
  schemaVersion: "runtime-review-v1",
  deterministicParserVersion: "worker-heuristic-v1",
  text: "1. Midnight Arete 6b+ 25m 10 bolts",
  deterministicCandidates: [],
  reviewReasons: ["grade-like tokens produced no deterministic route candidates"]
};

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
      openAiModel: "gpt-5.6",
      openAiPricing: { currency: "usd" },
      monthlyBudgetEur: 25,
      dailyBudgetEur: 5
    });

    assert.ok(extractor instanceof DisabledStructuredExtractor);
  });

  it("creates a not-configured OpenAI extractor when the DB setting has no key", () => {
    const extractor = createStructuredExtractor({
      provider: "openai",
      openAiModel: "gpt-5.6",
      openAiPricing: { currency: "usd" },
      monthlyBudgetEur: 25,
      dailyBudgetEur: 5
    });

    assert.ok(extractor instanceof ProviderNotConfiguredExtractor);
  });

  it("salvages valid candidates when one LLM candidate is schema-invalid", () => {
    const result = salvageStructuredExtractionResult({
      provider: "openai",
      model: "gpt-test",
      promptVersion: "test-v1",
      parsed: {
        confidence: 0.88,
        warnings: ["OCR is noisy"],
        candidates: [
          {
            entityType: "sport_route",
            grade: { value: "6b+" }
          },
          {
            entityType: "access_note",
            status: { value: "restricted" },
            note: { value: "Access is restricted during nesting season." }
          }
        ]
      }
    });

    assert.equal(result.candidates.length, 1);
    const candidate = result.candidates[0];
    assert.ok(candidate);
    assert.equal(candidate.entityType, "access_note");
    assert.equal(result.skippedCandidates.length, 1);
    const skippedCandidate = result.skippedCandidates[0];
    assert.ok(skippedCandidate);
    assert.equal(skippedCandidate.index, 0);
    assert.equal(skippedCandidate.entityType, "sport_route");
    assert.match(skippedCandidate.reason, /name/);
    assert.match(result.warnings.join("\n"), /Skipped 1 invalid LLM candidate/);
  });
});

describe("runtime review providers", () => {
  it("returns a schema-valid disabled review", async () => {
    const reviewer = new DisabledRuntimeReviewer();
    const result = await reviewer.review(reviewRequest);

    assert.equal(result.provider, "disabled");
    assert.deepEqual(result.findings, []);
    assert.equal(result.warnings.length, 1);
  });

  it("returns a schema-valid not-configured review", async () => {
    const reviewer = new ProviderNotConfiguredRuntimeReviewer("openai");
    const result = await reviewer.review(reviewRequest);

    assert.equal(result.provider, "openai");
    assert.deepEqual(result.deterministicFeedback, []);
    assert.equal(result.warnings.length, 1);
  });

  it("creates a disabled runtime reviewer from DB-backed settings", () => {
    const reviewer = createRuntimeReviewer({
      provider: "disabled",
      openAiModel: "gpt-5.6",
      openAiPricing: { currency: "usd" },
      monthlyBudgetEur: 25,
      dailyBudgetEur: 5
    });

    assert.ok(reviewer instanceof DisabledRuntimeReviewer);
  });
});
