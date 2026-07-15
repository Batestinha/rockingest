import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  buildParserGapEvidence,
  evaluateClusterEligibility,
  jsonbParameter,
  normalizeGapText
} = await import("./parserGaps.js");

test("normalizes gap text into stable key parts", () => {
  assert.equal(normalizeGapText("  Missed Portuguese approach-line!!!  "), "missed portuguese approach line");
  assert.equal(normalizeGapText(""), "unspecified");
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
    "finding:route_parser:missing_candidate:sport_route:route table line missed"
  );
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

test("serializes JSONB parameters including scalar strings", () => {
  assert.equal(jsonbParameter(undefined), null);
  assert.equal(jsonbParameter(null), null);
  assert.equal(jsonbParameter("No status or suffix fields were recovered."), "\"No status or suffix fields were recovered.\"");
  assert.equal(jsonbParameter(["Proj.", "Cs"]), "[\"Proj.\",\"Cs\"]");
  assert.equal(jsonbParameter({ entityType: "sport_route" }), "{\"entityType\":\"sport_route\"}");
});
