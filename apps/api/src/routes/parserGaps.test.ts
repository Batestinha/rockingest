import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  buildParserGapEvidence,
  canManuallySetParserGapStatus,
  evaluateClusterEligibility,
  jsonbParameter,
  normalizeGapText
} = await import("./parserGaps.js");

test("normalizes gap text into stable key parts", () => {
  assert.equal(normalizeGapText("  Missed Portuguese approach-line!!!  "), "missed portuguese approach line");
  assert.equal(normalizeGapText(""), "unspecified");
});

test("OCR feedback retains immutable component fixture targets after human triage", () => {
  const componentFixture = { schemaVersion: "extraction-component-fixture.v1", component: "ocr_region_classification",
    polarity: "negative", sourceCrop: { sha256: "a".repeat(64) }, expected: { ordinaryProse: false, admittedText: "" } };
  const now = new Date("2026-09-15T00:36:24Z");
  const base = { sourceKind: "deterministic_feedback", sourceId: "11111111-1111-4111-8111-111111111111",
    reviewId: "22222222-2222-4222-8222-222222222222", sourceDocumentId: "33333333-3333-4333-8333-333333333333", sourcePageId: null,
    parserVersion: "worker-heuristic-v13", humanStatus: "useful", severity: "high", component: "ocr_region_classification",
    problem: "Non-text image evidence produced dirty OCR", suggestedRule: "Reject recorded image gibberish", evidenceText: "Noise 6a",
    componentFixture, findingType: "ocr_image_gibberish", createdAt: now, updatedAt: now } as const;
  const kept = buildParserGapEvidence(base as Parameters<typeof buildParserGapEvidence>[0]);
  assert.deepEqual(kept.suggestedValue, { componentFixture });
  assert.equal(kept.findingType, "ocr_image_gibberish");
  assert.equal(kept.entityType, null);
  const untyped = buildParserGapEvidence({ ...base, componentFixture: null, findingType: null } as Parameters<typeof buildParserGapEvidence>[0]);
  assert.equal(untyped.suggestedValue, undefined);
});

test("builds route parser gap evidence from accepted findings", () => {
  const now = new Date("2026-07-12T10:00:00Z");
  const evidence = buildParserGapEvidence({
    sourceKind: "runtime_review_finding",
    sourceId: "11111111-1111-1111-1111-111111111111",
    reviewId: "22222222-2222-2222-2222-222222222222",
    sourceDocumentId: "33333333-3333-3333-3333-333333333333",
    sourcePageId: "44444444-4444-4444-4444-444444444444",
    parserVersion: "worker-heuristic-v1",
    humanStatus: "accepted",
    severity: "high",
    findingType: "missing_candidate",
    entityType: "sport_route",
    evidenceText: "1 Aresta do Sol 6b",
    reason: "route table line missed",
    currentValue: null,
    suggestedValue: { entityType: "sport_route" },
    createdAt: now,
    updatedAt: now
  } as Parameters<typeof buildParserGapEvidence>[0]);

  assert.equal(evidence.component, "route_parser");
  assert.equal(
    evidence.gapKey,
    "finding:route_parser:route_table_candidate_detection"
  );
});

test("buckets repeated route-table misses across route entity types", () => {
  const now = new Date("2026-07-12T10:00:00Z");
  const base = {
    sourceKind: "runtime_review_finding",
    sourceId: "11111111-1111-1111-1111-111111111111",
    reviewId: "22222222-2222-2222-2222-222222222222",
    sourceDocumentId: "33333333-3333-3333-3333-333333333333",
    sourcePageId: "44444444-4444-4444-4444-444444444444",
    parserVersion: "worker-heuristic-v1",
    humanStatus: "accepted",
    severity: "high",
    findingType: "missing_candidate",
    currentValue: null,
    suggestedValue: null,
    createdAt: now,
    updatedAt: now
  } as const;

  const sportRoute = buildParserGapEvidence({
    ...base,
    entityType: "sport_route",
    evidenceText: "The rendered table contains clear name/grade pairs.",
    reason: "Zero candidates is incompatible with the numerous legible named and graded rows in the rendered image."
  } as Parameters<typeof buildParserGapEvidence>[0]);
  const boulderProblem = buildParserGapEvidence({
    ...base,
    sourceId: "55555555-5555-5555-5555-555555555555",
    entityType: "boulder_problem",
    evidenceText: "The visible table contains numbered, named climbing entries with grades.",
    reason: "The rendered table supplies number, name, and grade structure for many entries, but the deterministic output is empty."
  } as Parameters<typeof buildParserGapEvidence>[0]);

  assert.equal(sportRoute.gapKey, "finding:route_parser:route_table_candidate_detection");
  assert.equal(boulderProblem.gapKey, sportRoute.gapKey);
});

