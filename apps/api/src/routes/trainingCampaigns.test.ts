import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const {
  assessCandidateQuality,
  automationPauseAdvanceResult,
  codexParserFeedbackForDecision,
  defaultAcceptanceCriteria,
  evaluateDocumentAcceptance,
  isAutonomousFeedbackEligible,
  isAutonomousFindingEligible,
  loadParserPatchRetryDocumentId,
  normalizeAcceptanceCriteria,
  parserPatchRunEffectiveAtExpression,
  parserPatchRunActiveStatuses,
  queuedIterationSummary,
  runtimeFindingParserFeedback,
  runtimeReviewHardFailureWhereClause,
  runtimeReviewPassFailureWhereClause,
  summarizeParserPatchGate,
  shouldAwaitAcceptanceCriteriaReview,
  verifiedNoopParserPatchRunWhereClause
} = await import("./trainingCampaigns.js");
const { resolveRuntimeSettings } = await import("../runtimeSettings.js");

test("normalizes campaign acceptance criteria with safe defaults", () => {
  assert.deepEqual(normalizeAcceptanceCriteria({}), defaultAcceptanceCriteria);
  assert.deepEqual(
    normalizeAcceptanceCriteria({
      requireAllPagesReviewed: "false",
      maxReviewFailures: "2",
      maxReviewPassFailures: "1",
      maxHighFindings: "1",
      maxMediumCriticalFindings: 3,
      maxDuplicateCandidateRate: "0.2",
      requireRouteCandidatesOnRouteTablePages: "0",
      maxQualityFailures: "4",
      maxSuspectCandidateRate: "0.3"
    }),
    {
      requireAllPagesReviewed: false,
      maxReviewFailures: 2,
      maxReviewPassFailures: 1,
      maxHighFindings: 1,
      maxMediumCriticalFindings: 3,
      maxDuplicateCandidateRate: 0.2,
      requireRouteCandidatesOnRouteTablePages: false,
      maxQualityFailures: 4,
      maxSuspectCandidateRate: 0.3
    }
  );
});

test("fails closed when review coverage or critical findings are present", () => {
  const result = evaluateDocumentAcceptance({
    pagesTotal: 7,
    pagesReviewed: 5,
    reviewFailures: 1,
    reviewPassFailures: 1,
    highFindings: 2,
    mediumCriticalFindings: 1,
    unresolvedRuntimeFindingCount: 2,
    runtimeMustReviewCandidateCount: 2,
    totalCandidateCount: 20,
    duplicateCandidateCount: 3,
    routeTablePagesWithoutRoutes: 1,
    qualityFailureCount: 2,
    suspectCandidateCount: 4,
    unreviewedParserClaimCount: 3,
    untrustedParserClaimCount: 5
  });

  assert.equal(result.passed, false);
  assert.equal(result.awaitingCodex, true);
  assert.deepEqual(result.blockers, [
    "2 page(s) missing LLM runtime review",
    "1 runtime review failure(s)",
    "1 runtime review pass recommendation/checklist failure(s)",
    "2 high-severity finding(s)",
    "1 medium critical finding(s)",
    "2 unresolved runtime review finding(s)",
    "2 runtime must-review candidate reference(s)",
    "duplicate candidate rate 0.150 exceeds 0.05",
    "1 route-table page(s) with incomplete route coverage",
    "2 deterministic quality gate failure(s)",
    "suspect candidate rate 0.200 exceeds 0.1",
    "3 parser claim(s) awaiting Codex verification",
    "2 parser claim(s) Codex did not mark trustworthy"
  ]);
});

test("treats missing runtime page image review as a hard review failure", () => {
  assert.match(runtimeReviewHardFailureWhereClause, /checkedPageImage/);
  assert.match(runtimeReviewHardFailureWhereClause, /imagePathReviewed/);
  assert.match(runtimeReviewHardFailureWhereClause, /status = 'failed'/);
  assert.match(runtimeReviewHardFailureWhereClause, /importState/);
});

test("counts manual runtime pass recommendations as pass-gate failures", () => {
  assert.match(runtimeReviewPassFailureWhereClause, /passRecommendation/);
  assert.match(runtimeReviewPassFailureWhereClause, /<> 'pass'/);
  assert.match(runtimeReviewPassFailureWhereClause, /rejectedCandidateCount/);
});

