import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { CandidatePayloadSchema } from "@topomare/rockingest-core";
import {
  applyCodexCandidateDecisionInTransaction,
  CodexCandidateDecisionSchema,
  evaluateCodexCandidateDecision,
  exportCodexCandidateReviewContexts,
  type CandidateDecisionContext
} from "./codexCandidateDecisions.js";

const sourceDocumentId = "11111111-1111-1111-1111-111111111111";
const sourcePageId = "22222222-2222-2222-2222-222222222222";
const ingestionRunId = "44444444-4444-4444-4444-444444444444";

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
    normalizedPayload: {},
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
        assert.deepEqual(values, ["pending", sourceDocumentId, ingestionRunId, 1]);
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

    const exported = await exportCodexCandidateReviewContexts(client, { documentId: sourceDocumentId, ingestionRunId, limit: 1 });

    assert.equal(exported.schemaVersion, "codex-candidate-review-contexts-v1");
    assert.equal(exported.decisionSchema.schemaVersion, "codex-candidate-decisions-v1");
    assert.ok(exported.safetyPolicy.autoPromotableEntityTypes.includes("sport_route"));
    assert.ok(exported.safetyPolicy.autoPromotableEntityTypes.includes("access_note"));
    assert.ok(exported.safetyPolicy.blockedEntityTypes.includes("hazard_note"));
    assert.equal(exported.safetyPolicy.blockedEntityTypes.includes("access_note"), false);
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

  it("allows source-checked high-risk Codex approvals for promotable entity types", () => {
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId: candidate().id,
      decision: "approved",
      rationale: "Codex verified the route row and citations directly.",
      checkedCitations: true,
      riskClass: "high",
      requiresHuman: true,
      confidence: 0.1
    });

    const evaluation = evaluateCodexCandidateDecision({
      candidate: candidate({ pageWarnings: ["OCR warning"] }),
      decision,
      payload: routePayload()
    });

    assert.equal(evaluation.allowed, true);
    assert.equal(evaluation.appliedDecision, "approved");
    assert.deepEqual(evaluation.blockReasons, []);
  });

  it("allows source-checked access note approvals", () => {
    const sourceText = "No Sector D, o acesso pode ser feito pela base ou pelo topo.";
    const payload = CandidatePayloadSchema.parse({
      entityType: "access_note",
      status: {
        value: "unknown",
        citation: { sourceDocumentId, sourcePageId, pageNumber: 3, sourceText, confidence: 0.94 }
      },
      note: {
        value: sourceText,
        citation: { sourceDocumentId, sourcePageId, pageNumber: 3, sourceText, confidence: 0.94 }
      }
    });
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId: candidate().id,
      decision: "approved",
      rationale: "The access note exactly matches the cited source text.",
      checkedCitations: true,
      riskClass: "medium",
      confidence: 0.94
    });

    const evaluation = evaluateCodexCandidateDecision({
      candidate: candidate({
        entityType: "access_note",
        rawPayload: payload,
        sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 3, sourceText }]
      }),
      decision,
      payload
    });

    assert.equal(evaluation.allowed, true);
    assert.equal(evaluation.appliedDecision, "approved");
    assert.deepEqual(evaluation.blockReasons, []);
  });

  it("downgrades hazard notes to needs_more_context", () => {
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
    assert.ok(evaluation.blockReasons.some((reason) => reason.includes("Hazard notes")));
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

  it("records an approved review without writing any local canonical table", async () => {
    const calls: Array<{ statement: string; values: unknown[] }> = [];
    const reviewerId = "55555555-5555-5555-5555-555555555555";
    const decisionId = "66666666-6666-6666-6666-666666666666";
    const client = {
      async query(statement: string, values: unknown[] = []) {
        calls.push({ statement, values });
        if (statement.includes("FROM candidate_entities c") && statement.includes("FOR UPDATE OF c")) {
          return { rowCount: 1, rows: [{ ...candidate() }] };
        }
        if (statement.includes("FROM reviewers")) {
          return { rowCount: 1, rows: [{ id: reviewerId, displayName: "Human reviewer", email: null }] };
        }
        if (statement.includes("INSERT INTO review_decisions")) {
          assert.equal(values[2], "approved");
          assert.equal(values[4], null);
          assert.equal(values[5], null);
          return { rowCount: 1, rows: [{ id: decisionId }] };
        }
        if (statement.includes("UPDATE candidate_entities")) {
          return { rowCount: 1, rows: [] };
        }
        throw new Error(`Unexpected query: ${statement}`);
      }
    };
    const result = await applyCodexCandidateDecisionInTransaction({
      client,
      decision: CodexCandidateDecisionSchema.parse({
        candidateId: candidate().id,
        decision: "approved",
        rationale: "The route name and grade match the cited source row.",
        checkedCitations: true,
        riskClass: "low"
      }),
      reviewerName: "Human reviewer"
    });

    assert.equal(result.status, "applied");
    assert.equal(result.appliedDecision, "approved");
    assert.equal("promotion" in result, false);
    assert.equal(calls.some((call) => /INSERT INTO (areas|crags|sectors|walls|routes|pitches)/u.test(call.statement)), false);
  });

  it("fails closed when the apply path sees a schema-invalid approved payload", async () => {
    const calls: Array<{ statement: string; values: unknown[] }> = [];
    const candidateId = candidate().id;
    const reviewerId = "55555555-5555-5555-5555-555555555555";
    const decisionId = "66666666-6666-6666-6666-666666666666";
    const proposalId = "77777777-7777-7777-7777-777777777777";
    const client = {
      async query(statement: string, values: unknown[] = []) {
        calls.push({ statement, values });
        if (statement.includes("FROM candidate_entities c") && statement.includes("FOR UPDATE OF c")) {
          return {
            rowCount: 1,
            rows: [
              {
                id: candidateId,
                sourceDocumentId,
                sourcePageId,
                entityType: "boulder_problem",
                rawPayload: {
                  entityType: "not_a_candidate_type",
                  name: { value: "Proj" }
                },
                normalizedPayload: {},
                sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 3, sourceText: "8 Proj. EXPO!" }],
                confidence: 0.76,
                reviewState: "pending",
                pageWarnings: []
              }
            ]
          };
        }
        if (statement.includes("FROM reviewers")) {
          return { rowCount: 1, rows: [{ id: reviewerId, displayName: "Codex autonomous reviewer", email: null }] };
        }
        if (statement.includes("INSERT INTO review_decisions")) {
          assert.equal(values[2], "needs_more_context");
          assert.equal(values[3], null);
          assert.equal(values[4], null);
          assert.equal(values[5], null);
          assert.match(String(values[6]), /schema validation/);
          return { rowCount: 1, rows: [{ id: decisionId }] };
        }
        if (statement.includes("UPDATE candidate_entities")) {
          assert.deepEqual(values, [candidateId, "needs_more_context"]);
          return { rowCount: 1, rows: [] };
        }
        if (statement.includes("INSERT INTO codex_candidate_decision_proposals")) {
          assert.equal(values[1], "blocked");
          assert.equal(values[2], "approved");
          assert.equal(values[3], "needs_more_context");
          assert.equal(values[5], null);
          assert.match(String(values[11]), /schema validation/);
          return { rowCount: 1, rows: [{ id: proposalId }] };
        }
        throw new Error(`Unexpected query: ${statement}`);
      }
    };
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId,
      decision: "approved",
      rationale: "Codex attempted to approve a malformed parser payload.",
      checkedCitations: true,
      riskClass: "low",
      confidence: 0.9
    });

    const result = await applyCodexCandidateDecisionInTransaction({
      client,
      decision,
      reviewerName: "Codex autonomous reviewer",
      recordProposal: true
    });

    assert.equal(result.status, "blocked");
    assert.equal(result.appliedDecision, "needs_more_context");
    assert.equal(result.decisionId, decisionId);
    assert.equal(result.proposalId, proposalId);
    assert.equal("promotion" in result, false);
    assert.ok(result.blockReasons.some((reason) => reason.includes("schema validation")));
    assert.equal(calls.some((call) => call.statement.includes("SAVEPOINT codex_candidate_promotion")), false);
  });

  it("downgrades source placeholder approvals before schema validation and promotion", async () => {
    const candidateId = candidate().id;
    const reviewerId = "55555555-5555-5555-5555-555555555555";
    const decisionId = "66666666-6666-6666-6666-666666666666";
    const proposalId = "77777777-7777-7777-7777-777777777777";
    const calls: Array<{ statement: string; values: unknown[] }> = [];
    const client = {
      async query(statement: string, values: unknown[] = []) {
        calls.push({ statement, values });
        if (statement.includes("FROM candidate_entities c") && statement.includes("FOR UPDATE OF c")) {
          return {
            rowCount: 1,
            rows: [
              {
                id: candidateId,
                sourceDocumentId,
                sourcePageId,
                entityType: "sport_route",
                rawPayload: {
                  entityType: "sport_route",
                  name: { raw: "?", value: null, citation: { sourceDocumentId, sourcePageId, pageNumber: 4, sourceText: "2 ? 5º 3" } }
                },
                normalizedPayload: {
                  sourceNameState: "source_placeholder",
                  displayNameGeneratedFromSourceLabel: true
                },
                sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 4, sourceText: "2 ? 5º 3" }],
                confidence: 0.66,
                reviewState: "pending",
                pageWarnings: []
              }
            ]
          };
        }
        if (statement.includes("FROM reviewers")) {
          return { rowCount: 1, rows: [{ id: reviewerId, displayName: "Codex autonomous reviewer", email: null }] };
        }
        if (statement.includes("INSERT INTO review_decisions")) {
          assert.equal(values[2], "needs_more_context");
          assert.equal(values[3], null);
          assert.equal(values[4], null);
          assert.equal(values[5], null);
          assert.doesNotMatch(String(values[6]), /schema validation/);
          return { rowCount: 1, rows: [{ id: decisionId }] };
        }
        if (statement.includes("UPDATE candidate_entities")) {
          assert.deepEqual(values, [candidateId, "needs_more_context"]);
          return { rowCount: 1, rows: [] };
        }
        if (statement.includes("INSERT INTO codex_candidate_decision_proposals")) {
          assert.equal(values[1], "applied");
          assert.equal(values[2], "approved");
          assert.equal(values[3], "needs_more_context");
          assert.equal(values[5], null);
          assert.equal(String(values[11]), "{\"blockReasons\":[]}");
          return { rowCount: 1, rows: [{ id: proposalId }] };
        }
        throw new Error(`Unexpected query: ${statement}`);
      }
    };
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId,
      decision: "approved",
      rationale: "The source row uses a placeholder name.",
      checkedCitations: true,
      riskClass: "low",
      confidence: 0.9
    });

    const result = await applyCodexCandidateDecisionInTransaction({
      client,
      decision,
      reviewerName: "Codex autonomous reviewer",
      recordProposal: true
    });

    assert.equal(result.status, "applied");
    assert.equal(result.requestedDecision, "approved");
    assert.equal(result.appliedDecision, "needs_more_context");
    assert.deepEqual(result.blockReasons, []);
    assert.equal(calls.some((call) => call.statement.includes("SAVEPOINT codex_candidate_promotion")), false);
  });

  it("downgrades sector approvals missing hierarchy context before promotion", async () => {
    const candidateId = candidate().id;
    const reviewerId = "55555555-5555-5555-5555-555555555555";
    const decisionId = "66666666-6666-6666-6666-666666666666";
    const proposalId = "77777777-7777-7777-7777-777777777777";
    const calls: Array<{ statement: string; values: unknown[] }> = [];
    const sourceText = "Sector Antigo";
    const client = {
      async query(statement: string, values: unknown[] = []) {
        calls.push({ statement, values });
        if (statement.includes("FROM candidate_entities c") && statement.includes("FOR UPDATE OF c")) {
          return {
            rowCount: 1,
            rows: [
              {
                id: candidateId,
                sourceDocumentId,
                sourcePageId,
                entityType: "sector",
                rawPayload: {
                  entityType: "sector",
                  name: { value: "Antigo", citation: { sourceDocumentId, sourcePageId, pageNumber: 8, sourceText } }
                },
                normalizedPayload: {},
                sourceCitations: [{ sourceDocumentId, sourcePageId, pageNumber: 8, sourceText }],
                confidence: 0.75,
                reviewState: "pending",
                pageWarnings: []
              }
            ]
          };
        }
        if (statement.includes("FROM reviewers")) {
          return { rowCount: 1, rows: [{ id: reviewerId, displayName: "Codex autonomous reviewer", email: null }] };
        }
        if (statement.includes("INSERT INTO review_decisions")) {
          assert.equal(values[2], "needs_more_context");
          assert.equal(values[3], null);
          assert.equal(values[4], null);
          assert.equal(values[5], null);
          return { rowCount: 1, rows: [{ id: decisionId }] };
        }
        if (statement.includes("UPDATE candidate_entities")) {
          assert.deepEqual(values, [candidateId, "needs_more_context"]);
          return { rowCount: 1, rows: [] };
        }
        if (statement.includes("INSERT INTO codex_candidate_decision_proposals")) {
          assert.equal(values[1], "applied");
          assert.equal(values[2], "approved");
          assert.equal(values[3], "needs_more_context");
          assert.equal(String(values[11]), "{\"blockReasons\":[]}");
          return { rowCount: 1, rows: [{ id: proposalId }] };
        }
        throw new Error(`Unexpected query: ${statement}`);
      }
    };
    const decision = CodexCandidateDecisionSchema.parse({
      candidateId,
      decision: "approved",
      rationale: "The page citation shows the sector name, but parent hierarchy is not visible.",
      checkedCitations: true,
      riskClass: "low",
      confidence: 0.9
    });

    const result = await applyCodexCandidateDecisionInTransaction({
      client,
      decision,
      reviewerName: "Codex autonomous reviewer",
      recordProposal: true
    });

    assert.equal(result.status, "applied");
    assert.equal(result.requestedDecision, "approved");
    assert.equal(result.appliedDecision, "needs_more_context");
    assert.deepEqual(result.blockReasons, []);
    assert.equal(calls.some((call) => call.statement.includes("SAVEPOINT codex_candidate_promotion")), false);
  });
});