test("clusters cited missing routes even when the reviewer used a generic route label", () => {
  const sourcePageId = "44444444-4444-4444-4444-444444444444";
  const parserVersion = "worker-heuristic-v27";
  const evidence = buildParserGapEvidence({
    sourceKind: "runtime_review_finding", sourceId: "11111111-1111-1111-1111-111111111111",
    reviewId: "22222222-2222-2222-2222-222222222222",
    sourceDocumentId: "33333333-3333-3333-3333-333333333333", sourcePageId,
    parserVersion, humanStatus: "accepted", severity: "high", findingType: "missing_candidate",
    entityType: null, evidenceText: "2 Tintin CS 6c+ EXPO!", reason: null, currentValue: null,
    suggestedValue: { expectedFact: { entityType: "route", displayName: "Tintin",
      sourceText: "2 Tintin CS 6c+ EXPO!", sourcePageId, extractionVersion: parserVersion } },
    createdAt: new Date("2026-09-26T00:00:00Z"), updatedAt: new Date("2026-09-26T00:00:00Z")
  } as Parameters<typeof buildParserGapEvidence>[0]);
  assert.equal(evidence.component, "route_parser");
  assert.equal(evidence.gapKey, "finding:route_parser:route_table_candidate_detection");
});

test("clusters cited route field omissions for parser repair", () => {
  const sourcePageId = "44444444-4444-4444-4444-444444444444";
  const parserVersion = "worker-heuristic-v27";
  const evidence = buildParserGapEvidence({
    sourceKind: "runtime_review_finding", sourceId: "11111111-1111-1111-1111-111111111111",
    reviewId: "22222222-2222-2222-2222-222222222222",
    sourceDocumentId: "33333333-3333-3333-3333-333333333333", sourcePageId,
    parserVersion, humanStatus: "accepted", severity: "high", findingType: "normalization_error",
    entityType: "boulder_problem", evidenceText: "3 Trikini 6c+ Sair pela direita.", reason: null,
    currentValue: null, suggestedValue: { expectedFact: { entityType: "boulder_problem",
      displayName: "Trikini", description: "Sair pela direita.", sourcePageId,
      sourceText: "3 Trikini 6c+ Sair pela direita.", extractionVersion: parserVersion } },
    createdAt: new Date("2026-09-26T00:00:00Z"), updatedAt: new Date("2026-09-26T00:00:00Z")
  } as Parameters<typeof buildParserGapEvidence>[0]);
  assert.equal(evidence.component, "route_parser");
  assert.equal(evidence.gapKey, "finding:route_parser:route_field_integrity");
  const invented = buildParserGapEvidence({ ...evidence,
    sourceKind: "runtime_review_finding", findingType: "normalization_error", entityType: null,
    reason: null,
    suggestedValue: { expectedFact: { entityType: "boulder_problem", displayName: "Trikini",
      description: "Invented beta", sourcePageId, sourceText: "3 Trikini 6c+ Sair pela direita.",
      extractionVersion: parserVersion } }
  } as Parameters<typeof buildParserGapEvidence>[0]);
  assert.notEqual(invented.gapKey, "finding:route_parser:route_field_integrity");
});

test("clusters source-bound false route claims for negative fixtures", () => {
  const sourcePageId = "44444444-4444-4444-4444-444444444444";
  const parserVersion = "worker-heuristic-v27";
  const evidence = buildParserGapEvidence({
    sourceKind: "runtime_review_finding", sourceId: "11111111-1111-1111-1111-111111111111",
    reviewId: "22222222-2222-2222-2222-222222222222",
    sourceDocumentId: "33333333-3333-3333-3333-333333333333", sourcePageId,
    parserVersion, humanStatus: "accepted", severity: "high", findingType: "wrong_candidate",
    entityType: "sport_route", evidenceText: "Restrições de escalada", reason: null,
    currentValue: { expectedFact: { entityType: "sport_route", displayName: "Restrições",
      sourcePageId, sourceText: "Restrições de escalada", extractionVersion: parserVersion } },
    suggestedValue: null, createdAt: new Date("2026-09-26T00:00:00Z"),
    updatedAt: new Date("2026-09-26T00:00:00Z")
  } as Parameters<typeof buildParserGapEvidence>[0]);
  assert.equal(evidence.component, "route_parser");
  assert.equal(evidence.gapKey, "finding:route_parser:route_prose_false_positives");
});

test("clusters cited HTML table columns for parser repair", () => {
  const sourcePageId = "44444444-4444-4444-4444-444444444444";
  const parserVersion = "worker-heuristic-v27";
  const evidence = buildParserGapEvidence({
    sourceKind: "runtime_review_finding", sourceId: "11111111-1111-1111-1111-111111111111",
    reviewId: "22222222-2222-2222-2222-222222222222",
    sourceDocumentId: "33333333-3333-3333-3333-333333333333", sourcePageId,
    parserVersion, humanStatus: "accepted", severity: "high", findingType: "normalization_error",
    entityType: "sport_route", evidenceText: "3 | Cova da Estreia | ?", reason: null,
    currentValue: null, suggestedValue: { expectedFact: { entityType: "sport_route",
      displayName: "Cova da Estreia", sourcePageId, sourceText: "3 | Cova da Estreia | ?",
      extractionVersion: parserVersion, sourceColumns: [
        { columnIndex: 0, header: "#", rawValue: "3" },
        { columnIndex: 1, header: "Route Name", rawValue: "Cova da Estreia" },
        { columnIndex: 2, header: "Grade", rawValue: "?" }
      ] } },
    createdAt: new Date("2026-09-26T00:00:00Z"), updatedAt: new Date("2026-09-26T00:00:00Z")
  } as Parameters<typeof buildParserGapEvidence>[0]);
  assert.equal(evidence.gapKey, "finding:route_parser:route_field_integrity");
});