test("waits for acceptance-criteria review before retrying source-trusted pass-threshold failures", () => {
  assert.equal(shouldAwaitAcceptanceCriteriaReview({
    pagesTotal: 9,
    pagesReviewed: 9,
    reviewFailures: 0,
    reviewPassFailures: 1,
    highFindings: 0,
    mediumCriticalFindings: 0,
    unresolvedRuntimeFindingCount: 0,
    runtimeMustReviewCandidateCount: 0,
    totalCandidateCount: 56,
    duplicateCandidateCount: 0,
    routeTablePagesWithoutRoutes: 0,
    qualityFailureCount: 0,
    suspectCandidateCount: 0,
    unreviewedParserClaimCount: 0,
    untrustedParserClaimCount: 0,
    blockers: ["1 runtime review pass recommendation/checklist failure(s)"],
    pendingCandidateCount: 0,
    criteriaProposalCount: 0
  }), true);
});

test("does not wait for acceptance-criteria review with unresolved runtime findings", () => {
  assert.equal(shouldAwaitAcceptanceCriteriaReview({
    pagesTotal: 9,
    pagesReviewed: 9,
    reviewFailures: 0,
    reviewPassFailures: 1,
    highFindings: 0,
    mediumCriticalFindings: 0,
    unresolvedRuntimeFindingCount: 1,
    runtimeMustReviewCandidateCount: 0,
    totalCandidateCount: 56,
    duplicateCandidateCount: 0,
    routeTablePagesWithoutRoutes: 0,
    qualityFailureCount: 0,
    suspectCandidateCount: 0,
    unreviewedParserClaimCount: 0,
    untrustedParserClaimCount: 0,
    blockers: [
      "1 runtime review pass recommendation/checklist failure(s)",
      "1 unresolved runtime review finding(s)"
    ],
    pendingCandidateCount: 0,
    criteriaProposalCount: 0
  }), false);
});

test("passes a clean reviewed document", () => {
  const result = evaluateDocumentAcceptance({
    pagesTotal: 4,
    pagesReviewed: 4,
    reviewFailures: 0,
    reviewPassFailures: 0,
    highFindings: 0,
    mediumCriticalFindings: 0,
    unresolvedRuntimeFindingCount: 0,
    runtimeMustReviewCandidateCount: 0,
    totalCandidateCount: 40,
    duplicateCandidateCount: 1,
    routeTablePagesWithoutRoutes: 0,
    qualityFailureCount: 0,
    suspectCandidateCount: 1,
    unreviewedParserClaimCount: 0,
    untrustedParserClaimCount: 0
  });

  assert.equal(result.passed, true);
  assert.equal(result.awaitingCodex, false);
  assert.deepEqual(result.blockers, []);
  assert.equal(result.duplicateCandidateRate, 0.025);
  assert.equal(result.suspectCandidateRate, 0.025);
});

test("waits for Codex before failing documents with unreviewed parser claims", () => {
  const result = evaluateDocumentAcceptance({
    pagesTotal: 1,
    pagesReviewed: 1,
    reviewFailures: 0,
    reviewPassFailures: 0,
    highFindings: 0,
    mediumCriticalFindings: 0,
    unresolvedRuntimeFindingCount: 0,
    runtimeMustReviewCandidateCount: 0,
    totalCandidateCount: 3,
    duplicateCandidateCount: 0,
    routeTablePagesWithoutRoutes: 0,
    qualityFailureCount: 0,
    suspectCandidateCount: 0,
    unreviewedParserClaimCount: 3,
    untrustedParserClaimCount: 3
  });

  assert.equal(result.passed, false);
  assert.equal(result.awaitingCodex, true);
  assert.deepEqual(result.blockers, ["3 parser claim(s) awaiting Codex verification"]);
});

