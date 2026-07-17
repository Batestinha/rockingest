import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { CandidatePayloadSchema } from "@climbing-guide/core";
import {
  CodexCandidateDecisionSchema,
  evaluateCodexCandidateDecision,
  exportCodexCandidateReviewContexts,
  type CandidateDecisionContext
} from "./codexCandidateDecisions.js";

const sourceDocumentId = "11111111-1111-1111-1111-111111111111";
const sourcePageId = "22222222-2222-2222-2222-222222222222";

function routePayload() {
  const sourceText = "1 Midnight Arete 6b+ 25m";
  return CandidatePayloadSchema.parse({
    entityType: "sport_route",
    name: {
      value: "Midnight Arete",
      citation: { sourceDocumentId, sourcePageId, pageNumber: 1, sourceText, confidence: 0.9 }
    },
    grade: {
      value: "6b+",
      citation: { sourceDocumentId, sourcePageId, pageNumber: 1, sourceText, confidence: 0.88 }
    }
  });
}

function candidate(input: Partial<CandidateDecisionContext> = {}): CandidateDecisionContext {
  return {
    id: "33333333-3333-3333-3333-333333333333",
    sourceDocumentId,
    sourcePageId,
    entityType: "sport_route",
    rawPayload: routePayload(),
    sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 1, sourceText: "1 Midnight Arete 6b+" }],
    confidence: 0.82,
    reviewState: "pending",
    pageWarnings: [],
    ...input
  };
}

describe("Codex candidate decisions", () => {
  it("exports candidate review contexts with safety policy and decision schema", async () => {
    const client = {
      async query(_statement: string, values: unknown[] = []) {
        assert.deepEqual(values, ["pending", 1]);
        return {
          rowCount: 1,
          rows: [
            {
              id: candidate().id,
              entityType: "sport_route",
              displayName: "Midnight Arete"
            }
          ]
        };
      }
    };

    const exported = await exportCodexCandidateReviewContexts(client, { limit: 1 });

    assert.equal(exported.schemaVersion, "codex-candidate-review-contexts-v1");
    assert.equal(exported.decisionSchema.schemaVersion, "codex-candidate-decisions-v1");
    assert.ok(exported.safetyPolicy.autoPromotableEntityTypes.includes("sport_route"));
    assert.ok(exported.safetyPolicy.blockedEntityTypes.includes("hazard_note"));
    assert.equal(exported.candidates.length, 1);
  });

  it("allows low-risk Codex approval when Codex verified source evidence", () => {
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId: candidate().id,
      decision: "approved",
      rationale: "The route row has a visible name and grade with page citation.",
      checkedCitations: true,
      riskClass: "low",
      confidence: 0.9
    });

    const evaluation = evaluateCodexCandidateDecision({
      candidate: candidate({ confidence: 0.01 }),
      decision,
      payload: routePayload()
    });

    assert.equal(evaluation.allowed, true);
    assert.equal(evaluation.appliedDecision, "approved");
    assert.deepEqual(evaluation.blockReasons, []);
  });

  it("downgrades safety-sensitive hazard notes to needs_more_context", () => {
    const payload = CandidatePayloadSchema.parse({
      entityType: "hazard_note",
      severity: { value: "high" },
      note: { value: "Loose rock above the second anchor." }
    });
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId: candidate().id,
      decision: "approved",
      rationale: "The hazard note is visible in the page text.",
      checkedCitations: true,
      riskClass: "low",
      confidence: 0.9
    });

    const evaluation = evaluateCodexCandidateDecision({
      candidate: candidate({ entityType: "hazard_note", rawPayload: payload }),
      decision,
      payload
    });

    assert.equal(evaluation.allowed, false);
    assert.equal(evaluation.appliedDecision, "needs_more_context");
    assert.ok(evaluation.blockReasons.some((reason) => reason.includes("Safety-sensitive")));
  });

  it("downgrades approvals when Codex did not check citations", () => {
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId: candidate().id,
      decision: "approved",
      rationale: "Looks like a valid route.",
      checkedCitations: false,
      riskClass: "low",
      confidence: 0.9
    });

    const evaluation = evaluateCodexCandidateDecision({
      candidate: candidate(),
      decision,
      payload: routePayload()
    });

    assert.equal(evaluation.allowed, false);
    assert.equal(evaluation.appliedDecision, "needs_more_context");
    assert.ok(evaluation.blockReasons.some((reason) => reason.includes("citations")));
  });

  it("allows Codex to request more context for any candidate without promotion", () => {
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId: candidate().id,
      decision: "needs_more_context",
      rationale: "The source table is too ambiguous to promote.",
      riskClass: "high",
      checkedCitations: false,
      requiresHuman: true
    });

    const evaluation = evaluateCodexCandidateDecision({
      candidate: candidate({ entityType: "hazard_note", confidence: null }),
      decision
    });

    assert.equal(evaluation.allowed, true);
    assert.equal(evaluation.appliedDecision, "needs_more_context");
    assert.deepEqual(evaluation.blockReasons, []);
  });
});
