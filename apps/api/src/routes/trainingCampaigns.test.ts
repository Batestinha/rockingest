import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  defaultAcceptanceCriteria,
  evaluateDocumentAcceptance,
  normalizeAcceptanceCriteria
} = await import("./trainingCampaigns.js");

test("normalizes campaign acceptance criteria with safe defaults", () => {
  assert.deepEqual(normalizeAcceptanceCriteria({}), defaultAcceptanceCriteria);
  assert.deepEqual(
    normalizeAcceptanceCriteria({
      requireAllPagesReviewed: "false",
      maxReviewFailures: "2",
      maxHighFindings: "1",
      maxMediumCriticalFindings: 3,
      maxDuplicateCandidateRate: "0.2",
      requireRouteCandidatesOnRouteTablePages: "0"
    }),
    {
      requireAllPagesReviewed: false,
      maxReviewFailures: 2,
      maxHighFindings: 1,
      maxMediumCriticalFindings: 3,
      maxDuplicateCandidateRate: 0.2,
      requireRouteCandidatesOnRouteTablePages: false
    }
  );
});

test("fails closed when review coverage or critical findings are present", () => {
  const result = evaluateDocumentAcceptance({
    pagesTotal: 7,
    pagesReviewed: 5,
    reviewFailures: 1,
    highFindings: 2,
    mediumCriticalFindings: 1,
    totalCandidateCount: 20,
    duplicateCandidateCount: 3,
    routeTablePagesWithoutRoutes: 1
  });

  assert.equal(result.passed, false);
  assert.deepEqual(result.blockers, [
    "2 page(s) missing LLM runtime review",
    "1 runtime review failure(s)",
    "2 high-severity finding(s)",
    "1 medium critical finding(s)",
    "duplicate candidate rate 0.150 exceeds 0.05",
    "1 route-table page(s) with no route candidates"
  ]);
});

test("passes a clean reviewed document", () => {
  const result = evaluateDocumentAcceptance({
    pagesTotal: 4,
    pagesReviewed: 4,
    reviewFailures: 0,
    highFindings: 0,
    mediumCriticalFindings: 0,
    totalCandidateCount: 40,
    duplicateCandidateCount: 1,
    routeTablePagesWithoutRoutes: 0
  });

  assert.equal(result.passed, true);
  assert.deepEqual(result.blockers, []);
  assert.equal(result.duplicateCandidateRate, 0.025);
});