test("fails documents when Codex reviewed parser claims but did not trust them", () => {
  const result = evaluateDocumentAcceptance({
    pagesTotal: 1,
    pagesReviewed: 1,
    reviewFailures: 0,
    reviewPassFailures: 0,
    highFindings: 0,
    mediumCriticalFindings: 0,
    unresolvedRuntimeFindingCount: 0,
    runtimeMustReviewCandidateCount: 0,
    totalCandidateCount: 3,
    duplicateCandidateCount: 0,
    routeTablePagesWithoutRoutes: 0,
    qualityFailureCount: 0,
    suspectCandidateCount: 0,
    unreviewedParserClaimCount: 0,
    untrustedParserClaimCount: 2
  });

  assert.equal(result.passed, false);
  assert.equal(result.awaitingCodex, false);
  assert.deepEqual(result.blockers, ["2 parser claim(s) Codex did not mark trustworthy"]);
});

test("turns Codex edited route decisions into parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "11111111-1111-4111-8111-111111111111",
    status: "proposed",
    appliedDecision: "edited",
    entityType: "sport_route",
    displayName: "O Yoda de Camarate",
    rationale: "Codex corrected the route grade and protection from the source table."
  });

  assert.equal(feedback?.component, "route_parser");
  assert.equal(feedback?.severity, "medium");
  assert.match(feedback?.problem ?? "", /Codex corrected parser output/);
  assert.match(feedback?.evidenceText ?? "", /11111111-1111-4111-8111-111111111111/);
});

test("turns Codex rejected route decisions into low-risk-eligible parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "22222222-2222-4222-8222-222222222222",
    status: "applied",
    appliedDecision: "rejected",
    entityType: "boulder_problem",
    displayName: "rotated OCR junk",
    rationale: "The parser emitted a false positive from reversed OCR text."
  });

  assert.equal(feedback?.component, "route_parser");
  assert.equal(feedback?.severity, "medium");
  assert.match(feedback?.suggestedRule ?? "", /not emitted as candidates/);
});

test("does not turn promotion-risk-only Codex approvals into parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "33333333-3333-4333-8333-333333333333",
    status: "blocked",
    requestedDecision: "approved",
    appliedDecision: "needs_more_context",
    checkedCitations: true,
    safetyReport: { blockReasons: ["Only low-risk Codex decisions can auto-promote candidates."] },
    entityType: "boulder_problem",
    displayName: "Porco Voador",
    rationale: "Codex verified the route fields, but the source line includes safety-sensitive EXPO text."
  });

  assert.equal(feedback, null);
});

test("does not turn source-checked manual hazard reviews into parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "44444444-4444-4444-8444-444444444444",
    status: "applied",
    requestedDecision: "needs_more_context",
    appliedDecision: "needs_more_context",
    checkedCitations: true,
    safetyReport: { blockReasons: [] },
    entityType: "hazard_note",
    displayName: "Não permanecer sob a arriba",
    rationale: "Source citation and page text contain the hazard warning, but hazard notes require human review."
  });

  assert.equal(feedback, null);
});

test("does not turn source-checked promotion-only blocks into parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "55555555-5555-4555-8555-555555555555",
    status: "blocked",
    requestedDecision: "approved",
    appliedDecision: "needs_more_context",
    checkedCitations: true,
    safetyReport: { blockReasons: ["Sector promotion requires cragName."] },
    entityType: "sector",
    displayName: "Antigo",
    rationale: "Page text and citation show the sector name; canonical promotion needs the parent crag."
  });

  assert.equal(feedback, null);
});

test("does not turn source-checked missing sector hierarchy into parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "55555555-5555-4555-8555-555555555556",
    status: "applied",
    requestedDecision: "approved",
    appliedDecision: "needs_more_context",
    checkedCitations: true,
    safetyReport: { blockReasons: [] },
    entityType: "sector",
    displayName: "Antigo",
    rationale: "Page text and citation show the sector name; canonical promotion still needs the parent crag.",
    missingHierarchyContext: true
  });

  assert.equal(feedback, null);
});

test("keeps ambiguous needs-more-context route decisions as parser feedback", () => {
  const feedback = codexParserFeedbackForDecision({
    proposalId: "66666666-6666-4666-8666-666666666666",
    status: "applied",
    requestedDecision: "needs_more_context",
    appliedDecision: "needs_more_context",
    checkedCitations: true,
    safetyReport: { blockReasons: [] },
    entityType: "sport_route",
    displayName: "Blurry Table Row",
    rationale: "The row citation is ambiguous and the grade cannot be verified."
  });

  assert.equal(feedback?.component, "route_parser");
  assert.match(feedback?.suggestedRule ?? "", /Preserve enough page/);
});

