import assert from "node:assert/strict";
import { describe, it } from "node:test";

process.env.DATABASE_URL ??= "postgres://climbing:climbing@localhost:5432/climbing_guide_ingest";

const {
  CodexAcceptanceCriteriaProposalSchema,
  evaluateCodexAcceptanceCriteriaProposal,
  exportCodexAcceptanceCriteriaContexts
} = await import("./codexAcceptanceCriteria.js");
const { defaultAcceptanceCriteria } = await import("./routes/trainingCampaigns.js");

const campaignId = "11111111-1111-4111-8111-111111111111";

describe("Codex acceptance criteria", () => {
  it("allows low-risk proposals that tighten criteria", () => {
    const proposal = CodexAcceptanceCriteriaProposalSchema.parse({
      campaignId,
      proposedCriteria: {
        ...defaultAcceptanceCriteria,
        maxDuplicateCandidateRate: 0.02,
        maxSuspectCandidateRate: 0.05
      },
      rationale: "Recent iterations passed with lower duplicate and suspect rates.",
      riskClass: "low",
      confidence: 0.91
    });

    const evaluation = evaluateCodexAcceptanceCriteriaProposal({
      currentCriteria: defaultAcceptanceCriteria,
      proposal
    });

    assert.equal(evaluation.allowed, true);
    assert.deepEqual(evaluation.blockReasons, []);
    assert.equal(evaluation.normalizedCriteria.maxDuplicateCandidateRate, 0.02);
  });

  it("allows high-risk or human-marked proposals when they tighten criteria", () => {
    const proposal = CodexAcceptanceCriteriaProposalSchema.parse({
      campaignId,
      proposedCriteria: {
        ...defaultAcceptanceCriteria,
        maxReviewFailures: 0,
        maxDuplicateCandidateRate: 0.01
      },
      rationale: "Codex is tightening the pass gate based on observed parser issues.",
      riskClass: "high",
      requiresHuman: true,
      confidence: 0.1
    });

    const evaluation = evaluateCodexAcceptanceCriteriaProposal({
      currentCriteria: {
        ...defaultAcceptanceCriteria,
        maxReviewFailures: 1,
        maxDuplicateCandidateRate: 0.02
      },
      proposal
    });

    assert.equal(evaluation.allowed, true);
    assert.deepEqual(evaluation.blockReasons, []);
  });

  it("blocks proposals that weaken review requirements", () => {
    const proposal = CodexAcceptanceCriteriaProposalSchema.parse({
      campaignId,
      proposedCriteria: {
        ...defaultAcceptanceCriteria,
        requireAllPagesReviewed: false,
        maxHighFindings: 1,
        maxDuplicateCandidateRate: 0.2
      },
      rationale: "Relax criteria to pass sooner.",
      riskClass: "low",
      confidence: 0.95
    });

    const evaluation = evaluateCodexAcceptanceCriteriaProposal({
      currentCriteria: defaultAcceptanceCriteria,
      proposal
    });

    assert.equal(evaluation.allowed, false);
    assert.ok(evaluation.blockReasons.some((reason) => reason.includes("requireAllPagesReviewed")));
    assert.ok(evaluation.blockReasons.some((reason) => reason.includes("maxHighFindings")));
    assert.ok(evaluation.blockReasons.some((reason) => reason.includes("maxDuplicateCandidateRate")));
  });

  it("exports campaign contexts with proposal schema and safety policy", async () => {
    const client = {
      async query(_statement: string, values: unknown[] = []) {
        assert.deepEqual(values, [campaignId, 1]);
        return {
          rowCount: 1,
          rows: [
            {
              id: campaignId,
              name: "Route table convergence",
              acceptanceCriteria: {},
              metrics: []
            }
          ]
        };
      }
    };

    const exported = await exportCodexAcceptanceCriteriaContexts(client, { campaignId, limit: 1 });

    assert.equal(exported.schemaVersion, "codex-acceptance-criteria-contexts-v1");
    assert.equal((exported.proposalSchema as { schemaVersion: string }).schemaVersion, "codex-acceptance-criteria-proposals-v1");
    assert.ok(Array.isArray((exported as { campaigns: unknown[] }).campaigns));
    assert.ok((exported.safetyPolicy as { blockedChanges: string[] }).blockedChanges.length > 0);
  });
});