test("uses stricter eligibility threshold for route parser clusters", () => {
  assert.deepEqual(
    evaluateClusterEligibility({
      component: "route_parser",
      acceptedCount: 11,
      rejectedCount: 0,
      sourceDocumentCount: 3
    }),
    {
      eligible: false,
      acceptedThreshold: 12,
      sourceDocumentThreshold: 3,
      maxRejected: 1,
      reasons: ["1 more accepted examples required"]
    }
  );

  assert.equal(
    evaluateClusterEligibility({
      component: "note_parser",
      acceptedCount: 8,
      rejectedCount: 1,
      sourceDocumentCount: 3
    }).eligible,
    true
  );
});

test("allows route table candidate detection after six accepted source rows", () => {
  assert.deepEqual(
    evaluateClusterEligibility({
      component: "route_parser",
      gapKey: "finding:route_parser:route_table_candidate_detection",
      acceptedCount: 6,
      rejectedCount: 0,
      sourceDocumentCount: 1
    }),
    {
      eligible: true,
      acceptedThreshold: 6,
      sourceDocumentThreshold: 1,
      maxRejected: 1,
      reasons: []
    }
  );
});

test("allows Codex candidate feedback to become patch-eligible immediately", () => {
  assert.deepEqual(
    evaluateClusterEligibility({
      component: "route_parser",
      gapKey: "feedback:route_parser:codex corrected parser output:adjust deterministic extraction",
      acceptedCount: 1,
      rejectedCount: 0,
      sourceDocumentCount: 1
    }),
    {
      eligible: true,
      acceptedThreshold: 1,
      sourceDocumentThreshold: 1,
      maxRejected: 1,
      reasons: []
    }
  );
});

test("infers route entity type for route-parser deterministic feedback", () => {
  const now = new Date("2026-07-12T10:00:00Z");
  const evidence = buildParserGapEvidence({
    sourceKind: "deterministic_feedback",
    sourceId: "11111111-1111-4111-8111-111111111111",
    reviewId: "22222222-2222-4222-8222-222222222222",
    sourceDocumentId: "33333333-3333-4333-8333-333333333333",
    sourcePageId: "44444444-4444-4444-8444-444444444444",
    parserVersion: "worker-heuristic-v1",
    humanStatus: "useful",
    severity: "high",
    component: "route_parser",
    problem: "Codex runtime review found source-visible route-table evidence that deterministic extraction did not emit as parser candidates.",
    suggestedRule: "Emit source-grounded route candidates for route-table rows.",
    evidenceText: "Runtime review finding 77777777-7777-4777-8777-777777777777 (context_gap): Rendered table row 1: \"11 Solteira na Gruta 6a 7\".",
    createdAt: now,
    updatedAt: now
  } as Parameters<typeof buildParserGapEvidence>[0]);

  assert.equal(evidence.component, "route_parser");
  assert.equal(evidence.entityType, "sport_route");
});

test("serializes JSONB parameters including scalar strings", () => {
  assert.equal(jsonbParameter(undefined), null);
  assert.equal(jsonbParameter(null), null);
  assert.equal(jsonbParameter("No status or suffix fields were recovered."), "\"No status or suffix fields were recovered.\"");
  assert.equal(jsonbParameter(["Proj.", "Cs"]), "[\"Proj.\",\"Cs\"]");
  assert.equal(jsonbParameter({ entityType: "sport_route" }), "{\"entityType\":\"sport_route\"}");
});

test("allows manual terminal status updates for stale parser gaps", () => {
  assert.deepEqual(
    canManuallySetParserGapStatus({ currentStatus: "eligible", nextStatus: "superseded" }),
    { allowed: true }
  );
  assert.deepEqual(
    canManuallySetParserGapStatus({ currentStatus: "collecting", nextStatus: "rejected" }),
    { allowed: true }
  );
});

test("blocks manual parser gap transitions during active patch work", () => {
  assert.deepEqual(
    canManuallySetParserGapStatus({ currentStatus: "patching", nextStatus: "superseded" }),
    {
      allowed: false,
      reason: "Parser gap is patching; finish or cancel its patch run before changing status."
    }
  );
  assert.equal(
    canManuallySetParserGapStatus({ currentStatus: "eligible", nextStatus: "patching" }).allowed,
    false
  );
});