test("turns route-table runtime context gaps into parser feedback", () => {
  const feedback = runtimeFindingParserFeedback({
    findingId: "77777777-7777-4777-8777-777777777777",
    findingType: "context_gap",
    severity: "high",
    entityType: null,
    evidenceText: "Rendered table row 1: \"11 Solteira na Gruta 6a 7\".",
    reason: "The source row is visible but no deterministic candidate was emitted."
  });

  assert.equal(feedback?.component, "route_parser");
  assert.equal(feedback?.severity, "high");
  assert.match(feedback?.problem ?? "", /source-visible route-table evidence/);
  assert.match(feedback?.evidenceText ?? "", /77777777-7777-4777-8777-777777777777/);
});

test("turns sector runtime context gaps into normalizer feedback", () => {
  const feedback = runtimeFindingParserFeedback({
    findingId: "77777777-7777-4777-8777-777777777778",
    findingType: "context_gap",
    severity: "medium",
    entityType: "sector",
    evidenceText: "Rendered page list shows \"C: AMN - Sectores Novos\", but the candidate extracts \"AMN Sectores Novos\".",
    reason: "The sector name did not preserve the source dash."
  });

  assert.equal(feedback?.component, "normalizer");
  assert.equal(feedback?.severity, "medium");
  assert.match(feedback?.problem ?? "", /sector naming evidence/);
  assert.match(feedback?.suggestedRule ?? "", /dash placement/);
});

test("does not turn hazard runtime findings into parser feedback", () => {
  const feedback = runtimeFindingParserFeedback({
    findingId: "88888888-8888-4888-8888-888888888888",
    findingType: "context_gap",
    severity: "high",
    entityType: "hazard_note",
    evidenceText: "Rockfall warning was not emitted.",
    reason: "Hazard note needs manual review."
  });

  assert.equal(feedback, null);
});

test("keeps campaign waiting until parser patch deployment completes", () => {
  assert.ok(parserPatchRunActiveStatuses.includes("patch_required"));
  assert.ok(parserPatchRunActiveStatuses.includes("verified"));
  assert.ok(parserPatchRunActiveStatuses.includes("pr_opened"));
  assert.match(verifiedNoopParserPatchRunWhereClause, /commit_sha IS NULL/);
  assert.match(verifiedNoopParserPatchRunWhereClause, /parser_version_after IS NOT DISTINCT FROM parser_version_before/);
  assert.match(parserPatchRunEffectiveAtExpression, /completed_at/);
  assert.match(parserPatchRunEffectiveAtExpression, /updated_at/);
  assert.deepEqual(
    summarizeParserPatchGate({
      feedbackCount: 2,
      clusterCount: 1,
      patchRunCount: 1,
      activePatchRunCount: 1,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 0,
      deployedParserVersion: null
    }),
    {
      ready: false,
      feedbackCount: 2,
      clusterCount: 1,
      patchRunCount: 1,
      activePatchRunCount: 1,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 0,
      deployedParserVersion: null,
      reason: "Waiting for active parser patch work to deploy."
    }
  );
  assert.equal(
    summarizeParserPatchGate({
      feedbackCount: 2,
      clusterCount: 1,
      patchRunCount: 1,
      activePatchRunCount: 0,
      deployedPatchRunCount: 1,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 0,
      deployedParserVersion: "worker-heuristic-v4"
    }).ready,
    true
  );
  assert.equal(
    summarizeParserPatchGate({
      feedbackCount: 4,
      clusterCount: 2,
      patchRunCount: 3,
      activePatchRunCount: 0,
      deployedPatchRunCount: 1,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 1,
      deployedParserVersion: "worker-heuristic-v4"
    }).ready,
    false,
    "a deployed patch for one cluster cannot release another cluster's source for retry"
  );
});

test("keeps campaign waiting when active patch work exists alongside failed attempts", () => {
  assert.deepEqual(
    summarizeParserPatchGate({
      feedbackCount: 3,
      clusterCount: 3,
      patchRunCount: 24,
      activePatchRunCount: 1,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 23,
      deployedParserVersion: null
    }),
    {
      ready: false,
      feedbackCount: 3,
      clusterCount: 3,
      patchRunCount: 24,
      activePatchRunCount: 1,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 23,
      deployedParserVersion: null,
      reason: "Waiting for active parser patch work to deploy."
    }
  );
});

test("does not retry the same parser when every feedback patch run is a verified no-op", () => {
  assert.deepEqual(
    summarizeParserPatchGate({
      feedbackCount: 26,
      clusterCount: 25,
      patchRunCount: 25,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 25,
      failedPatchRunCount: 0,
      deployedParserVersion: null
    }),
    {
      ready: false,
      verifiedNoop: true,
      feedbackCount: 26,
      clusterCount: 25,
      patchRunCount: 25,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 25,
      failedPatchRunCount: 0,
      deployedParserVersion: null,
      reason: "Parser feedback fixtures already pass against the current parser; no parser patch will change this iteration."
    }
  );
});

test("verified no-op parser coverage supersedes earlier failed patch attempts", () => {
  assert.deepEqual(
    summarizeParserPatchGate({
      feedbackCount: 3,
      clusterCount: 3,
      patchRunCount: 6,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 3,
      failedPatchRunCount: 3,
      deployedParserVersion: null
    }),
    {
      ready: false,
      verifiedNoop: true,
      feedbackCount: 3,
      clusterCount: 3,
      patchRunCount: 6,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 3,
      failedPatchRunCount: 3,
      deployedParserVersion: null,
      reason: "Parser feedback fixtures already pass against the current parser; no parser patch will change this iteration."
    }
  );
});

test("keeps campaign waiting when verified no-op runs do not cover every feedback cluster", () => {
  assert.deepEqual(
    summarizeParserPatchGate({
      feedbackCount: 15,
      clusterCount: 2,
      patchRunCount: 1,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 1,
      failedPatchRunCount: 0,
      deployedParserVersion: null
    }),
    {
      ready: false,
      feedbackCount: 15,
      clusterCount: 2,
      patchRunCount: 1,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 1,
      failedPatchRunCount: 0,
      deployedParserVersion: null,
      reason: "Waiting for parser patch deployment before the campaign can retry."
    }
  );
});

test("keeps campaign waiting when completed patch work still needs deployment", () => {
  assert.deepEqual(
    summarizeParserPatchGate({
      feedbackCount: 2,
      clusterCount: 1,
      patchRunCount: 1,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 0,
      deployedParserVersion: null
    }),
    {
      ready: false,
      feedbackCount: 2,
      clusterCount: 1,
      patchRunCount: 1,
      activePatchRunCount: 0,
      deployedPatchRunCount: 0,
      verifiedNoopPatchRunCount: 0,
      failedPatchRunCount: 0,
      deployedParserVersion: null,
      reason: "Waiting for parser patch deployment before the campaign can retry."
    }
  );
});

test("reports queued retry iterations without stale parser-patch blockers", () => {
  const summary = queuedIterationSummary({
    iterationId: "22222222-2222-4222-8222-222222222222",
    iterationNumber: 11,
    documentCount: 1,
    activeDocumentId: "11111111-1111-4111-8111-111111111111",
    activeRunStatus: "queued",
    queuedRuns: 1,
    reusedActiveRuns: 0
  });

  assert.equal(summary.iterationStatus, "processing");
  assert.equal(summary.processingDocuments, 1);
  assert.equal(summary.awaitingParserPatchDocuments, 0);
  assert.deepEqual(summary.blockers, []);
  assert.equal(summary.activeRunStatus, "queued");
});

test("uses the awaiting parser-patch document for the next parser loop", async () => {
  let capturedSql = "";
  let capturedParams: unknown[] = [];
  const client = {
    async query(sql: string, params: unknown[]) {
      capturedSql = sql;
      capturedParams = params;
      return { rows: [{ sourceDocumentId: "11111111-1111-4111-8111-111111111111" }] };
    }
  };

  const documentId = await loadParserPatchRetryDocumentId(client as never, "22222222-2222-4222-8222-222222222222");

  assert.equal(documentId, "11111111-1111-4111-8111-111111111111");
  assert.deepEqual(capturedParams, ["22222222-2222-4222-8222-222222222222"]);
  assert.match(capturedSql, /m\.status = 'awaiting_parser_patch'/);
  assert.match(capturedSql, /cd\.status <> 'passed'/);
  assert.match(capturedSql, /FOR UPDATE OF cd/);
});

test("flags route candidates extracted from access prose", () => {
  const flags = assessCandidateQuality({
    id: "11111111-1111-4111-8111-111111111111",
    entityType: "sport_route",
    displayName: "caminhadadura cercade",
    rawPayload: {
      entityType: "sport_route",
      name: { value: "caminhadadura cercade", citation: { sourceText: "A caminhadadura cercade 5 minutos." } },
      grade: { value: "5", citation: { sourceText: "A caminhadadura cercade 5 minutos." } }
    }
  });

  assert.equal(flags.some((flag) => flag.code === "route_from_access_or_approach_prose" && flag.severity === "failure"), true);
});

test("flags project rows that use protection counts as grades", () => {
  const flags = assessCandidateQuality({
    id: "22222222-2222-4222-8222-222222222222",
    entityType: "sport_route",
    displayName: "Proj.",
    rawPayload: {
      entityType: "sport_route",
      name: { value: "Proj.", citation: { sourceText: "11 Proj. 6" } },
      grade: { value: "6", citation: { sourceText: "11 Proj. 6" } }
    }
  });

  assert.equal(flags.some((flag) => flag.code === "project_grade_from_protection_count" && flag.severity === "failure"), true);
});

test("flags malformed OCR candidates and placeholders", () => {
  const flags = assessCandidateQuality({
    id: "33333333-3333-4333-8333-333333333333",
    entityType: "boulder_problem",
    displayName: "ok ok KK",
    rawPayload: {
      entityType: "boulder_problem",
      name: { value: "ok ok KK", citation: { sourceText: "Cunilingus $1 34 ok ok KK $1" } }
    }
  });

  assert.equal(flags.some((flag) => flag.code === "malformed_ocr_candidate" && flag.severity === "failure"), true);
  assert.equal(flags.some((flag) => flag.code === "placeholder_or_unnamed_candidate" && flag.severity === "warning"), true);
});

test("separates source-authored placeholders from parser-suspect placeholders", () => {
  const flags = assessCandidateQuality({
    id: "33333333-3333-4333-8333-333333333334",
    entityType: "boulder_problem",
    displayName: "Unnamed boulder 13",
    normalizedPayload: { sourceNameState: "source_placeholder" },
    rawPayload: {
      entityType: "boulder_problem",
      name: { raw: "****", value: "Unnamed boulder 13", citation: { sourceText: "13 **** Proj." } },
      description: { raw: "Proj.", value: "Project listed without a completed grade.", citation: { sourceText: "13 **** Proj." } }
    }
  });

  const sourcePlaceholderFlag = flags.find((flag) => flag.code === "source_placeholder_candidate");
  assert.equal(sourcePlaceholderFlag?.severity, "warning");
  assert.equal(sourcePlaceholderFlag?.countsAsParserSuspect, false);
  assert.equal(flags.some((flag) => flag.code === "placeholder_or_unnamed_candidate"), false);
});

test("accepts normalized rendered-table OCR grade aliases", () => {
  const flags = assessCandidateQuality({
    id: "44444444-4444-4444-8444-444444444444",
    entityType: "boulder_problem",
    displayName: "Rei Ubu",
    rawPayload: {
      entityType: "boulder_problem",
      name: { value: "Rei Ubu", citation: { sourceText: "16 Rei Ubu Ta Cs" } },
      grade: { value: "7A", raw: "Ta", citation: { sourceText: "16 Rei Ubu Ta Cs" } }
    }
  });

  assert.equal(flags.some((flag) => flag.severity === "failure"), false);
});

test("accepts normalized source-font grade glyphs from rendered-table citations", () => {
  const flags = assessCandidateQuality({
    id: "44444444-4444-4444-8444-444444444445",
    entityType: "boulder_problem",
    displayName: "Ponta de Aquiles",
    normalizedPayload: { extractionSubsource: "rendered_table" },
    rawPayload: {
      entityType: "boulder_problem",
      name: { value: "Ponta de Aquiles", citation: { sourceText: "Ponta de Aquiles $1%" } },
      grade: { value: "6A+", raw: "6a+", citation: { sourceText: "Ponta de Aquiles $1%" } }
    }
  });

  assert.equal(flags.some((flag) => flag.code === "malformed_ocr_candidate" && flag.severity === "failure"), false);
  assert.equal(flags.some((flag) => flag.severity === "failure"), false);
});

test("downgrades unresolved source grade glyphs for named rendered-table rows", () => {
  const flags = assessCandidateQuality({
    id: "55555555-5555-4555-8555-555555555555",
    entityType: "boulder_problem",
    displayName: "Ponta de Aquiles",
    rawPayload: {
      entityType: "boulder_problem",
      name: { value: "Ponta de Aquiles", citation: { sourceText: "Ponta de Aquiles $1%" } }
    }
  });

  assert.equal(flags.some((flag) => flag.code === "missing_grade_non_project" && flag.severity === "failure"), false);
  assert.equal(flags.some((flag) => flag.code === "malformed_ocr_candidate" && flag.severity === "failure"), false);
  assert.equal(flags.some((flag) => flag.code === "unresolved_source_grade_glyph" && flag.severity === "warning"), true);
});

test("downgrades missing grades from rendered table candidates after OCR recovery", () => {
  const flags = assessCandidateQuality({
    id: "66666666-6666-4666-8666-666666666666",
    entityType: "boulder_problem",
    displayName: "Visionaire",
    normalizedPayload: { extractionSubsource: "rendered_table" },
    rawPayload: {
      entityType: "boulder_problem",
      name: { value: "Visionaire", citation: { sourceText: "29 Visionaire" } }
    }
  });

  assert.equal(flags.some((flag) => flag.code === "missing_grade_non_project" && flag.severity === "failure"), false);
  assert.equal(flags.some((flag) => flag.code === "unresolved_source_grade_glyph" && flag.severity === "warning"), true);
});

test("only auto-accepts route parser findings for autonomous training evidence", () => {
  assert.equal(isAutonomousFindingEligible({ findingType: "missing_candidate", entityType: "sport_route" }), true);
  assert.equal(isAutonomousFindingEligible({ findingType: "normalization_error", entityType: "pitch" }), true);
  assert.equal(isAutonomousFindingEligible({ findingType: "missing_candidate", entityType: "access_note" }), false);
  assert.equal(isAutonomousFindingEligible({ findingType: "context_gap", entityType: "sport_route" }), false);
  assert.equal(
    isAutonomousFindingEligible({
      findingType: "wrong_candidate",
      entityType: "sport_route",
      reason: "mentions a private access restriction"
    }),
    false
  );
});

test("only auto-marks parser feedback useful when it stays outside access and hazard notes", () => {
  assert.equal(isAutonomousFeedbackEligible({ component: "route_parser", problem: "missed grade", suggestedRule: "parse route rows" }), true);
  assert.equal(isAutonomousFeedbackEligible({ component: "normalizer", problem: "grade typo", suggestedRule: "normalize French grades" }), true);
  assert.equal(isAutonomousFeedbackEligible({ component: "note_parser", problem: "missed access note", suggestedRule: "capture access" }), false);
  assert.equal(
    isAutonomousFeedbackEligible({ component: "route_parser", problem: "closed sector", suggestedRule: "track closure warning" }),
    false
  );
});

test("autonomous campaign advancement honors the operator safety pause", () => {
  const result = automationPauseAdvanceResult(
    resolveRuntimeSettings({
      "automation.safeModeEnabled": true,
      "automation.safeModeReason": "operator pause"
    }),
    { load1: 0.5, availableMemoryMb: 4096 }
  );

  assert.deepEqual(result, {
    campaignId: "runtime-settings",
    action: "automation_paused",
    error: "Automation safe mode is enabled: operator pause",
    nextActionSeconds: 60,
    summary: {
      safeModeEnabled: true,
      maxHostLoad1m: 6,
      minAvailableMemoryMb: 1536
    }
  });
});
