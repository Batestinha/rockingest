import type { FastifyInstance } from "fastify";
import type pg from "pg";
import { z } from "zod";
import { automationPauseReason, type HostPressure } from "../automationSafety.js";
import { recordCampaignEvent } from "../campaignEvents.js";
import { pool } from "../db.js";
import { loadRuntimeSettings, type RuntimeSettings } from "../runtimeSettings.js";
import { refreshParserGapClusters } from "./parserGaps.js";
import { webRouteTableCoverageIssues } from "../sourceCoverage.js";

const ParamsSchema = z.object({ id: z.string().uuid() });

const CreateCampaignBodySchema = z.object({
  name: z.string().trim().min(1).max(160),
  sourceDocumentIds: z.array(z.string().uuid()).min(1).max(100),
  maxIterations: z.coerce.number().int().positive().default(5),
  acceptanceCriteria: z.record(z.string(), z.unknown()).default({}),
  autoRunEnabled: z.coerce.boolean().default(false),
  autoAcceptFindings: z.coerce.boolean().default(false),
  pollIntervalSeconds: z.coerce.number().int().positive().max(86400).default(60)
});

const UpdateAutonomyBodySchema = z.object({
  autoRunEnabled: z.coerce.boolean().optional(),
  autoAcceptFindings: z.coerce.boolean().optional(),
  pollIntervalSeconds: z.coerce.number().int().positive().max(86400).optional()
});

const AbortCampaignBodySchema = z.object({
  reason: z.string().trim().max(1000).optional()
});

const ActivityQuerySchema = z.object({
  after: z.string().datetime().optional(),
  limit: z.coerce.number().int().positive().max(500).default(100)
});

const AdvanceAutonomousBodySchema = z.object({
  limit: z.coerce.number().int().positive().max(25).default(5)
});

const criticalFindingTypes = ["missing_candidate", "wrong_candidate", "normalization_error", "citation_error"];
const routeEntityTypes = ["sport_route", "boulder_problem", "multipitch_route", "pitch"];
const routeEntityTypeSet = new Set(routeEntityTypes);
const activeIterationStatuses = ["queued", "processing", "awaiting_codex"];
export const parserPatchRunActiveStatuses = [
  "queued",
  "claimed",
  "fixtures_generated",
  "verifying",
  "patch_required",
  "patched",
  "verified",
  "pr_opened",
  "auto_merge_queued",
  "promotion_queued",
  "promotion_verifying",
  "promotion_committing",
  "rollback_queued"
];
export const verifiedNoopParserPatchRunWhereClause = `
  status = 'verified'
  AND deployment_status = 'not_requested'
  AND commit_sha IS NULL
  AND parser_version_after IS NOT NULL
  AND parser_version_after IS NOT DISTINCT FROM parser_version_before
`;
export const parserPatchRunEffectiveAtExpression = `
  GREATEST(
    r.created_at,
    COALESCE(r.updated_at, r.created_at),
    COALESCE(r.completed_at, r.created_at),
    COALESCE(r.deployment_completed_at, r.created_at)
  )
`;
export const runtimeReviewHardFailureWhereClause = `
  COALESCE(summary_json->>'importState', '') <> 'incomplete'
  AND (
    status = 'failed'
    OR lower(COALESCE(summary_json #>> '{checklist,checkedPageImage}', 'false')) <> 'true'
    OR lower(COALESCE(summary_json #>> '{checklist,imagePathReviewed}', 'false')) <> 'true'
  )
`;
export const runtimeReviewPassFailureWhereClause = `
  COALESCE(summary_json->>'passRecommendation', 'pass') <> 'pass'
  OR CASE
    WHEN COALESCE(summary_json #>> '{candidateAudit,rejectedCandidateCount}', '0') ~ '^[0-9]+$'
    THEN (summary_json #>> '{candidateAudit,rejectedCandidateCount}')::int
    ELSE 0
  END > 0
`;
const autonomousFeedbackComponents = ["route_parser", "normalizer"];
const unsafeAutonomousEvidencePattern = /\b(access|hazard|danger|rockfall|loose|closed|restricted|private|ban|banned|perigo|queda|privad|interdito|proibido)\b/i;
const codexCandidateFeedbackProvider = "codex-candidate-feedback";
const codexCandidateFeedbackPromptVersion = "codex-candidate-decisions-v1";
const fallbackDeterministicParserVersion = "worker-heuristic-v3";

type QueryClient = Pick<pg.Pool | pg.PoolClient, "query">;

class CampaignActionError extends Error {
  constructor(
    public readonly code: "not_found" | "active_iteration" | "max_iterations" | "queue_complete",
    message: string,
    public readonly details?: Record<string, unknown>
  ) {
    super(message);
  }
}

interface IngestionRunRow extends Record<string, unknown> {
  id: string;
  status: string;
}

interface StartCampaignIterationResult {
  campaign: Record<string, unknown> | null;
  iterationId: string;
  iterationNumber: number;
  documentCount: number;
  activeDocumentId: string;
  activeRunStatus: string;
  queuedRuns: number;
  reusedActiveRuns: number;
}

interface StartCampaignIterationOptions {
  sourceDocumentId?: string;
}

export interface AutonomousEvidenceDecisionSummary {
  acceptedFindings: number;
  usefulFeedback: number;
  refreshedParserGaps: boolean;
}

export interface AutonomousCampaignAdvanceResult {
  campaignId: string;
  action: string;
  summary?: Record<string, unknown>;
  autoAccepted?: AutonomousEvidenceDecisionSummary;
  nextActionSeconds?: number;
  error?: string;
}

export interface ParserPatchGateStatus {
  ready: boolean;
  verifiedNoop?: boolean;
  feedbackCount: number;
  clusterCount: number;
  patchRunCount: number;
  activePatchRunCount: number;
  deployedPatchRunCount: number;
  verifiedNoopPatchRunCount: number;
  failedPatchRunCount: number;
  deployedParserVersion?: string | null;
  reason?: string;
}

export interface CampaignAcceptanceCriteria {
  requireAllPagesReviewed: boolean;
  maxReviewFailures: number;
  maxReviewPassFailures: number;
  maxHighFindings: number;
  maxMediumCriticalFindings: number;
  maxDuplicateCandidateRate: number;
  requireRouteCandidatesOnRouteTablePages: boolean;
  maxQualityFailures: number;
  maxSuspectCandidateRate: number;
}

export function queuedIterationSummary(started: {
  iterationId: string;
  iterationNumber: number;
  documentCount: number;
  activeDocumentId: string;
  activeRunStatus: string;
  queuedRuns: number;
  reusedActiveRuns: number;
}): Record<string, unknown> {
  return {
    iterationId: started.iterationId,
    iterationNumber: started.iterationNumber,
    activeDocumentId: started.activeDocumentId,
    activeRunStatus: started.activeRunStatus,
    documentCount: started.documentCount,
    passedDocuments: 0,
    failedDocuments: 0,
    processingDocuments: Math.max(1, started.queuedRuns + started.reusedActiveRuns),
    awaitingCodexDocuments: 0,
    awaitingParserPatchDocuments: 0,
    blockedDocuments: 0,
    codexFeedbackItems: 0,
    codexFeedbackItemsInserted: 0,
    parserVersions: [],
    blockers: [],
    iterationStatus: "processing",
    campaignStatus: "running",
    queuedRuns: started.queuedRuns,
    reusedActiveRuns: started.reusedActiveRuns
  };
}

export interface DocumentAcceptanceInput {
  pagesTotal: number;
  pagesReviewed: number;
  reviewFailures: number;
  reviewPassFailures: number;
  highFindings: number;
  mediumCriticalFindings: number;
  unresolvedRuntimeFindingCount: number;
  runtimeMustReviewCandidateCount: number;
  totalCandidateCount: number;
  duplicateCandidateCount: number;
  routeTablePagesWithoutRoutes: number;
  qualityFailureCount: number;
  suspectCandidateCount: number;
  unreviewedParserClaimCount: number;
  untrustedParserClaimCount: number;
}

export interface DocumentAcceptanceResult {
  passed: boolean;
  awaitingCodex: boolean;
  duplicateCandidateRate: number;
  suspectCandidateRate: number;
  blockers: string[];
}

export type CandidateQualitySeverity = "warning" | "failure";

export interface CandidateQualityFlag {
  code: string;
  severity: CandidateQualitySeverity;
  countsAsParserSuspect?: boolean;
  candidateId?: string;
  sourcePageId?: string | null;
  pageNumber?: number | null;
  entityType?: string;
  displayName?: string | null;
  evidence?: string | null;
  reason: string;
}

export interface CodexParserFeedback {
  component: string;
  severity: "low" | "medium" | "high";
  problem: string;
  suggestedRule: string;
  evidenceText: string;
}

const autoPromotionRiskBlockReason = "Only low-risk Codex decisions can auto-promote candidates.";
const safetySensitiveAutoPromotionBlockReason = "Hazard notes and topo images are not auto-promoted by Codex.";
const manualReviewOnlyEntityTypes = new Set(["hazard_note", "topo_image"]);

function safetyReportBlockReasons(value: unknown): string[] {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return [];
  }
  const blockReasons = (value as { blockReasons?: unknown }).blockReasons;
  return Array.isArray(blockReasons)
    ? blockReasons.filter((reason): reason is string => typeof reason === "string")
    : [];
}

function codexRequestedApprovalBlockedOnlyByPromotionRisk(input: {
  status: string;
  requestedDecision?: string | null;
  checkedCitations?: boolean | null;
  safetyReport?: unknown;
}): boolean {
  if (input.status !== "blocked" || !["approved", "edited"].includes(input.requestedDecision ?? "")) {
    return false;
  }
  if (input.checkedCitations !== true) {
    return false;
  }
  const blockReasons = safetyReportBlockReasons(input.safetyReport);
  return blockReasons.length > 0 && blockReasons.every((reason) => reason === autoPromotionRiskBlockReason);
}

function isManualPromotionBlockReason(reason: string): boolean {
  return (
    reason === autoPromotionRiskBlockReason
    || reason === safetySensitiveAutoPromotionBlockReason
    || /^[A-Za-z_ ]+ promotion requires [A-Za-z_ ]+\.$/.test(reason)
    || /^[A-Za-z_ ]+ is required for promotion\.$/.test(reason)
  );
}

function codexDecisionNeedsOnlyManualReview(input: {
  status: string;
  requestedDecision?: string | null;
  appliedDecision: string;
  checkedCitations?: boolean | null;
  safetyReport?: unknown;
  entityType: string;
  sourceNameState?: string | null;
  missingHierarchyContext?: boolean | null;
}): boolean {
  if (input.appliedDecision !== "needs_more_context" || input.checkedCitations !== true) {
    return false;
  }

  if (input.sourceNameState === "source_placeholder") {
    return true;
  }

  if (
    input.status === "applied"
    && ["approved", "edited"].includes(input.requestedDecision ?? "")
    && input.missingHierarchyContext === true
  ) {
    return true;
  }

  const blockReasons = safetyReportBlockReasons(input.safetyReport);
  if (
    input.status === "blocked"
    && ["approved", "edited"].includes(input.requestedDecision ?? "")
    && blockReasons.length > 0
    && blockReasons.every(isManualPromotionBlockReason)
  ) {
    return true;
  }

  return (
    input.status === "applied"
    && input.requestedDecision === "needs_more_context"
    && manualReviewOnlyEntityTypes.has(input.entityType)
  );
}

export function codexParserFeedbackForDecision(input: {
  proposalId: string;
  status: string;
  requestedDecision?: string | null;
  appliedDecision: string;
  checkedCitations?: boolean | null;
  safetyReport?: unknown;
  entityType: string;
  displayName?: string | null;
  rationale?: string | null;
  sourceNameState?: string | null;
  missingHierarchyContext?: boolean | null;
}): CodexParserFeedback | null {
  if (input.status === "proposed" && input.appliedDecision === "approved") {
    return null;
  }
  if (input.status === "applied" && input.appliedDecision === "approved") {
    return null;
  }
  if (codexRequestedApprovalBlockedOnlyByPromotionRisk(input)) {
    return null;
  }
  if (codexDecisionNeedsOnlyManualReview(input)) {
    return null;
  }

  const label = input.displayName?.trim() || "unnamed parser claim";
  const entityLabel = `${input.entityType} ${label}`;
  const component = routeEntityTypeSet.has(input.entityType)
    ? "route_parser"
    : ["approach", "parking", "access_note", "hazard_note"].includes(input.entityType)
    ? "note_parser"
    : input.entityType === "topo_image"
    ? "topo_parser"
    : "deterministic_parser";
  const severeOutcome = input.status === "blocked" || input.status === "refused" || input.appliedDecision === "rejected";
  const severity: CodexParserFeedback["severity"] = component === "route_parser"
    ? "medium"
    : severeOutcome
    ? "high"
    : "medium";
  const reason = input.rationale?.trim() || "Codex did not accept the parser claim as final truth.";
  const evidenceText = `Codex proposal ${input.proposalId} (${input.status}/${input.appliedDecision}) for ${entityLabel}: ${reason}`;

  if (input.appliedDecision === "edited") {
    return {
      component,
      severity,
      problem: `Codex corrected parser output for ${entityLabel}.`,
      suggestedRule: "Adjust deterministic extraction so the source evidence yields the Codex edited candidate without post-processing.",
      evidenceText
    };
  }
  if (input.appliedDecision === "rejected") {
    return {
      component,
      severity,
      problem: `Codex rejected false-positive parser output for ${entityLabel}.`,
      suggestedRule: "Tighten deterministic extraction so non-route text, malformed OCR, and unsupported rows are not emitted as candidates.",
      evidenceText
    };
  }
  if (input.appliedDecision === "needs_more_context") {
    return {
      component,
      severity,
      problem: `Codex could not verify parser output for ${entityLabel}.`,
      suggestedRule: "Preserve enough page, table, citation, and visual provenance for Codex to verify each emitted candidate.",
      evidenceText
    };
  }

  return {
    component,
    severity,
    problem: `Codex did not trust parser output for ${entityLabel}.`,
    suggestedRule: "Revise deterministic extraction so emitted parser claims match source evidence before campaign acceptance.",
    evidenceText
  };
}

export function runtimeFindingParserFeedback(input: {
  findingId: string;
  findingType: string;
  severity?: string | null;
  entityType?: string | null;
  evidenceText?: string | null;
  reason?: string | null;
}): CodexParserFeedback | null {
  if (![...criticalFindingTypes, "context_gap"].includes(input.findingType)) {
    return null;
  }
  const evidence = input.evidenceText?.trim() ?? "";
  const reason = input.reason?.trim() ?? "";
  if (!evidence && !reason) {
    return null;
  }
  if (unsafeAutonomousEvidencePattern.test(`${reason} ${evidence}`)) {
    return null;
  }

  const routeEntity = routeEntityTypeSet.has(input.entityType ?? "");
  const sectorEntity = input.entityType === "sector";
  const routeLikeContextGap = input.findingType === "context_gap"
    && /\b(route|rendered table row|route table|cotação|cotacao|prote[cç][oõ]es|n[ºo._ ]*da[ _]*via|grade)\b/i.test(`${reason} ${evidence}`);
  if (!routeEntity && !routeLikeContextGap && !sectorEntity) {
    return null;
  }

  const severity: CodexParserFeedback["severity"] = input.severity === "high"
    ? "high"
    : input.severity === "low"
    ? "low"
    : "medium";
  if (sectorEntity) {
    return {
      component: "normalizer",
      severity,
      problem: "Codex runtime review found source-visible sector naming evidence that deterministic extraction did not preserve faithfully.",
      suggestedRule: "Preserve source-authored sector names exactly, including punctuation, dash placement, and spacing, when emitting sector candidates.",
      evidenceText: `Runtime review finding ${input.findingId} (${input.findingType}): ${evidence || reason}`
    };
  }
  return {
    component: "route_parser",
    severity,
    problem: "Codex runtime review found source-visible route-table evidence that deterministic extraction did not emit as parser candidates.",
    suggestedRule: "Emit source-grounded route candidates for route-table rows, preserving page number, route number, name, grade, protection/count fields, and citation text when present.",
    evidenceText: `Runtime review finding ${input.findingId} (${input.findingType}): ${evidence || reason}`
  };
}

export function summarizeParserPatchGate(input: {
  feedbackCount: number;
  clusterCount: number;
  patchRunCount: number;
  activePatchRunCount: number;
  deployedPatchRunCount: number;
  verifiedNoopPatchRunCount: number;
  failedPatchRunCount: number;
  deployedParserVersion?: string | null;
}): ParserPatchGateStatus {
  if (input.feedbackCount <= 0) {
    return { ...input, ready: true, reason: "No Codex parser feedback requires a patch." };
  }
  if (input.clusterCount > 0
    && input.deployedPatchRunCount >= input.clusterCount
    && input.deployedParserVersion
    && input.activePatchRunCount === 0) {
    return { ...input, ready: true, reason: `All parser gaps have deployed patches; retry the source with ${input.deployedParserVersion} to verify closure.` };
  }
  if (input.clusterCount <= 0) {
    return { ...input, ready: false, reason: "Waiting for Codex parser feedback to become parser-gap evidence." };
  }
  if (input.patchRunCount <= 0) {
    return { ...input, ready: false, reason: "Waiting for an auto-patch run to be queued for Codex parser feedback." };
  }
  if (input.activePatchRunCount > 0) {
    return { ...input, ready: false, reason: "Waiting for active parser patch work to deploy." };
  }
  if (input.patchRunCount >= input.clusterCount
    && input.verifiedNoopPatchRunCount >= input.clusterCount) {
    return {
      ...input,
      ready: false,
      verifiedNoop: true,
      reason: "Parser feedback fixtures already pass against the current parser; no parser patch will change this iteration."
    };
  }
  if (input.failedPatchRunCount > 0) {
    return { ...input, ready: false, reason: "Parser patch work failed and needs intervention before the campaign can retry." };
  }
  return { ...input, ready: false, reason: "Waiting for parser patch deployment before the campaign can retry." };
}

export function isAutonomousFindingEligible(input: {
  findingType: string;
  entityType?: string | null;
  reason?: string | null;
  evidenceText?: string | null;
}): boolean {
  if (!criticalFindingTypes.includes(input.findingType)) {
    return false;
  }
  if (!routeEntityTypes.includes(input.entityType ?? "")) {
    return false;
  }
  return !unsafeAutonomousEvidencePattern.test(`${input.reason ?? ""} ${input.evidenceText ?? ""}`);
}

export function isAutonomousFeedbackEligible(input: {
  component: string;
  problem?: string | null;
  suggestedRule?: string | null;
  evidenceText?: string | null;
}): boolean {
  if (!autonomousFeedbackComponents.includes(input.component)) {
    return false;
  }
  return !unsafeAutonomousEvidencePattern.test(
    `${input.problem ?? ""} ${input.suggestedRule ?? ""} ${input.evidenceText ?? ""}`
  );
}

export const defaultAcceptanceCriteria: CampaignAcceptanceCriteria = {
  requireAllPagesReviewed: true,
  maxReviewFailures: 0,
  maxReviewPassFailures: 0,
  maxHighFindings: 0,
  maxMediumCriticalFindings: 0,
  maxDuplicateCandidateRate: 0.05,
  requireRouteCandidatesOnRouteTablePages: true,
  maxQualityFailures: 0,
  maxSuspectCandidateRate: 0.1
};

function nonnegativeInteger(value: unknown, fallback: number): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? Math.trunc(parsed) : fallback;
}

function nonnegativeNumber(value: unknown, fallback: number): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

function booleanSetting(value: unknown, fallback: boolean): boolean {
  if (typeof value === "boolean") {
    return value;
  }
  if (typeof value === "string") {
    return ["1", "true", "yes", "on"].includes(value.toLowerCase());
  }
  return fallback;
}

export function normalizeAcceptanceCriteria(value: unknown): CampaignAcceptanceCriteria {
  const record = value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
  return {
    requireAllPagesReviewed: booleanSetting(record.requireAllPagesReviewed, defaultAcceptanceCriteria.requireAllPagesReviewed),
    maxReviewFailures: nonnegativeInteger(record.maxReviewFailures, defaultAcceptanceCriteria.maxReviewFailures),
    maxReviewPassFailures: nonnegativeInteger(record.maxReviewPassFailures, defaultAcceptanceCriteria.maxReviewPassFailures),
    maxHighFindings: nonnegativeInteger(record.maxHighFindings, defaultAcceptanceCriteria.maxHighFindings),
    maxMediumCriticalFindings: nonnegativeInteger(
      record.maxMediumCriticalFindings,
      defaultAcceptanceCriteria.maxMediumCriticalFindings
    ),
    maxDuplicateCandidateRate: nonnegativeNumber(
      record.maxDuplicateCandidateRate,
      defaultAcceptanceCriteria.maxDuplicateCandidateRate
    ),
    requireRouteCandidatesOnRouteTablePages: booleanSetting(
      record.requireRouteCandidatesOnRouteTablePages,
      defaultAcceptanceCriteria.requireRouteCandidatesOnRouteTablePages
    ),
    maxQualityFailures: nonnegativeInteger(record.maxQualityFailures, defaultAcceptanceCriteria.maxQualityFailures),
    maxSuspectCandidateRate: nonnegativeNumber(record.maxSuspectCandidateRate, defaultAcceptanceCriteria.maxSuspectCandidateRate)
  };
}

export interface CandidateQualityInput {
  id?: string;
  sourcePageId?: string | null;
  pageNumber?: number | null;
  entityType: string;
  displayName?: string | null;
  rawPayload?: unknown;
  normalizedPayload?: unknown;
  sourceCitations?: unknown;
  confidence?: number | null;
}

function recordValue(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function fieldRecord(payload: Record<string, unknown> | null, key: string): Record<string, unknown> | null {
  return recordValue(payload?.[key]);
}

function fieldText(payload: Record<string, unknown> | null, key: string, property: "value" | "raw" = "value"): string {
  const field = fieldRecord(payload, key);
  const value = field?.[property];
  return typeof value === "string" ? value.trim() : "";
}

function collectCitationSourceTexts(value: unknown, results: string[] = []): string[] {
  if (Array.isArray(value)) {
    for (const item of value) {
      collectCitationSourceTexts(item, results);
    }
    return results;
  }
  const record = recordValue(value);
  if (!record) {
    return results;
  }
  const sourceText = record.sourceText;
  if (typeof sourceText === "string" && sourceText.trim()) {
    results.push(sourceText.trim());
  }
  const citation = recordValue(record.citation);
  if (citation) {
    collectCitationSourceTexts(citation, results);
  }
  for (const child of Object.values(record)) {
    if (child !== citation) {
      collectCitationSourceTexts(child, results);
    }
  }
  return results;
}

function candidateEvidenceText(payload: Record<string, unknown> | null, sourceCitations: unknown): string {
  const texts = [...collectCitationSourceTexts(payload), ...collectCitationSourceTexts(sourceCitations)];
  return texts.find((text) => text.trim()) ?? "";
}

function displayNameForQuality(candidate: CandidateQualityInput, payload: Record<string, unknown> | null): string {
  return candidate.displayName?.trim() || fieldText(payload, "name") || fieldText(payload, "title") || fieldText(payload, "description") || "";
}

function isRecognizedClimbingGrade(value: string): boolean {
  const normalized = value
    .trim()
    .replace(/\.$/, "")
    .replace(/\?$/, "")
    .replace(/\s+/g, " ")
    .toLowerCase();
  if (!normalized) {
    return true;
  }
  if (/^proj(?:\.|s\.)?$/.test(normalized)) {
    return true;
  }
  const fullGrade = "(?:[1-9][abc](?:\\+)?|[1-9]\\+?|iv|v\\+?|vi|vii|viii)";
  const slashSuffixGrade = "(?:[1-9][abc](?:\\+)?|[abc](?:\\+)?|[1-9]\\+?|iv|v\\+?|vi|vii|viii)";
  return new RegExp(`^${fullGrade}(?:\\/${slashSuffixGrade})?(?:\\s*cs)?$`, "i").test(normalized);
}

function isProjectLike(displayName: string, payload: Record<string, unknown> | null): boolean {
  const text = [
    displayName,
    fieldText(payload, "name"),
    fieldText(payload, "name", "raw"),
    fieldText(payload, "grade"),
    fieldText(payload, "grade", "raw"),
    fieldText(payload, "description"),
    fieldText(payload, "description", "raw")
  ].join(" ");
  return /\bproj(?:\.|s\.)?\b/i.test(text);
}

function isPlaceholderName(displayName: string, payload: Record<string, unknown> | null): boolean {
  const values = [displayName, fieldText(payload, "name"), fieldText(payload, "name", "raw")].map((value) => value.trim()).filter(Boolean);
  return /^unnamed\b/i.test(displayName) || values.some((value) => /^(?:\?+|\*{2,}|none|null|ok(?:\s+ok)?(?:\s+kk)?)$/i.test(value));
}

function isSourcePlaceholderCandidate(normalizedPayload: Record<string, unknown> | null): boolean {
  return normalizedPayload?.sourceNameState === "source_placeholder";
}

function hasUnresolvedSourceGradeGlyph(evidence: string): boolean {
  return /(?:^|\s)(?:\$1%?|\$l%?|\/1%?|\/l%?|A%|Al)(?:\s|$)/i.test(evidence);
}

function qualityFlag(
  candidate: CandidateQualityInput,
  code: string,
  severity: CandidateQualitySeverity,
  reason: string,
  evidence?: string | null,
  options?: { countsAsParserSuspect?: boolean }
): CandidateQualityFlag {
  const flag: CandidateQualityFlag = {
    code,
    severity,
    ...(options?.countsAsParserSuspect === false ? { countsAsParserSuspect: false } : {}),
    reason,
    entityType: candidate.entityType,
    displayName: candidate.displayName ?? null
  };
  if (candidate.id) {
    flag.candidateId = candidate.id;
  }
  if (candidate.sourcePageId !== undefined) {
    flag.sourcePageId = candidate.sourcePageId;
  }
  if (candidate.pageNumber !== undefined) {
    flag.pageNumber = candidate.pageNumber;
  }
  if (evidence !== undefined) {
    flag.evidence = evidence;
  }
  return flag;
}

export function assessCandidateQuality(candidate: CandidateQualityInput): CandidateQualityFlag[] {
  const payload = recordValue(candidate.rawPayload);
  const normalizedPayload = recordValue(candidate.normalizedPayload);
  const displayName = displayNameForQuality(candidate, payload);
  const grade = fieldText(payload, "grade") || fieldText(payload, "grade", "raw");
  const evidence = candidateEvidenceText(payload, candidate.sourceCitations);
  const flags: CandidateQualityFlag[] = [];
  const isRouteCandidate = routeEntityTypeSet.has(candidate.entityType);
  const placeholderName = isPlaceholderName(displayName, payload);
  const sourcePlaceholder = isSourcePlaceholderCandidate(normalizedPayload);
  const renderedTableCandidate = normalizedPayload?.extractionSubsource === "rendered_table";
  const unresolvedSourceGradeGlyph = !grade && !placeholderName && (hasUnresolvedSourceGradeGlyph(evidence) || renderedTableCandidate);
  const normalizedSourceFontGradeGlyph = Boolean(
    grade && renderedTableCandidate && isRecognizedClimbingGrade(grade) && hasUnresolvedSourceGradeGlyph(evidence)
  );

  if (!isRouteCandidate) {
    return flags;
  }

  if (/\b(?:caminhad|walk|minutes?|minutos?|parking|gps|acesso|access|estrada|carro|rotunda|trailhead)\b/i.test(evidence)) {
    flags.push(qualityFlag(
      candidate,
      "route_from_access_or_approach_prose",
      "failure",
      "Route-like candidate appears to come from access, parking, or approach prose rather than a route table.",
      evidence
    ));
  }

  if (/^proj\.?$/i.test(displayName) && /^[1-9]$/.test(grade)) {
    flags.push(qualityFlag(
      candidate,
      "project_grade_from_protection_count",
      "failure",
      "Project row has a bare numeric grade that is likely a protection/count column value.",
      evidence
    ));
  }

  if (grade && !isRecognizedClimbingGrade(grade)) {
    flags.push(qualityFlag(
      candidate,
      "malformed_grade",
      "failure",
      `Grade ${JSON.stringify(grade)} is not a recognized climbing grade token.`,
      evidence
    ));
  }

  if (!grade && !isProjectLike(displayName, payload) && !placeholderName) {
    flags.push(qualityFlag(
      candidate,
      unresolvedSourceGradeGlyph ? "unresolved_source_grade_glyph" : "missing_grade_non_project",
      unresolvedSourceGradeGlyph ? "warning" : "failure",
      unresolvedSourceGradeGlyph
        ? "Route/problem candidate has an unresolved rendered-table grade that needs manual review."
        : "Route/problem candidate has no grade and is not marked as a project or placeholder row.",
      evidence
    ));
  }

  if (placeholderName) {
    flags.push(qualityFlag(
      candidate,
      sourcePlaceholder ? "source_placeholder_candidate" : "placeholder_or_unnamed_candidate",
      "warning",
      sourcePlaceholder
        ? "Candidate name is explicitly placeholder/redacted in the source and needs manual review before promotion."
        : "Candidate name is unnamed, placeholder, or OCR filler and needs manual review.",
      evidence,
      sourcePlaceholder ? { countsAsParserSuspect: false } : undefined
    ));
  }

  if (
    /\b(?:ok\s+ok|kk|none|null)\b/i.test(displayName)
    || (!unresolvedSourceGradeGlyph && !normalizedSourceFontGradeGlyph && /(?:\$1|\/1|A%|""|"\)|\bPro\)\b|\bKK\b)/i.test(evidence))
  ) {
    flags.push(qualityFlag(
      candidate,
      "malformed_ocr_candidate",
      "failure",
      "Candidate contains OCR artifacts or malformed source tokens.",
      evidence
    ));
  }

  return flags;
}

export function evaluateDocumentAcceptance(
  input: DocumentAcceptanceInput,
  criteria: CampaignAcceptanceCriteria = defaultAcceptanceCriteria
): DocumentAcceptanceResult {
  const blockers: string[] = [];
  const duplicateCandidateRate = input.totalCandidateCount > 0
    ? input.duplicateCandidateCount / input.totalCandidateCount
    : 0;
  const suspectCandidateRate = input.totalCandidateCount > 0
    ? input.suspectCandidateCount / input.totalCandidateCount
    : 0;

  if (input.pagesTotal <= 0) {
    blockers.push("document produced no pages");
  }
  if (criteria.requireAllPagesReviewed && input.pagesReviewed < input.pagesTotal) {
    blockers.push(`${input.pagesTotal - input.pagesReviewed} page(s) missing LLM runtime review`);
  }
  if (input.reviewFailures > criteria.maxReviewFailures) {
    blockers.push(`${input.reviewFailures} runtime review failure(s)`);
  }
  if (input.reviewPassFailures > criteria.maxReviewPassFailures) {
    blockers.push(`${input.reviewPassFailures} runtime review pass recommendation/checklist failure(s)`);
  }
  if (input.highFindings > criteria.maxHighFindings) {
    blockers.push(`${input.highFindings} high-severity finding(s)`);
  }
  if (input.mediumCriticalFindings > criteria.maxMediumCriticalFindings) {
    blockers.push(`${input.mediumCriticalFindings} medium critical finding(s)`);
  }
  if (input.unresolvedRuntimeFindingCount > 0) {
    blockers.push(`${input.unresolvedRuntimeFindingCount} unresolved runtime review finding(s)`);
  }
  if (input.runtimeMustReviewCandidateCount > 0) {
    blockers.push(`${input.runtimeMustReviewCandidateCount} runtime must-review candidate reference(s)`);
  }
  if (duplicateCandidateRate > criteria.maxDuplicateCandidateRate) {
    blockers.push(`duplicate candidate rate ${duplicateCandidateRate.toFixed(3)} exceeds ${criteria.maxDuplicateCandidateRate}`);
  }
  if (criteria.requireRouteCandidatesOnRouteTablePages && input.routeTablePagesWithoutRoutes > 0) {
    blockers.push(`${input.routeTablePagesWithoutRoutes} route-table page(s) with incomplete route coverage`);
  }
  if (input.qualityFailureCount > criteria.maxQualityFailures) {
    blockers.push(`${input.qualityFailureCount} deterministic quality gate failure(s)`);
  }
  if (suspectCandidateRate > criteria.maxSuspectCandidateRate) {
    blockers.push(`suspect candidate rate ${suspectCandidateRate.toFixed(3)} exceeds ${criteria.maxSuspectCandidateRate}`);
  }
  if (input.unreviewedParserClaimCount > 0) {
    blockers.push(`${input.unreviewedParserClaimCount} parser claim(s) awaiting Codex verification`);
  }
  const reviewedButUntrustedCount = Math.max(0, input.untrustedParserClaimCount - input.unreviewedParserClaimCount);
  if (reviewedButUntrustedCount > 0) {
    blockers.push(`${reviewedButUntrustedCount} parser claim(s) Codex did not mark trustworthy`);
  }

  return {
    passed: blockers.length === 0,
    awaitingCodex: (
      (criteria.requireAllPagesReviewed && input.pagesReviewed < input.pagesTotal)
      || input.unreviewedParserClaimCount > 0
    ),
    duplicateCandidateRate,
    suspectCandidateRate,
    blockers
  };
}

export function shouldAwaitAcceptanceCriteriaReview(input: DocumentAcceptanceInput & {
  blockers?: unknown;
  pendingCandidateCount?: number;
  criteriaProposalCount?: number;
}): boolean {
  const blockers = Array.isArray(input.blockers)
    ? input.blockers.filter((blocker): blocker is string => typeof blocker === "string" && blocker.trim().length > 0)
    : [];
  return (
    input.pagesTotal > 0
    && input.pagesReviewed >= input.pagesTotal
    && input.reviewFailures === 0
    && input.reviewPassFailures > 0
    && input.highFindings === 0
    && input.mediumCriticalFindings === 0
    && input.unresolvedRuntimeFindingCount === 0
    && input.runtimeMustReviewCandidateCount === 0
    && input.duplicateCandidateCount === 0
    && input.routeTablePagesWithoutRoutes === 0
    && input.qualityFailureCount === 0
    && input.unreviewedParserClaimCount === 0
    && input.untrustedParserClaimCount === 0
    && Number(input.pendingCandidateCount ?? 0) === 0
    && Number(input.criteriaProposalCount ?? 0) === 0
    && blockers.length > 0
    && blockers.every((blocker) => /runtime review pass recommendation\/checklist failure/.test(blocker))
  );
}

async function queueIngestionRun(client: QueryClient, documentId: string): Promise<IngestionRunRow> {
  const run = await client.query(
    `
      INSERT INTO ingestion_runs (source_document_id, status, parser_plan, service_class)
      VALUES ($1, 'queued', $2, 'background')
      RETURNING id::text, status, created_at AS "createdAt"
    `,
    [
      documentId,
      {
        strategy: "deterministic_then_codex",
        candidates: ["docling", "pdfplumber", "ocrmypdf", "tesseract", "paddleocr"]
      }
    ]
  );
  const row = run.rows[0];
  if (!row) {
    throw new Error("Could not queue ingestion run.");
  }
  return row as IngestionRunRow;
}

async function allCampaignDocumentsPassed(client: QueryClient, campaignId: string): Promise<boolean> {
  const result = await client.query<{ count: number }>(
    `
      SELECT p.id::text AS id
      FROM training_campaign_documents
      WHERE campaign_id = $1
        AND status <> 'passed'
    `,
    [campaignId]
  );
  return Number(result.rows[0]?.count ?? 0) === 0;
}

async function loadNextCampaignDocument(client: QueryClient, campaignId: string): Promise<{ id: string; status: string } | null> {
  const docs = await client.query<{ id: string; status: string }>(
    `
      SELECT source_document_id::text AS id, status
      FROM training_campaign_documents
      WHERE campaign_id = $1
        AND status <> 'passed'
      ORDER BY created_at ASC
      LIMIT 1
      FOR UPDATE
    `,
    [campaignId]
  );
  return docs.rows[0] ?? null;
}

async function loadCampaignDocumentById(
  client: QueryClient,
  campaignId: string,
  sourceDocumentId: string
): Promise<{ id: string; status: string } | null> {
  const docs = await client.query<{ id: string; status: string }>(
    `
      SELECT source_document_id::text AS id, status
      FROM training_campaign_documents
      WHERE campaign_id = $1
        AND source_document_id = $2
        AND status <> 'passed'
      FOR UPDATE
    `,
    [campaignId, sourceDocumentId]
  );
  return docs.rows[0] ?? null;
}

export async function loadParserPatchRetryDocumentId(client: QueryClient, iterationId: string): Promise<string | null> {
  const docs = await client.query<{ sourceDocumentId: string }>(
    `
      SELECT m.source_document_id::text AS "sourceDocumentId"
      FROM training_campaign_metrics m
      JOIN training_campaign_documents cd
        ON cd.campaign_id = m.campaign_id
       AND cd.source_document_id = m.source_document_id
      WHERE m.iteration_id = $1
        AND m.status = 'awaiting_parser_patch'
        AND cd.status <> 'passed'
      ORDER BY m.created_at ASC
      LIMIT 1
      FOR UPDATE OF cd
    `,
    [iterationId]
  );
  return docs.rows[0]?.sourceDocumentId ?? null;
}

async function parserPatchGateForIteration(
  client: QueryClient,
  iterationId: string
): Promise<ParserPatchGateStatus> {
  const result = await client.query<{
    feedbackCount: number;
    clusterCount: number;
    patchRunCount: number;
    activePatchRunCount: number;
    deployedPatchRunCount: number;
    verifiedNoopPatchRunCount: number;
    failedPatchRunCount: number;
    deployedParserVersion: string | null;
  }>(
    `
      WITH codex_feedback AS (
        SELECT DISTINCT
          d.id,
          GREATEST(d.created_at, d.updated_at) AS evidence_ready_at
        FROM training_campaign_metrics m
        JOIN llm_runtime_reviews r ON r.ingestion_run_id = m.ingestion_run_id
        JOIN deterministic_feedback_items d ON d.review_id = r.id
        WHERE m.iteration_id = $1
          AND r.provider = $2
          AND d.status IN ('useful', 'implemented')
      ),
      feedback_clusters AS (
        SELECT
          e.cluster_id,
          MAX(f.evidence_ready_at) AS newest_feedback_at
        FROM parser_gap_evidence e
        JOIN codex_feedback f ON f.id = e.source_id
        WHERE e.source_kind = 'deterministic_feedback'
        GROUP BY e.cluster_id
      ),
      patch_runs AS (
        SELECT r.*
        FROM auto_patch_runs r
        JOIN feedback_clusters c ON c.cluster_id = r.cluster_id
        WHERE ${parserPatchRunEffectiveAtExpression} >= c.newest_feedback_at
      )
      SELECT
        (SELECT COUNT(*)::int FROM codex_feedback) AS "feedbackCount",
        (SELECT COUNT(*)::int FROM feedback_clusters) AS "clusterCount",
        (SELECT COUNT(*)::int FROM patch_runs) AS "patchRunCount",
        (
          SELECT COUNT(*)::int
          FROM patch_runs
          WHERE (status = ANY($3::text[]) OR deployment_status IN ('queued', 'running'))
            AND NOT (${verifiedNoopParserPatchRunWhereClause})
        ) AS "activePatchRunCount",
        (SELECT COUNT(DISTINCT cluster_id)::int FROM patch_runs WHERE deployment_status = 'deployed'
          AND parser_version_after IS NOT NULL AND parser_version_after IS DISTINCT FROM parser_version_before) AS "deployedPatchRunCount",
        (
          SELECT COUNT(DISTINCT cluster_id)::int
          FROM patch_runs
          WHERE ${verifiedNoopParserPatchRunWhereClause}
        ) AS "verifiedNoopPatchRunCount",
        (
          SELECT COUNT(DISTINCT failed.cluster_id)::int
          FROM patch_runs failed
          WHERE (failed.status = 'failed' OR failed.deployment_status = 'failed')
            AND NOT EXISTS (
              SELECT 1
              FROM patch_runs resolved
              WHERE resolved.cluster_id = failed.cluster_id
                AND (
                  ${verifiedNoopParserPatchRunWhereClause.replaceAll("r.", "resolved.")}
                  OR (
                    resolved.deployment_status = 'deployed'
                    AND resolved.parser_version_after IS NOT NULL
                    AND resolved.parser_version_after IS DISTINCT FROM resolved.parser_version_before
                  )
                )
            )
        ) AS "failedPatchRunCount",
        (
          SELECT parser_version_after
          FROM patch_runs
          WHERE deployment_status = 'deployed'
            AND parser_version_after IS NOT NULL
            AND parser_version_after IS DISTINCT FROM parser_version_before
          ORDER BY deployment_completed_at DESC NULLS LAST, updated_at DESC
          LIMIT 1
        ) AS "deployedParserVersion"
    `,
    [iterationId, codexCandidateFeedbackProvider, parserPatchRunActiveStatuses]
  );
  const row = result.rows[0];
  return summarizeParserPatchGate({
    feedbackCount: Number(row?.feedbackCount ?? 0),
    clusterCount: Number(row?.clusterCount ?? 0),
    patchRunCount: Number(row?.patchRunCount ?? 0),
    activePatchRunCount: Number(row?.activePatchRunCount ?? 0),
    deployedPatchRunCount: Number(row?.deployedPatchRunCount ?? 0),
    verifiedNoopPatchRunCount: Number(row?.verifiedNoopPatchRunCount ?? 0),
    failedPatchRunCount: Number(row?.failedPatchRunCount ?? 0),
    deployedParserVersion: typeof row?.deployedParserVersion === "string" ? row.deployedParserVersion : null
  });
}

async function startCampaignIteration(
  client: QueryClient,
  campaignId: string,
  options: StartCampaignIterationOptions = {}
): Promise<StartCampaignIterationResult> {
  const campaign = await client.query<{
    id: string;
    status: string;
    maxIterations: number;
  }>(
    `
      SELECT id::text, status, max_iterations AS "maxIterations"
      FROM training_campaigns
      WHERE id = $1
      FOR UPDATE
    `,
    [campaignId]
  );
  const campaignRow = campaign.rows[0];
  if (!campaignRow) {
    throw new CampaignActionError("not_found", "Training campaign not found.");
  }

  const active = await client.query<IngestionRunRow>(
    `
      SELECT id::text, status
      FROM training_campaign_iterations
      WHERE campaign_id = $1 AND status = ANY($2)
      ORDER BY iteration_number DESC
      LIMIT 1
    `,
    [campaignId, activeIterationStatuses]
  );
  if (active.rowCount) {
    throw new CampaignActionError("active_iteration", "Campaign already has an active iteration.", {
      iteration: active.rows[0]
    });
  }
  const awaitingParserPatch = await client.query<{ id: string }>(
    `
      SELECT id::text
      FROM training_campaign_iterations
      WHERE campaign_id = $1
        AND status = 'awaiting_parser_patch'
      ORDER BY iteration_number DESC
      LIMIT 1
    `,
    [campaignId]
  );
  const awaitingParserPatchId = awaitingParserPatch.rows[0]?.id;
  let parserPatchRetryDocumentId: string | null = null;
  if (awaitingParserPatchId) {
    const gate = await parserPatchGateForIteration(client, awaitingParserPatchId);
    if (!gate.ready) {
      throw new CampaignActionError("active_iteration", "Campaign is waiting for a deployed parser patch before another iteration can start.", {
        parserPatchGate: gate
      });
    }
    parserPatchRetryDocumentId = await loadParserPatchRetryDocumentId(client, awaitingParserPatchId);
    if (!parserPatchRetryDocumentId) {
      throw new CampaignActionError("queue_complete", "Parser patch iteration has no document to retry.", {
        parserPatchGate: gate,
        parserPatchIterationId: awaitingParserPatchId
      });
    }
  }

  const requestedDocumentId = options.sourceDocumentId ?? parserPatchRetryDocumentId;
  const doc = requestedDocumentId
    ? await loadCampaignDocumentById(client, campaignId, requestedDocumentId)
    : await loadNextCampaignDocument(client, campaignId);
  if (!doc) {
    throw new CampaignActionError(
      "queue_complete",
      requestedDocumentId
        ? "Requested campaign document is already complete or is not part of this campaign."
        : "Campaign document queue is already complete.",
      requestedDocumentId ? { sourceDocumentId: requestedDocumentId } : undefined
    );
  }

  const iterationCount = await client.query<{ count: number }>(
    "SELECT COUNT(*)::int AS count FROM training_campaign_iterations WHERE campaign_id = $1",
    [campaignId]
  );
  const nextIteration = Number(iterationCount.rows[0]?.count ?? 0) + 1;
  if (nextIteration > Number(campaignRow.maxIterations)) {
    throw new CampaignActionError("max_iterations", "Campaign has reached maxIterations.");
  }

  const iteration = await client.query<{ id: string }>(
    `
      INSERT INTO training_campaign_iterations (campaign_id, iteration_number, status)
      VALUES ($1, $2, 'queued')
      RETURNING id::text
    `,
    [campaignId, nextIteration]
  );
  const iterationId = iteration.rows[0]?.id;
  if (!iterationId) {
    throw new Error("Could not create training campaign iteration.");
  }

  const documentId = String(doc.id);
  const activeRun = await client.query<IngestionRunRow>(
    `
      SELECT id::text, status
      FROM ingestion_runs
      WHERE source_document_id = $1
        AND status IN ('queued', 'processing')
      ORDER BY created_at DESC
      LIMIT 1
    `,
    [documentId]
  );
  const existingRun = activeRun.rows[0];
  const run = existingRun ?? await queueIngestionRun(client, documentId);
  const queuedRuns = existingRun ? 0 : 1;
  const reusedActiveRuns = existingRun ? 1 : 0;
  const status = String(run.status) === "processing" ? "processing" : "queued";
  const initialMetrics = {
    passed: false,
    activeDocument: true,
    blockers: [`ingestion run ${status}`]
  };
  await client.query("UPDATE source_documents SET status = $2, updated_at = now() WHERE id = $1", [documentId, status]);
  await client.query(
    `
      UPDATE training_campaign_documents
      SET status = $3,
          latest_ingestion_run_id = $4,
          latest_metrics_json = $5::jsonb,
          updated_at = now()
      WHERE campaign_id = $1 AND source_document_id = $2
    `,
    [campaignId, documentId, status, run.id, JSON.stringify(initialMetrics)]
  );
  await upsertMetric(client, campaignId, iterationId, documentId, String(run.id), status, initialMetrics);
  await recordCampaignEvent(client, {
    campaignId,
    iterationId,
    sourceDocumentId: documentId,
    ingestionRunId: String(run.id),
    eventType: existingRun ? "ingestion_run_reused" : "ingestion_run_queued",
    phase: "parser",
    status,
    message: existingRun ? "Reused an active ingestion run for this campaign document." : "Queued an ingestion run for this campaign document.",
    payload: {
      iterationNumber: nextIteration,
      queuedRuns,
      reusedActiveRuns,
      parserPatchRetry: parserPatchRetryDocumentId === documentId
    }
  });

  await client.query(
    `
      UPDATE training_campaigns
      SET status = 'running', current_iteration_id = $2, updated_at = now()
      WHERE id = $1
    `,
    [campaignId, iterationId]
  );
  const detail = await loadCampaignDetails(client, campaignId);
  return {
    campaign: detail,
    iterationId,
    iterationNumber: nextIteration,
    documentCount: 1,
    activeDocumentId: documentId,
    activeRunStatus: status,
    queuedRuns,
    reusedActiveRuns
  };
}

async function loadCampaignDetails(client: QueryClient, campaignId: string): Promise<Record<string, unknown> | null> {
  const campaign = await client.query(
    `
      SELECT
        id::text,
        name,
        status,
        max_iterations AS "maxIterations",
        acceptance_criteria_json AS "acceptanceCriteria",
        current_iteration_id::text AS "currentIterationId",
        auto_run_enabled AS "autoRunEnabled",
        auto_accept_findings AS "autoAcceptFindings",
        poll_interval_seconds AS "pollIntervalSeconds",
        next_action_at AS "nextActionAt",
        last_autonomous_run_at AS "lastAutonomousRunAt",
        autonomous_error AS "autonomousError",
        autonomous_state_json AS "autonomousState",
        created_at AS "createdAt",
        updated_at AS "updatedAt"
      FROM training_campaigns
      WHERE id = $1
    `,
    [campaignId]
  );
  const row = campaign.rows[0];
  if (!row) {
    return null;
  }

  const documents = await client.query(
    `
      SELECT
        cd.source_document_id::text AS "sourceDocumentId",
        cd.status,
        cd.latest_ingestion_run_id::text AS "latestIngestionRunId",
        cd.latest_metrics_json AS "latestMetrics",
        cd.created_at AS "createdAt",
        cd.updated_at AS "updatedAt",
        d.original_filename AS "originalFilename",
        d.media_type AS "mediaType",
        d.status AS "documentStatus"
      FROM training_campaign_documents cd
      JOIN source_documents d ON d.id = cd.source_document_id
      WHERE cd.campaign_id = $1
      ORDER BY d.original_filename ASC
    `,
    [campaignId]
  );

  const iterations = await client.query(
    `
      SELECT
        id::text,
        campaign_id::text AS "campaignId",
        iteration_number AS "iterationNumber",
        status,
        parser_version AS "parserVersion",
        started_at AS "startedAt",
        completed_at AS "completedAt",
        summary_json AS summary,
        created_at AS "createdAt",
        updated_at AS "updatedAt"
      FROM training_campaign_iterations
      WHERE campaign_id = $1
      ORDER BY iteration_number DESC
    `,
    [campaignId]
  );

  const metrics = await client.query(
    `
      SELECT
        m.id::text,
        m.campaign_id::text AS "campaignId",
        m.iteration_id::text AS "iterationId",
        m.source_document_id::text AS "sourceDocumentId",
        m.ingestion_run_id::text AS "ingestionRunId",
        m.status,
        m.pages_total AS "pagesTotal",
        m.pages_reviewed AS "pagesReviewed",
        m.review_failures AS "reviewFailures",
        m.high_findings AS "highFindings",
        m.medium_critical_findings AS "mediumCriticalFindings",
        (SELECT count(*)::int FROM candidate_entities live WHERE live.ingestion_run_id=m.ingestion_run_id) AS "totalCandidateCount",
        m.route_candidate_count AS "routeCandidateCount",
        m.duplicate_candidate_count AS "duplicateCandidateCount",
        m.route_table_pages_without_routes AS "routeTablePagesWithoutRoutes",
        m.passed,
        m.metrics_json AS metrics,
        m.created_at AS "createdAt",
        m.updated_at AS "updatedAt",
        d.original_filename AS "originalFilename"
      FROM training_campaign_metrics m
      JOIN source_documents d ON d.id = m.source_document_id
      WHERE m.campaign_id = $1
      ORDER BY m.created_at DESC
      LIMIT 300
    `,
    [campaignId]
  );

  return {
    ...row,
    documentCount: documents.rows.length,
    documents: documents.rows,
    iterations: iterations.rows,
    metrics: metrics.rows
  };
}

async function loadCampaignActivity(
  client: QueryClient,
  campaignId: string,
  query: z.infer<typeof ActivityQuerySchema>
): Promise<Record<string, unknown>[]> {
  const params: unknown[] = [campaignId];
  const where = ["campaign_id = $1"];
  if (query.after) {
    params.push(query.after);
    where.push(`created_at > $${params.length}`);
  }
  params.push(query.limit);
  const limitParam = `$${params.length}`;
  const result = await client.query(
    `
      SELECT
        id::text,
        campaign_id::text AS "campaignId",
        iteration_id::text AS "iterationId",
        source_document_id::text AS "sourceDocumentId",
        ingestion_run_id::text AS "ingestionRunId",
        source_page_id::text AS "sourcePageId",
        event_type AS "eventType",
        phase,
        status,
        message,
        payload_json AS payload,
        created_at AS "createdAt"
      FROM training_campaign_events
      WHERE ${where.join(" AND ")}
      ORDER BY created_at ASC, id ASC
      LIMIT ${limitParam}
    `,
    params
  );
  return result.rows;
}

async function loadCampaignHistory(client: QueryClient, campaignId: string): Promise<Record<string, unknown>[]> {
  const result = await client.query(
    `
      WITH candidate_counts AS (
        SELECT
          c.ingestion_run_id,
          c.source_page_id,
          COUNT(*)::int AS candidate_count,
          COUNT(*) FILTER (
            WHERE COALESCE(c.normalized_payload->>'extractionSource', 'deterministic') = 'deterministic'
          )::int AS deterministic_candidate_count,
          COUNT(*) FILTER (
            WHERE COALESCE(c.normalized_payload->>'extractionSource', '') <> 'deterministic'
          )::int AS assisted_candidate_count
        FROM candidate_entities c
        JOIN training_campaign_metrics m ON m.ingestion_run_id = c.ingestion_run_id
        WHERE m.campaign_id = $1
        GROUP BY c.ingestion_run_id, c.source_page_id
      ),
      codex_counts AS (
        SELECT
          c.ingestion_run_id,
          c.source_page_id,
          COUNT(*) FILTER (WHERE p.status IN ('proposed', 'applied', 'refused', 'blocked'))::int AS codex_reviewed_count,
          COUNT(*) FILTER (
            WHERE p.status IN ('proposed', 'applied')
              AND p.applied_decision IN ('approved', 'edited')
              AND p.checked_citations IS TRUE
          )::int AS codex_trusted_count,
          COUNT(*) FILTER (WHERE p.status = 'proposed')::int AS codex_proposed_count,
          COUNT(*) FILTER (WHERE p.status = 'applied')::int AS codex_applied_count,
          COUNT(*) FILTER (WHERE p.status IN ('proposed', 'applied') AND p.applied_decision = 'rejected')::int AS codex_rejected_count,
          COUNT(*) FILTER (WHERE p.status IN ('proposed', 'applied') AND p.applied_decision = 'needs_more_context')::int AS codex_needs_context_count,
          COUNT(*) FILTER (WHERE p.status = 'blocked')::int AS codex_blocked_count,
          COUNT(*) FILTER (WHERE p.status = 'refused')::int AS codex_refused_count
        FROM candidate_entities c
        JOIN codex_candidate_decision_proposals p ON p.candidate_entity_id = c.id
        JOIN training_campaign_metrics m ON m.ingestion_run_id = c.ingestion_run_id
        WHERE m.campaign_id = $1
        GROUP BY c.ingestion_run_id, c.source_page_id
      ),
      review_counts AS (
        SELECT
          r.ingestion_run_id,
          r.source_page_id,
          COUNT(DISTINCT r.id)::int AS runtime_review_count,
          COUNT(DISTINCT r.id) FILTER (WHERE r.status = 'pending')::int AS pending_review_count,
          COUNT(DISTINCT f.id)::int AS finding_count,
          COUNT(DISTINCT f.id) FILTER (WHERE f.status = 'pending')::int AS pending_finding_count,
          COUNT(DISTINCT d.id)::int AS feedback_count,
          COUNT(DISTINCT d.id) FILTER (WHERE d.status = 'pending')::int AS pending_feedback_count,
          max(r.updated_at) AS latest_review_at
        FROM llm_runtime_reviews r
        JOIN training_campaign_metrics m ON m.ingestion_run_id = r.ingestion_run_id
        LEFT JOIN llm_runtime_review_findings f ON f.review_id = r.id
        LEFT JOIN deterministic_feedback_items d ON d.review_id = r.id
        WHERE m.campaign_id = $1
        GROUP BY r.ingestion_run_id, r.source_page_id
      ),
      latest_layout AS (
        SELECT DISTINCT ON (a.ingestion_run_id, a.source_page_id)
          a.ingestion_run_id,
          a.source_page_id,
          a.payload,
          a.confidence::float,
          a.created_at
        FROM extraction_artifacts a
        JOIN training_campaign_metrics m ON m.ingestion_run_id = a.ingestion_run_id
        WHERE m.campaign_id = $1
          AND a.artifact_type = 'page_layout'
        ORDER BY a.ingestion_run_id, a.source_page_id, a.created_at DESC
      )
      SELECT
        i.id::text AS "iterationId",
        i.iteration_number AS "iterationNumber",
        i.status AS "iterationStatus",
        m.ingestion_run_id::text AS "ingestionRunId",
        r.status AS "runStatus",
        r.created_at AS "runCreatedAt",
        r.completed_at AS "runCompletedAt",
        m.source_document_id::text AS "sourceDocumentId",
        doc.original_filename AS "originalFilename",
        p.id::text AS "sourcePageId",
        p.page_number AS "pageNumber",
        CASE WHEN p.image_storage_path IS NULL THEN NULL ELSE '/api/source-pages/' || p.id || '/image' END AS "imageUrl",
        left(COALESCE(p.text_content, ''), 2000) AS "textPreview",
        COALESCE(latest_layout.payload->>'parser', p.artifact->>'parser') AS parser,
        COALESCE(latest_layout.payload->>'mode', p.artifact->>'mode') AS mode,
        COALESCE(latest_layout.confidence, CASE
          WHEN p.artifact->>'confidence' ~ '^[0-9.]+$' THEN (p.artifact->>'confidence')::float
          ELSE NULL
        END) AS confidence,
        COALESCE(latest_layout.payload->'warnings', p.artifact->'warnings', '[]'::jsonb) AS warnings,
        COALESCE((
          SELECT json_agg(
            json_build_object(
              'id', rpt.id,
              'renderedTableKey', rpt.rendered_table_key,
              'extractorName', rpt.extractor_name,
              'extractorVersion', rpt.extractor_version,
              'orientationDegrees', rpt.orientation_degrees,
              'tableIndex', rpt.table_index,
              'boundingBox', rpt.bbox_json,
              'rows', rpt.rows_json,
              'payload', rpt.payload_json,
              'warnings', rpt.warnings,
              'confidence', rpt.confidence::float,
              'createdAt', rpt.created_at
            )
            ORDER BY rpt.table_index ASC
          )
          FROM rendered_page_tables rpt
          WHERE rpt.source_page_id = p.id
            AND rpt.ingestion_run_id = m.ingestion_run_id
        ), '[]'::json) AS "renderedTables",
        COALESCE(candidate_counts.candidate_count, 0) AS "candidateCount",
        COALESCE(candidate_counts.deterministic_candidate_count, 0) AS "deterministicCandidateCount",
        COALESCE(candidate_counts.assisted_candidate_count, 0) AS "assistedCandidateCount",
        COALESCE(review_counts.runtime_review_count, 0) AS "runtimeReviewCount",
        COALESCE(review_counts.pending_review_count, 0) AS "pendingReviewCount",
        COALESCE(review_counts.finding_count, 0) AS "findingCount",
        COALESCE(review_counts.pending_finding_count, 0) AS "pendingFindingCount",
        COALESCE(review_counts.feedback_count, 0) AS "feedbackCount",
        COALESCE(review_counts.pending_feedback_count, 0) AS "pendingFeedbackCount",
        COALESCE(codex_counts.codex_reviewed_count, 0) AS "codexReviewedCount",
        COALESCE(codex_counts.codex_trusted_count, 0) AS "codexTrustedCount",
        COALESCE(codex_counts.codex_proposed_count, 0) AS "codexProposedCount",
        COALESCE(codex_counts.codex_applied_count, 0) AS "codexAppliedCount",
        COALESCE(codex_counts.codex_rejected_count, 0) AS "codexRejectedCount",
        COALESCE(codex_counts.codex_needs_context_count, 0) AS "codexNeedsContextCount",
        COALESCE(codex_counts.codex_blocked_count, 0) AS "codexBlockedCount",
        COALESCE(codex_counts.codex_refused_count, 0) AS "codexRefusedCount",
        review_counts.latest_review_at AS "latestReviewAt"
      FROM training_campaign_metrics m
      JOIN training_campaign_iterations i ON i.id = m.iteration_id
      JOIN source_documents doc ON doc.id = m.source_document_id
      LEFT JOIN ingestion_runs r ON r.id = m.ingestion_run_id
      LEFT JOIN source_pages p
        ON p.source_document_id = m.source_document_id
       AND p.ingestion_run_id = m.ingestion_run_id
      LEFT JOIN candidate_counts ON candidate_counts.ingestion_run_id = m.ingestion_run_id AND candidate_counts.source_page_id = p.id
      LEFT JOIN review_counts ON review_counts.ingestion_run_id = m.ingestion_run_id AND review_counts.source_page_id = p.id
      LEFT JOIN codex_counts ON codex_counts.ingestion_run_id = m.ingestion_run_id AND codex_counts.source_page_id = p.id
      LEFT JOIN latest_layout ON latest_layout.ingestion_run_id = m.ingestion_run_id AND latest_layout.source_page_id = p.id
      WHERE m.campaign_id = $1
      ORDER BY doc.original_filename ASC, p.page_number ASC NULLS LAST, i.iteration_number DESC
    `,
    [campaignId]
  );
  return result.rows;
}

async function loadOrCreateCodexFeedbackReview(input: {
  client: QueryClient;
  ingestionRunId: string;
  sourceDocumentId: string;
  sourcePageId: string | null;
  parserVersion: string;
}): Promise<string> {
  const existing = await input.client.query<{ id: string }>(
    `
      SELECT id::text
      FROM llm_runtime_reviews
      WHERE ingestion_run_id = $1
        AND source_document_id = $2
        AND source_page_id IS NOT DISTINCT FROM $3::uuid
        AND provider = $4
        AND prompt_version = $5
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [
      input.ingestionRunId,
      input.sourceDocumentId,
      input.sourcePageId,
      codexCandidateFeedbackProvider,
      codexCandidateFeedbackPromptVersion
    ]
  );
  const existingId = existing.rows[0]?.id;
  if (existingId) {
    return existingId;
  }

  const inserted = await input.client.query<{ id: string }>(
    `
      INSERT INTO llm_runtime_reviews (
        ingestion_run_id,
        source_document_id,
        source_page_id,
        provider,
        model,
        prompt_version,
        deterministic_parser_version,
        status,
        summary_json,
        deterministic_candidate_count,
        confidence,
        warnings
      )
      VALUES ($1, $2, $3, $4, NULL, $5, $6, 'reviewed', $7::jsonb, 0, 1, '[]'::jsonb)
      RETURNING id::text
    `,
    [
      input.ingestionRunId,
      input.sourceDocumentId,
      input.sourcePageId,
      codexCandidateFeedbackProvider,
      codexCandidateFeedbackPromptVersion,
      input.parserVersion,
      JSON.stringify({
        source: "codex_candidate_decision_proposals",
        passRecommendation: "pass_with_manual_review",
        checklist: { checkedEveryCandidate: true }
      })
    ]
  );
  const insertedId = inserted.rows[0]?.id;
  if (!insertedId) {
    throw new Error("Could not create Codex candidate feedback review.");
  }
  return insertedId;
}

async function insertCodexParserFeedbackItem(
  client: QueryClient,
  reviewId: string,
  feedback: CodexParserFeedback
): Promise<number> {
  const inserted = await client.query(
    `
      INSERT INTO deterministic_feedback_items (
        review_id,
        component,
        problem,
        suggested_rule,
        evidence_text,
        severity,
        evidence_count,
        status
      )
      SELECT $1, $2, $3, $4, $5, $6, 1, 'useful'
      WHERE NOT EXISTS (
        SELECT 1
        FROM deterministic_feedback_items
        WHERE review_id = $1
          AND evidence_text = $5
      )
    `,
    [
      reviewId,
      feedback.component,
      feedback.problem,
      feedback.suggestedRule,
      feedback.evidenceText,
      feedback.severity
    ]
  );
  return inserted.rowCount ?? 0;
}

async function syncCodexCandidateFeedbackForRun(
  client: QueryClient,
  ingestionRunId: string
): Promise<{ insertedCount: number; totalCount: number }> {
  const proposals = await client.query<{
    proposalId: string;
    status: string;
    requestedDecision: string;
    appliedDecision: string;
    checkedCitations: boolean;
    safetyReport: unknown;
    sourceDocumentId: string;
    sourcePageId: string | null;
    entityType: string;
    displayName: string | null;
    rationale: string | null;
    sourceNameState: string | null;
    missingHierarchyContext: boolean | null;
    parserVersion: string | null;
  }>(
    `
      WITH latest_proposal AS (
        SELECT DISTINCT ON (p.candidate_entity_id)
          p.id::text AS "proposalId",
          p.candidate_entity_id,
          p.status,
          p.requested_decision AS "requestedDecision",
          p.applied_decision AS "appliedDecision",
          p.checked_citations AS "checkedCitations",
          p.safety_report_json AS "safetyReport",
          p.rationale,
          c.normalized_payload->>'sourceNameState' AS "sourceNameState",
          (
            c.entity_type = 'sector'
            AND c.raw_payload ? 'name'
            AND NOT c.raw_payload ? 'cragName'
          ) AS "missingHierarchyContext"
        FROM codex_candidate_decision_proposals p
        JOIN candidate_entities c ON c.id = p.candidate_entity_id
        WHERE c.ingestion_run_id = $1
        ORDER BY p.candidate_entity_id, p.created_at DESC
      )
      SELECT
        latest_proposal."proposalId",
        latest_proposal.status,
        latest_proposal."requestedDecision",
        latest_proposal."appliedDecision",
        latest_proposal."checkedCitations",
        latest_proposal."safetyReport",
        latest_proposal.rationale,
        latest_proposal."sourceNameState",
        latest_proposal."missingHierarchyContext",
        c.source_document_id::text AS "sourceDocumentId",
        c.source_page_id::text AS "sourcePageId",
        c.entity_type::text AS "entityType",
        c.display_name AS "displayName",
        COALESCE(
          c.normalized_payload->>'parserVersion',
          c.normalized_payload->>'extractor',
          c.raw_payload->>'parserVersion',
          c.raw_payload->>'extractor',
          $2
        ) AS "parserVersion"
      FROM latest_proposal
      JOIN candidate_entities c ON c.id = latest_proposal.candidate_entity_id
      WHERE NOT (
        latest_proposal.status IN ('proposed', 'applied')
        AND latest_proposal."appliedDecision" = 'approved'
      )
    `,
    [ingestionRunId, fallbackDeterministicParserVersion]
  );

  let insertedCount = 0;
  for (const proposal of proposals.rows) {
    const feedback = codexParserFeedbackForDecision(proposal);
    if (!feedback) {
      await client.query(
        `
          UPDATE deterministic_feedback_items d
          SET status = 'ignored',
              updated_at = now()
          FROM llm_runtime_reviews r
          WHERE r.id = d.review_id
            AND r.ingestion_run_id = $1
            AND r.provider = $2
            AND d.status IN ('useful', 'implemented')
            AND d.evidence_text LIKE $3
        `,
        [ingestionRunId, codexCandidateFeedbackProvider, `Codex proposal ${proposal.proposalId} (%`]
      );
      continue;
    }
    const reviewId = await loadOrCreateCodexFeedbackReview({
      client,
      ingestionRunId,
      sourceDocumentId: proposal.sourceDocumentId,
      sourcePageId: proposal.sourcePageId,
      parserVersion: proposal.parserVersion ?? fallbackDeterministicParserVersion
    });
    insertedCount += await insertCodexParserFeedbackItem(client, reviewId, feedback);
  }

  const runtimeFindings = await client.query<{
    findingId: string;
    findingType: string;
    severity: string | null;
    entityType: string | null;
    reason: string | null;
    evidenceText: string | null;
    sourceDocumentId: string;
    sourcePageId: string | null;
    parserVersion: string | null;
  }>(
    `
      SELECT
        f.id::text AS "findingId",
        f.finding_type AS "findingType",
        f.severity,
        f.entity_type::text AS "entityType",
        f.reason,
        f.evidence_text AS "evidenceText",
        r.source_document_id::text AS "sourceDocumentId",
        r.source_page_id::text AS "sourcePageId",
        COALESCE(r.deterministic_parser_version, $2) AS "parserVersion"
      FROM llm_runtime_review_findings f
      JOIN llm_runtime_reviews r ON r.id = f.review_id
      WHERE r.ingestion_run_id = $1
        AND r.provider <> $3
        AND f.status <> 'rejected'
    `,
    [ingestionRunId, fallbackDeterministicParserVersion, codexCandidateFeedbackProvider]
  );

  for (const finding of runtimeFindings.rows) {
    const feedback = runtimeFindingParserFeedback(finding);
    if (!feedback) {
      continue;
    }
    const reviewId = await loadOrCreateCodexFeedbackReview({
      client,
      ingestionRunId,
      sourceDocumentId: finding.sourceDocumentId,
      sourcePageId: finding.sourcePageId,
      parserVersion: finding.parserVersion ?? fallbackDeterministicParserVersion
    });
    insertedCount += await insertCodexParserFeedbackItem(client, reviewId, feedback);
  }

  const total = await client.query<{ count: number }>(
    `
      SELECT COUNT(*)::int AS count
      FROM deterministic_feedback_items d
      JOIN llm_runtime_reviews r ON r.id = d.review_id
      WHERE r.ingestion_run_id = $1
        AND r.provider = $2
        AND r.status IN ('pending', 'reviewed')
        AND d.status IN ('useful', 'implemented')
    `,
    [ingestionRunId, codexCandidateFeedbackProvider]
  );

  return {
    insertedCount,
    totalCount: Number(total.rows[0]?.count ?? 0)
  };
}

async function collectCompletedRunMetrics(
  client: QueryClient,
  documentId: string,
  ingestionRunId: string,
  criteria: CampaignAcceptanceCriteria
): Promise<Record<string, unknown>> {
  const codexFeedback = await syncCodexCandidateFeedbackForRun(client, ingestionRunId);
  const pages = await client.query(
    "SELECT COUNT(*)::int AS count FROM source_pages WHERE ingestion_run_id = $1",
    [ingestionRunId]
  );
  const reviews = await client.query(
    `
      SELECT
        COUNT(DISTINCT source_page_id) FILTER (WHERE status IN ('pending', 'reviewed'))::int AS "pagesReviewed",
        COUNT(*) FILTER (WHERE ${runtimeReviewHardFailureWhereClause})::int AS "reviewFailures",
        COUNT(DISTINCT source_page_id) FILTER (
          WHERE status IN ('pending', 'reviewed')
            AND (
              ${runtimeReviewPassFailureWhereClause}
            )
        )::int AS "reviewPassFailures",
        COALESCE(SUM(
          CASE
            WHEN status IN ('pending', 'reviewed')
              AND jsonb_typeof(summary_json->'mustReviewCandidateIds') = 'array'
            THEN jsonb_array_length(summary_json->'mustReviewCandidateIds')
            ELSE 0
          END
        ), 0)::int AS "runtimeMustReviewCandidateCount"
      FROM llm_runtime_reviews
      WHERE ingestion_run_id = $1
        AND provider <> $2
    `,
    [ingestionRunId, codexCandidateFeedbackProvider]
  );
  const findings = await client.query(
    `
      SELECT
        COUNT(*) FILTER (WHERE f.severity = 'high' AND f.status <> 'rejected')::int AS "highFindings",
        COUNT(*) FILTER (
          WHERE f.severity = 'medium'
            AND f.finding_type = ANY($2)
            AND f.status <> 'rejected'
        )::int AS "mediumCriticalFindings",
        COUNT(*) FILTER (WHERE f.status <> 'rejected')::int AS "unresolvedRuntimeFindingCount"
      FROM llm_runtime_review_findings f
      JOIN llm_runtime_reviews r ON r.id = f.review_id
      WHERE r.ingestion_run_id = $1
        AND r.status IN ('pending', 'reviewed')
    `,
    [ingestionRunId, criticalFindingTypes]
  );
  const candidates = await client.query(
    `
      SELECT
        COUNT(*)::int AS "totalCandidateCount",
        COUNT(*) FILTER (WHERE entity_type = ANY($2))::int AS "routeCandidateCount"
      FROM candidate_entities
      WHERE ingestion_run_id = $1
    `,
    [ingestionRunId, routeEntityTypes]
  );
  const duplicates = await client.query(
    `
      SELECT COALESCE(SUM(duplicate_count - 1), 0)::int AS count
      FROM (
        SELECT COUNT(*)::int AS duplicate_count
        FROM candidate_entities
        WHERE ingestion_run_id = $1
        GROUP BY
          entity_type,
          source_page_id,
          lower(COALESCE(display_name, '')),
          COALESCE(raw_payload->'grade'->>'value', '')
        HAVING COUNT(*) > 1
      ) grouped_duplicates
    `,
    [ingestionRunId]
  );
  const emptyRouteTables = await client.query(
    `
      WITH route_table_pages AS (
        SELECT id
        FROM source_pages
        WHERE source_document_id = $1
          AND ingestion_run_id = $2
          AND text_content ~* '(nome\\s+grau|emon.*uarg|cotação|cotacao|n[ºo._ ]*da[ _]*via|sector\\s+[0-9]+|setor\\s+[0-9]+|tecto do cavalo)'
      )
      SELECT COUNT(*)::int AS count
      FROM route_table_pages p
      WHERE rockingest_page_adjudications_complete($2)
      AND NOT EXISTS (
        SELECT 1
        FROM candidate_entities c
        WHERE c.ingestion_run_id = $2
          AND c.source_page_id = p.id
          AND c.entity_type = ANY($3)
      )
    `,
    [documentId, ingestionRunId, routeEntityTypes]
  );

  const qualityRows = await client.query<CandidateQualityInput>(
    `
      SELECT
        c.id::text AS id,
        c.source_page_id::text AS "sourcePageId",
        p.page_number AS "pageNumber",
        c.entity_type::text AS "entityType",
        c.display_name AS "displayName",
        c.raw_payload AS "rawPayload",
        c.normalized_payload AS "normalizedPayload",
        c.source_citations AS "sourceCitations",
        c.confidence::float AS confidence
      FROM candidate_entities c
      LEFT JOIN source_pages p ON p.id = c.source_page_id
      WHERE c.ingestion_run_id = $1
    `,
    [ingestionRunId]
  );
  const webPages = await client.query<{id:string;artifact:unknown}>(
    `SELECT id::text AS id,artifact FROM source_pages WHERE ingestion_run_id=$1
      AND artifact->'source'->>'kind'='web_snapshot'`, [ingestionRunId]);
  const routeRowCoverageIssues = webRouteTableCoverageIssues(webPages.rows,
    qualityRows.rows.map(row=>({id:String(row.id??""),source_page_id:row.sourcePageId??"",
      entity_type:row.entityType,display_name:row.displayName??null,raw_payload:row.rawPayload,
      normalized_payload:row.normalizedPayload,source_citations:row.sourceCitations})));
  const incompleteRoutePages=new Set([
    ...emptyRouteTables.rows.map(row=>String(row.id)),
    ...routeRowCoverageIssues.map(issue=>issue.pageId)
  ]);
  const qualityFlags = qualityRows.rows.flatMap((row) => assessCandidateQuality(row));
  const suspectCandidateIds = new Set(
    qualityFlags
      .filter((flag) => flag.countsAsParserSuspect !== false)
      .map((flag) => flag.candidateId ?? `${flag.sourcePageId ?? "unknown"}:${flag.displayName ?? "unknown"}`)
  );
  const qualityFailureCount = qualityFlags.filter((flag) => flag.severity === "failure").length;
  const qualityFlagCounts = qualityFlags.reduce<Record<string, number>>((counts, flag) => {
    counts[flag.code] = (counts[flag.code] ?? 0) + 1;
    return counts;
  }, {});
  const codexTrust = await client.query(
    `
      WITH latest_proposal AS (
        SELECT DISTINCT ON (p.candidate_entity_id)
          p.candidate_entity_id,
          p.status,
          p.requested_decision,
          p.applied_decision,
          p.checked_citations,
          p.safety_report_json
        FROM codex_candidate_decision_proposals p
        JOIN candidate_entities c ON c.id = p.candidate_entity_id
        WHERE c.ingestion_run_id = $1
        ORDER BY p.candidate_entity_id, p.created_at DESC
      ),
      claim_trust AS (
        SELECT
          c.id,
          latest_proposal.status,
          latest_proposal.applied_decision,
          (
            c.review_state IN ('approved', 'edited')
            OR COALESCE((
              latest_proposal.status IN ('proposed', 'applied')
              AND latest_proposal.applied_decision IN ('approved', 'edited')
            ), false)
            OR COALESCE((
              latest_proposal.status = 'blocked'
              AND latest_proposal.requested_decision IN ('approved', 'edited')
              AND latest_proposal.checked_citations IS TRUE
              AND jsonb_typeof(latest_proposal.safety_report_json->'blockReasons') = 'array'
              AND jsonb_array_length(latest_proposal.safety_report_json->'blockReasons') > 0
              AND NOT EXISTS (
                SELECT 1
                FROM jsonb_array_elements_text(latest_proposal.safety_report_json->'blockReasons') AS block_reason(value)
                WHERE block_reason.value <> 'Only low-risk Codex decisions can auto-promote candidates.'
              )
            ), false)
            OR COALESCE((
              latest_proposal.applied_decision = 'needs_more_context'
              AND latest_proposal.checked_citations IS TRUE
              AND (
                (
                  latest_proposal.status = 'blocked'
                  AND latest_proposal.requested_decision IN ('approved', 'edited')
                  AND jsonb_typeof(latest_proposal.safety_report_json->'blockReasons') = 'array'
                  AND jsonb_array_length(latest_proposal.safety_report_json->'blockReasons') > 0
                  AND NOT EXISTS (
                    SELECT 1
                    FROM jsonb_array_elements_text(latest_proposal.safety_report_json->'blockReasons') AS block_reason(value)
                    WHERE block_reason.value <> 'Only low-risk Codex decisions can auto-promote candidates.'
                      AND block_reason.value <> 'Hazard notes and topo images are not auto-promoted by Codex.'
                      AND block_reason.value !~ '^[A-Za-z_ ]+ promotion requires [A-Za-z_ ]+\\.$'
                      AND block_reason.value !~ '^[A-Za-z_ ]+ is required for promotion\\.$'
                  )
                )
                OR (
                  latest_proposal.status = 'applied'
                  AND latest_proposal.requested_decision = 'needs_more_context'
                  AND c.entity_type IN ('hazard_note', 'topo_image')
                )
                OR (
                  latest_proposal.status = 'applied'
                  AND c.normalized_payload->>'sourceNameState' = 'source_placeholder'
                )
                OR (
                  latest_proposal.status = 'applied'
                  AND latest_proposal.requested_decision IN ('approved', 'edited')
                  AND c.entity_type = 'sector'
                  AND c.raw_payload ? 'name'
                  AND NOT c.raw_payload ? 'cragName'
                )
              )
            ), false)
          ) AS codex_trusted,
          (
            c.review_state IN ('approved', 'edited')
            OR COALESCE(latest_proposal.status IN ('proposed', 'applied', 'refused', 'blocked'), false)
          ) AS codex_reviewed
        FROM candidate_entities c
        LEFT JOIN latest_proposal ON latest_proposal.candidate_entity_id = c.id
        WHERE c.ingestion_run_id = $1
      )
      SELECT
        COUNT(*)::int AS "parserClaimCount",
        COUNT(*) FILTER (WHERE codex_reviewed)::int AS "codexReviewedClaimCount",
        COUNT(*) FILTER (WHERE codex_trusted)::int AS "codexTrustedClaimCount",
        COUNT(*) FILTER (WHERE NOT codex_reviewed)::int AS "unreviewedParserClaimCount",
        COUNT(*) FILTER (WHERE NOT codex_trusted)::int AS "untrustedParserClaimCount",
        COUNT(*) FILTER (WHERE status = 'proposed' AND applied_decision IN ('approved', 'edited'))::int AS "codexProposedCount",
        COUNT(*) FILTER (WHERE status = 'applied' AND applied_decision IN ('approved', 'edited'))::int AS "codexAppliedCount",
        COUNT(*) FILTER (WHERE status IN ('proposed', 'applied') AND applied_decision = 'rejected')::int AS "codexRejectedCount",
        COUNT(*) FILTER (WHERE status IN ('proposed', 'applied') AND applied_decision = 'needs_more_context')::int AS "codexNeedsContextCount",
        COUNT(*) FILTER (WHERE status = 'refused')::int AS "codexRefusedCount",
        COUNT(*) FILTER (WHERE status = 'blocked')::int AS "codexBlockedCount"
      FROM claim_trust
    `,
    [ingestionRunId]
  );
  const codexTrustRow = codexTrust.rows[0] ?? {};
  const parserVersion = await client.query<{ parserVersion: string }>(
    `
      SELECT deterministic_parser_version AS "parserVersion"
      FROM llm_runtime_reviews
      WHERE ingestion_run_id = $1
        AND provider <> $2
        AND status IN ('pending', 'reviewed')
      ORDER BY updated_at DESC
      LIMIT 1
    `,
    [ingestionRunId, codexCandidateFeedbackProvider]
  );

  const input: DocumentAcceptanceInput = {
    pagesTotal: Number(pages.rows[0]?.count ?? 0),
    pagesReviewed: Number(reviews.rows[0]?.pagesReviewed ?? 0),
    reviewFailures: Number(reviews.rows[0]?.reviewFailures ?? 0),
    reviewPassFailures: Number(reviews.rows[0]?.reviewPassFailures ?? 0),
    highFindings: Number(findings.rows[0]?.highFindings ?? 0),
    mediumCriticalFindings: Number(findings.rows[0]?.mediumCriticalFindings ?? 0),
    unresolvedRuntimeFindingCount: Number(findings.rows[0]?.unresolvedRuntimeFindingCount ?? 0),
    runtimeMustReviewCandidateCount: Number(reviews.rows[0]?.runtimeMustReviewCandidateCount ?? 0),
    totalCandidateCount: Number(candidates.rows[0]?.totalCandidateCount ?? 0),
    duplicateCandidateCount: Number(duplicates.rows[0]?.count ?? 0),
    routeTablePagesWithoutRoutes: incompleteRoutePages.size,
    qualityFailureCount,
    suspectCandidateCount: suspectCandidateIds.size,
    unreviewedParserClaimCount: Number(codexTrustRow.unreviewedParserClaimCount ?? 0),
    untrustedParserClaimCount: Number(codexTrustRow.untrustedParserClaimCount ?? 0)
  };
  const result = evaluateDocumentAcceptance(input, criteria);

  return {
    ...input,
    routeCandidateCount: Number(candidates.rows[0]?.routeCandidateCount ?? 0),
    passed: result.passed,
    duplicateCandidateRate: result.duplicateCandidateRate,
    suspectCandidateRate: result.suspectCandidateRate,
    qualityFlagCounts,
    qualityFlags: qualityFlags.slice(0, 200),
    qualityFlagsTruncated: qualityFlags.length > 200,
    routeRowCoverageIssueCount: routeRowCoverageIssues.length,
    routeRowCoverageIssues: routeRowCoverageIssues.slice(0,200),
    routeRowCoverageIssuesTruncated: routeRowCoverageIssues.length > 200,
    awaitingCodex: result.awaitingCodex,
    parserClaimCount: Number(codexTrustRow.parserClaimCount ?? 0),
    codexReviewedClaimCount: Number(codexTrustRow.codexReviewedClaimCount ?? 0),
    codexTrustedClaimCount: Number(codexTrustRow.codexTrustedClaimCount ?? 0),
    codexProposedCount: Number(codexTrustRow.codexProposedCount ?? 0),
    codexAppliedCount: Number(codexTrustRow.codexAppliedCount ?? 0),
    codexRejectedCount: Number(codexTrustRow.codexRejectedCount ?? 0),
    codexNeedsContextCount: Number(codexTrustRow.codexNeedsContextCount ?? 0),
    codexRefusedCount: Number(codexTrustRow.codexRefusedCount ?? 0),
    codexBlockedCount: Number(codexTrustRow.codexBlockedCount ?? 0),
    codexFeedbackItems: codexFeedback.totalCount,
    codexFeedbackItemsInserted: codexFeedback.insertedCount,
    parserVersion: parserVersion.rows[0]?.parserVersion ?? null,
    blockers: result.blockers,
    criteria
  };
}

async function upsertMetric(
  client: QueryClient,
  campaignId: string,
  iterationId: string,
  documentId: string,
  ingestionRunId: string | null,
  status: string,
  metrics: Record<string, unknown>
): Promise<void> {
  await client.query(
    `
      INSERT INTO training_campaign_metrics (
        campaign_id,
        iteration_id,
        source_document_id,
        ingestion_run_id,
        status,
        pages_total,
        pages_reviewed,
        review_failures,
        high_findings,
        medium_critical_findings,
        total_candidate_count,
        route_candidate_count,
        duplicate_candidate_count,
        route_table_pages_without_routes,
        passed,
        metrics_json
      )
      VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16::jsonb)
      ON CONFLICT (iteration_id, source_document_id) DO UPDATE
      SET
        ingestion_run_id = EXCLUDED.ingestion_run_id,
        status = EXCLUDED.status,
        pages_total = EXCLUDED.pages_total,
        pages_reviewed = EXCLUDED.pages_reviewed,
        review_failures = EXCLUDED.review_failures,
        high_findings = EXCLUDED.high_findings,
        medium_critical_findings = EXCLUDED.medium_critical_findings,
        total_candidate_count = EXCLUDED.total_candidate_count,
        route_candidate_count = EXCLUDED.route_candidate_count,
        duplicate_candidate_count = EXCLUDED.duplicate_candidate_count,
        route_table_pages_without_routes = EXCLUDED.route_table_pages_without_routes,
        passed = EXCLUDED.passed,
        metrics_json = EXCLUDED.metrics_json,
        updated_at = now()
    `,
    [
      campaignId,
      iterationId,
      documentId,
      ingestionRunId,
      status,
      metrics.pagesTotal ?? 0,
      metrics.pagesReviewed ?? 0,
      metrics.reviewFailures ?? 0,
      metrics.highFindings ?? 0,
      metrics.mediumCriticalFindings ?? 0,
      metrics.totalCandidateCount ?? 0,
      metrics.routeCandidateCount ?? 0,
      metrics.duplicateCandidateCount ?? 0,
      metrics.routeTablePagesWithoutRoutes ?? 0,
      metrics.passed === true,
      JSON.stringify(metrics)
    ]
  );
}

async function evaluateCurrentIteration(client: QueryClient, campaignId: string): Promise<Record<string, unknown>> {
  const campaign = await client.query(
    `
      SELECT id::text, current_iteration_id::text AS "currentIterationId", acceptance_criteria_json AS "acceptanceCriteria"
      FROM training_campaigns
      WHERE id = $1
      FOR UPDATE
    `,
    [campaignId]
  );
  const campaignRow = campaign.rows[0];
  if (!campaignRow?.currentIterationId) {
    throw new Error("Campaign does not have a current iteration.");
  }
  const criteria = normalizeAcceptanceCriteria(campaignRow.acceptanceCriteria);
  const docs = await client.query(
    `
      SELECT
        cd.source_document_id::text AS "sourceDocumentId",
        cd.latest_ingestion_run_id::text AS "latestIngestionRunId",
        m.ingestion_run_id::text AS "metricIngestionRunId",
        r.status AS "runStatus"
      FROM training_campaign_metrics m
      JOIN training_campaign_documents cd
        ON cd.campaign_id = m.campaign_id
       AND cd.source_document_id = m.source_document_id
      LEFT JOIN ingestion_runs r ON r.id = COALESCE(m.ingestion_run_id, cd.latest_ingestion_run_id)
      WHERE m.campaign_id = $1
        AND m.iteration_id = $2
      ORDER BY m.created_at ASC
    `,
    [campaignId, campaignRow.currentIterationId]
  );

  const summary = {
    documentCount: docs.rows.length,
    passedDocuments: 0,
    failedDocuments: 0,
    processingDocuments: 0,
    awaitingCodexDocuments: 0,
    awaitingParserPatchDocuments: 0,
    blockedDocuments: 0,
    codexFeedbackItems: 0,
    codexFeedbackItemsInserted: 0,
    parserVersions: [] as string[],
    blockers: [] as string[],
    iterationStatus: "processing",
    campaignStatus: "running"
  };

  for (const doc of docs.rows) {
    const documentId = String(doc.sourceDocumentId);
    const runId = doc.metricIngestionRunId
      ? String(doc.metricIngestionRunId)
      : doc.latestIngestionRunId
      ? String(doc.latestIngestionRunId)
      : null;
    const runStatus = String(doc.runStatus ?? "missing");
    if (!runId || runStatus === "queued" || runStatus === "processing") {
      const status = runStatus === "processing" ? "processing" : "queued";
      summary.processingDocuments += 1;
      await upsertMetric(client, campaignId, String(campaignRow.currentIterationId), documentId, runId, status, {
        passed: false,
        blockers: [runId ? `ingestion run ${runStatus}` : "ingestion run missing"]
      });
      await client.query(
        "UPDATE training_campaign_documents SET status = $3, updated_at = now() WHERE campaign_id = $1 AND source_document_id = $2",
        [campaignId, documentId, status]
      );
      continue;
    }
    if (runStatus !== "completed") {
      summary.blockedDocuments += 1;
      await upsertMetric(client, campaignId, String(campaignRow.currentIterationId), documentId, runId, "blocked", {
        passed: false,
        blockers: [`ingestion run ${runStatus}`]
      });
      await client.query(
        "UPDATE training_campaign_documents SET status = 'blocked', updated_at = now() WHERE campaign_id = $1 AND source_document_id = $2",
        [campaignId, documentId]
      );
      continue;
    }

    const metrics = await collectCompletedRunMetrics(client, documentId, runId, criteria);
    summary.codexFeedbackItems += Number(metrics.codexFeedbackItems ?? 0);
    summary.codexFeedbackItemsInserted += Number(metrics.codexFeedbackItemsInserted ?? 0);
    if (typeof metrics.parserVersion === "string" && metrics.parserVersion && !summary.parserVersions.includes(metrics.parserVersion)) {
      summary.parserVersions.push(metrics.parserVersion);
    }
    const status = metrics.passed
      ? "passed"
      : metrics.awaitingCodex
      ? "awaiting_codex"
      : Number(metrics.codexFeedbackItems ?? 0) > 0
      ? "awaiting_parser_patch"
      : "failed";
    if (metrics.passed) {
      summary.passedDocuments += 1;
    } else if (metrics.awaitingCodex) {
      summary.awaitingCodexDocuments += 1;
      summary.blockers.push(`${documentId}: ${(metrics.blockers as string[]).join("; ")}`);
    } else if (status === "awaiting_parser_patch") {
      summary.awaitingParserPatchDocuments += 1;
      summary.blockers.push(`${documentId}: ${(metrics.blockers as string[]).join("; ")}; waiting for parser patch deployment`);
    } else {
      summary.failedDocuments += 1;
      summary.blockers.push(`${documentId}: ${(metrics.blockers as string[]).join("; ")}`);
    }
    await upsertMetric(client, campaignId, String(campaignRow.currentIterationId), documentId, runId, status, metrics);
    await client.query(
      `
        UPDATE training_campaign_documents
        SET status = $3,
            latest_metrics_json = $4::jsonb,
            updated_at = now()
        WHERE campaign_id = $1 AND source_document_id = $2
      `,
      [campaignId, documentId, status, JSON.stringify(metrics)]
    );
  }

  const iterationStatus = summary.processingDocuments > 0
    ? "processing"
    : summary.awaitingCodexDocuments > 0
    ? "awaiting_codex"
    : summary.awaitingParserPatchDocuments > 0
    ? "awaiting_parser_patch"
    : summary.blockedDocuments > 0
    ? "blocked"
    : summary.failedDocuments > 0
    ? "failed"
    : "passed";
  const campaignQueuePassed = iterationStatus === "passed"
    ? await allCampaignDocumentsPassed(client, campaignId)
    : false;
  const campaignStatus = iterationStatus === "passed" && campaignQueuePassed
    ? "passed"
    : iterationStatus === "blocked"
    ? "blocked"
    : "running";
  summary.iterationStatus = iterationStatus;
  summary.campaignStatus = campaignStatus;

  await client.query(
    `
      UPDATE training_campaign_iterations
      SET status = $2,
          parser_version = COALESCE($4, parser_version),
          completed_at = CASE WHEN $2 IN ('passed', 'failed', 'blocked', 'awaiting_parser_patch') THEN now() ELSE completed_at END,
          summary_json = $3::jsonb,
          updated_at = now()
      WHERE id = $1
    `,
    [campaignRow.currentIterationId, iterationStatus, JSON.stringify(summary), summary.parserVersions[0] ?? null]
  );
  await client.query(
    `
      UPDATE training_campaigns
      SET status = $2,
          auto_run_enabled = CASE WHEN $2 = 'passed' THEN false ELSE auto_run_enabled END,
          updated_at = now()
      WHERE id = $1
    `,
    [campaignId, campaignStatus]
  );
  await recordCampaignEvent(client, {
    campaignId,
    iterationId: String(campaignRow.currentIterationId),
    eventType: "campaign_iteration_evaluated",
    phase: "campaign",
    status: iterationStatus,
    message: `Campaign iteration evaluated as ${iterationStatus}.`,
    payload: summary
  });
  if (iterationStatus === "failed" || iterationStatus === "blocked" || summary.codexFeedbackItemsInserted > 0) {
    await refreshParserGapClusters(client);
  }
  return summary;
}

async function autoAcceptEligibleCampaignEvidence(
  client: QueryClient,
  campaignId: string
): Promise<AutonomousEvidenceDecisionSummary> {
  const findings = await client.query<{
    id: string;
    findingType: string;
    entityType: string | null;
    reason: string | null;
    evidenceText: string | null;
  }>(
    `
      SELECT
        f.id::text,
        f.finding_type AS "findingType",
        f.entity_type AS "entityType",
        f.reason,
        f.evidence_text AS "evidenceText"
      FROM llm_runtime_review_findings f
      JOIN llm_runtime_reviews r ON r.id = f.review_id
      JOIN training_campaigns c ON c.id = $1
      JOIN training_campaign_metrics m
        ON m.campaign_id = c.id
       AND m.iteration_id = c.current_iteration_id
       AND m.ingestion_run_id = r.ingestion_run_id
      WHERE f.status = 'pending'
    `,
    [campaignId]
  );
  const findingIds = findings.rows
    .filter((finding) => isAutonomousFindingEligible(finding))
    .map((finding) => finding.id);
  const acceptedFindings = findingIds.length
    ? (await client.query(
      `
        UPDATE llm_runtime_review_findings
        SET status = 'accepted',
            accepted_at = now(),
            rejected_at = NULL,
            created_candidate_id = NULL,
            updated_at = now()
        WHERE id = ANY($1::uuid[])
          AND status = 'pending'
      `,
      [findingIds]
    )).rowCount ?? 0
    : 0;

  const feedback = await client.query<{
    id: string;
    component: string;
    problem: string;
    suggestedRule: string;
    evidenceText: string | null;
  }>(
    `
      SELECT
        d.id::text,
        d.component,
        d.problem,
        d.suggested_rule AS "suggestedRule",
        d.evidence_text AS "evidenceText"
      FROM deterministic_feedback_items d
      JOIN llm_runtime_reviews r ON r.id = d.review_id
      JOIN training_campaigns c ON c.id = $1
      JOIN training_campaign_metrics m
        ON m.campaign_id = c.id
       AND m.iteration_id = c.current_iteration_id
       AND m.ingestion_run_id = r.ingestion_run_id
      WHERE d.status = 'pending'
    `,
    [campaignId]
  );
  const feedbackIds = feedback.rows
    .filter((item) => isAutonomousFeedbackEligible(item))
    .map((item) => item.id);
  const usefulFeedback = feedbackIds.length
    ? (await client.query(
      `
        UPDATE deterministic_feedback_items
        SET status = 'useful', updated_at = now()
        WHERE id = ANY($1::uuid[])
          AND status = 'pending'
      `,
      [feedbackIds]
    )).rowCount ?? 0
    : 0;

  if (acceptedFindings > 0 || usefulFeedback > 0) {
    await refreshParserGapClusters(client);
  }

  return {
    acceptedFindings,
    usefulFeedback,
    refreshedParserGaps: acceptedFindings > 0 || usefulFeedback > 0
  };
}

function campaignActionStatusCode(error: CampaignActionError): number {
  return error.code === "not_found" ? 404 : 409;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function automationPauseAdvanceResult(
  settings: RuntimeSettings,
  pressure?: HostPressure
): AutonomousCampaignAdvanceResult | null {
  const reason = pressure ? automationPauseReason(settings, pressure) : automationPauseReason(settings);
  return reason
    ? {
      campaignId: "runtime-settings",
      action: "automation_paused",
      error: reason,
      nextActionSeconds: 60,
      summary: {
        safeModeEnabled: settings.automation.safeModeEnabled,
        maxHostLoad1m: settings.automation.maxHostLoad1m,
        minAvailableMemoryMb: settings.automation.minAvailableMemoryMb
      }
    }
    : null;
}

async function updateAutonomousCheckpoint(
  client: QueryClient,
  campaignId: string,
  input: {
    action: string;
    nextActionSeconds?: number;
    error?: string | null;
    state?: Record<string, unknown>;
    clearStateKeys?: string[];
  }
): Promise<void> {
  const state = {
    lastAction: input.action,
    lastActionAt: new Date().toISOString(),
    ...(input.state ?? {})
  };
  await client.query(
    `
      UPDATE training_campaigns
      SET next_action_at = CASE
            WHEN $2::int IS NULL THEN next_action_at
            ELSE now() + ($2::int * interval '1 second')
          END,
          last_autonomous_run_at = now(),
          autonomous_error = $3,
          autonomous_state_json = (COALESCE(autonomous_state_json, '{}'::jsonb) - $5::text[]) || $4::jsonb,
          updated_at = now()
      WHERE id = $1
    `,
    [campaignId, input.nextActionSeconds ?? null, input.error ?? null, JSON.stringify(state), input.clearStateKeys ?? []]
  );
  await recordCampaignEvent(client, {
    campaignId,
    eventType: "autonomous_checkpoint",
    phase: "automation",
    status: input.error ? "error" : "ok",
    message: input.error ? `${input.action}: ${input.error}` : input.action,
    payload: {
      nextActionSeconds: input.nextActionSeconds ?? null,
      state
    }
  });
}

async function iterationCount(client: QueryClient, campaignId: string): Promise<number> {
  const result = await client.query<{ count: number }>(
    "SELECT COUNT(*)::int AS count FROM training_campaign_iterations WHERE campaign_id = $1",
    [campaignId]
  );
  return Number(result.rows[0]?.count ?? 0);
}

async function shouldAwaitAcceptanceCriteriaReviewForIteration(
  client: QueryClient,
  campaignId: string,
  iterationId: string
): Promise<boolean> {
  const result = await client.query<{
    pagesTotal: number;
    pagesReviewed: number;
    reviewFailures: number;
    reviewPassFailures: number;
    highFindings: number;
    mediumCriticalFindings: number;
    unresolvedRuntimeFindingCount: number;
    runtimeMustReviewCandidateCount: number;
    totalCandidateCount: number;
    duplicateCandidateCount: number;
    routeTablePagesWithoutRoutes: number;
    qualityFailureCount: number;
    suspectCandidateCount: number;
    unreviewedParserClaimCount: number;
    untrustedParserClaimCount: number;
    blockers: unknown;
    pendingCandidateCount: number;
    criteriaProposalCount: number;
  }>(
    `
      SELECT
        m.pages_total AS "pagesTotal",
        m.pages_reviewed AS "pagesReviewed",
        m.review_failures AS "reviewFailures",
        COALESCE((m.metrics_json->>'reviewPassFailures')::int, 0) AS "reviewPassFailures",
        m.high_findings AS "highFindings",
        m.medium_critical_findings AS "mediumCriticalFindings",
        COALESCE((m.metrics_json->>'unresolvedRuntimeFindingCount')::int, 0) AS "unresolvedRuntimeFindingCount",
        COALESCE((m.metrics_json->>'runtimeMustReviewCandidateCount')::int, 0) AS "runtimeMustReviewCandidateCount",
        (SELECT count(*)::int FROM candidate_entities live WHERE live.ingestion_run_id=m.ingestion_run_id) AS "totalCandidateCount",
        m.duplicate_candidate_count AS "duplicateCandidateCount",
        m.route_table_pages_without_routes AS "routeTablePagesWithoutRoutes",
        COALESCE((m.metrics_json->>'qualityFailureCount')::int, 0) AS "qualityFailureCount",
        COALESCE((m.metrics_json->>'suspectCandidateCount')::int, 0) AS "suspectCandidateCount",
        COALESCE((m.metrics_json->>'unreviewedParserClaimCount')::int, 0) AS "unreviewedParserClaimCount",
        COALESCE((m.metrics_json->>'untrustedParserClaimCount')::int, 0) AS "untrustedParserClaimCount",
        COALESCE(m.metrics_json->'blockers', '[]'::jsonb) AS blockers,
        (
          SELECT COUNT(*)::int
          FROM candidate_entities candidate
          WHERE candidate.ingestion_run_id = m.ingestion_run_id
            AND (
              candidate.review_state = 'pending'
              OR (
                candidate.review_state = 'needs_more_context'
                AND candidate.entity_type = 'access_note'
              )
            )
        ) AS "pendingCandidateCount",
        (
          SELECT COUNT(*)::int
          FROM codex_acceptance_criteria_proposals proposal
          WHERE proposal.campaign_id = m.campaign_id
            AND proposal.created_at >= m.created_at
        ) AS "criteriaProposalCount"
      FROM training_campaign_metrics m
      WHERE m.campaign_id = $1
        AND m.iteration_id = $2
        AND m.status = 'failed'
      ORDER BY m.updated_at DESC
      LIMIT 1
    `,
    [campaignId, iterationId]
  );
  const row = result.rows[0];
  return row ? shouldAwaitAcceptanceCriteriaReview({
    pagesTotal: Number(row.pagesTotal ?? 0),
    pagesReviewed: Number(row.pagesReviewed ?? 0),
    reviewFailures: Number(row.reviewFailures ?? 0),
    reviewPassFailures: Number(row.reviewPassFailures ?? 0),
    highFindings: Number(row.highFindings ?? 0),
    mediumCriticalFindings: Number(row.mediumCriticalFindings ?? 0),
    unresolvedRuntimeFindingCount: Number(row.unresolvedRuntimeFindingCount ?? 0),
    runtimeMustReviewCandidateCount: Number(row.runtimeMustReviewCandidateCount ?? 0),
    totalCandidateCount: Number(row.totalCandidateCount ?? 0),
    duplicateCandidateCount: Number(row.duplicateCandidateCount ?? 0),
    routeTablePagesWithoutRoutes: Number(row.routeTablePagesWithoutRoutes ?? 0),
    qualityFailureCount: Number(row.qualityFailureCount ?? 0),
    suspectCandidateCount: Number(row.suspectCandidateCount ?? 0),
    unreviewedParserClaimCount: Number(row.unreviewedParserClaimCount ?? 0),
    untrustedParserClaimCount: Number(row.untrustedParserClaimCount ?? 0),
    blockers: row.blockers,
    pendingCandidateCount: Number(row.pendingCandidateCount ?? 0),
    criteriaProposalCount: Number(row.criteriaProposalCount ?? 0)
  }) : false;
}

async function advanceAutonomousCampaign(
  client: QueryClient,
  campaignId: string
): Promise<AutonomousCampaignAdvanceResult> {
  const campaign = await client.query<{
    id: string;
    status: string;
    maxIterations: number;
    currentIterationId: string | null;
    autoRunEnabled: boolean;
    autoAcceptFindings: boolean;
    pollIntervalSeconds: number;
  }>(
    `
      SELECT
        id::text,
        status,
        max_iterations AS "maxIterations",
        current_iteration_id::text AS "currentIterationId",
        auto_run_enabled AS "autoRunEnabled",
        auto_accept_findings AS "autoAcceptFindings",
        poll_interval_seconds AS "pollIntervalSeconds"
      FROM training_campaigns
      WHERE id = $1
      FOR UPDATE
    `,
    [campaignId]
  );
  const campaignRow = campaign.rows[0];
  if (!campaignRow) {
    return { campaignId, action: "missing", error: "Training campaign not found." };
  }
  if (!campaignRow.autoRunEnabled || ["passed", "cancelled"].includes(campaignRow.status)) {
    await updateAutonomousCheckpoint(client, campaignId, { action: "idle" });
    return { campaignId, action: "idle" };
  }

  const nextActionSeconds = Math.max(1, Number(campaignRow.pollIntervalSeconds));
  if (!campaignRow.currentIterationId) {
    if (await allCampaignDocumentsPassed(client, campaignId)) {
      await client.query(
        "UPDATE training_campaigns SET status = 'passed', auto_run_enabled = false, updated_at = now() WHERE id = $1",
        [campaignId]
      );
      await updateAutonomousCheckpoint(client, campaignId, { action: "passed" });
      return { campaignId, action: "passed" };
    }
    const started = await startCampaignIteration(client, campaignId);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "queued_iteration",
      nextActionSeconds,
      state: {
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        activeDocumentId: started.activeDocumentId,
        queuedRuns: started.queuedRuns,
        reusedActiveRuns: started.reusedActiveRuns
      }
    });
    return {
      campaignId,
      action: "queued_iteration",
      summary: {
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        activeDocumentId: started.activeDocumentId,
        documentCount: started.documentCount,
        queuedRuns: started.queuedRuns,
        reusedActiveRuns: started.reusedActiveRuns
      },
      nextActionSeconds
    };
  }

  const iteration = await client.query<{
    id: string;
    status: string;
    iterationNumber: number;
  }>(
    `
      SELECT id::text, status, iteration_number AS "iterationNumber"
      FROM training_campaign_iterations
      WHERE id = $1
      FOR UPDATE
    `,
    [campaignRow.currentIterationId]
  );
  const iterationRow = iteration.rows[0];
  if (!iterationRow) {
    if (await allCampaignDocumentsPassed(client, campaignId)) {
      await client.query(
        "UPDATE training_campaigns SET status = 'passed', auto_run_enabled = false, updated_at = now() WHERE id = $1",
        [campaignId]
      );
      await updateAutonomousCheckpoint(client, campaignId, { action: "passed" });
      return { campaignId, action: "passed" };
    }
    const started = await startCampaignIteration(client, campaignId);
    const summary = queuedIterationSummary(started);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "recovered_missing_iteration",
      nextActionSeconds,
      state: {
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        activeDocumentId: started.activeDocumentId,
        summary
      },
      clearStateKeys: ["parserPatchGate"]
    });
    return { campaignId, action: "recovered_missing_iteration", summary, nextActionSeconds };
  }

  if (activeIterationStatuses.includes(iterationRow.status)) {
    const summary = await evaluateCurrentIteration(client, campaignId);
    const iterationStatus = String(summary.iterationStatus ?? "processing");
    const shouldAcceptEvidence = campaignRow.autoAcceptFindings && ["failed", "blocked"].includes(iterationStatus);
    const autoAccepted = shouldAcceptEvidence
      ? await autoAcceptEligibleCampaignEvidence(client, campaignId)
      : undefined;
    await updateAutonomousCheckpoint(client, campaignId, {
      action: `evaluated_${iterationStatus}`,
      nextActionSeconds,
      state: { summary, autoAccepted },
      clearStateKeys: ["parserPatchGate"]
    });
    const result: AutonomousCampaignAdvanceResult = {
      campaignId,
      action: `evaluated_${iterationStatus}`,
      summary,
      nextActionSeconds
    };
    if (autoAccepted) {
      result.autoAccepted = autoAccepted;
    }
    return result;
  }

  if (iterationRow.status === "passed") {
    if (await allCampaignDocumentsPassed(client, campaignId)) {
      await client.query(
        "UPDATE training_campaigns SET status = 'passed', auto_run_enabled = false, updated_at = now() WHERE id = $1",
        [campaignId]
      );
      await updateAutonomousCheckpoint(client, campaignId, { action: "passed" });
      return { campaignId, action: "passed" };
    }
    const count = await iterationCount(client, campaignId);
    if (count >= Number(campaignRow.maxIterations)) {
      const iterationLimitError = "Campaign reached its bounded maxIterations limit.";
      await client.query(
        `
          UPDATE training_campaigns
          SET status = 'blocked',
              auto_run_enabled = false,
              autonomous_error = $2,
              updated_at = now()
          WHERE id = $1
        `,
        [campaignId, iterationLimitError]
      );
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "iteration_limit_reached",
        error: iterationLimitError,
        state: { iterationCount: count, maxIterations: campaignRow.maxIterations }
      });
      return { campaignId, action: "iteration_limit_reached", error: iterationLimitError };
    }
    const started = await startCampaignIteration(client, campaignId);
    const summary = queuedIterationSummary(started);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "queued_next_document",
      nextActionSeconds,
      state: {
        previousIterationId: iterationRow.id,
        previousIterationStatus: iterationRow.status,
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        activeDocumentId: started.activeDocumentId,
        summary
      },
      clearStateKeys: ["parserPatchGate"]
    });
    return {
      campaignId,
      action: "queued_next_document",
      summary,
      nextActionSeconds
    };
  }

  if (iterationRow.status === "awaiting_parser_patch") {
    const gate = await parserPatchGateForIteration(client, iterationRow.id);
    if (gate.verifiedNoop) {
      const reevaluatedSummary = await evaluateCurrentIteration(client, campaignId);
      const reevaluatedStatus = String(reevaluatedSummary.iterationStatus ?? "awaiting_parser_patch");
      if (reevaluatedStatus === "passed") {
        await updateAutonomousCheckpoint(client, campaignId, {
          action: "passed_after_verified_noop_parser_patch",
          state: {
            parserPatchGate: gate,
            iterationId: iterationRow.id,
            iterationNumber: iterationRow.iterationNumber,
            summary: reevaluatedSummary
          }
        });
        return {
          campaignId,
          action: "passed_after_verified_noop_parser_patch",
          summary: reevaluatedSummary
        };
      }

      const noPatchError = "Parser patch fixtures pass against the current parser; remaining blockers require Codex review, acceptance-criteria adjustment, or manual operator review.";
      await client.query(
        `
          UPDATE training_campaigns
          SET status = 'blocked',
              auto_run_enabled = false,
              autonomous_error = $2,
              updated_at = now()
          WHERE id = $1
        `,
        [campaignId, noPatchError]
      );
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "verified_noop_parser_patch_blocked",
        error: noPatchError,
        state: {
          parserPatchGate: gate,
          iterationId: iterationRow.id,
          iterationNumber: iterationRow.iterationNumber,
          summary: reevaluatedSummary
        }
      });
      return {
        campaignId,
        action: "verified_noop_parser_patch_blocked",
        summary: reevaluatedSummary,
        error: noPatchError
      };
    }
    if (!gate.ready) {
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "awaiting_parser_patch",
        nextActionSeconds,
        state: { parserPatchGate: gate, iterationId: iterationRow.id, iterationNumber: iterationRow.iterationNumber }
      });
      return {
        campaignId,
        action: "awaiting_parser_patch",
        summary: { parserPatchGate: gate, iterationId: iterationRow.id, iterationNumber: iterationRow.iterationNumber },
        nextActionSeconds
      };
    }
    const count = await iterationCount(client, campaignId);
    if (count >= Number(campaignRow.maxIterations)) {
      const iterationLimitError = "Campaign reached its bounded maxIterations limit.";
      await client.query(
        `
          UPDATE training_campaigns
          SET status = 'blocked',
              auto_run_enabled = false,
              autonomous_error = $2,
              updated_at = now()
          WHERE id = $1
        `,
        [campaignId, iterationLimitError]
      );
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "iteration_limit_reached",
        error: iterationLimitError,
        state: { iterationCount: count, maxIterations: campaignRow.maxIterations, parserPatchGate: gate }
      });
      return { campaignId, action: "iteration_limit_reached", error: iterationLimitError };
    }

    const started = await startCampaignIteration(client, campaignId);
    const summary = { ...queuedIterationSummary(started), parserPatchGate: gate };
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "queued_next_iteration_after_parser_patch",
      nextActionSeconds,
      state: {
        previousIterationId: iterationRow.id,
        previousIterationStatus: iterationRow.status,
        parserPatchGate: gate,
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        activeDocumentId: started.activeDocumentId,
        summary
      }
    });
    return {
      campaignId,
      action: "queued_next_iteration_after_parser_patch",
      summary,
      nextActionSeconds
    };
  }

  if (["failed", "blocked"].includes(iterationRow.status)) {
    const reevaluatedSummary = await evaluateCurrentIteration(client, campaignId);
    const reevaluatedStatus = String(reevaluatedSummary.iterationStatus ?? iterationRow.status);
    if (!["failed", "blocked"].includes(reevaluatedStatus)) {
      await updateAutonomousCheckpoint(client, campaignId, {
        action: `reevaluated_${reevaluatedStatus}`,
        nextActionSeconds,
        state: {
          previousIterationId: iterationRow.id,
          previousIterationStatus: iterationRow.status,
          summary: reevaluatedSummary
        },
        clearStateKeys: ["parserPatchGate"]
      });
      return {
        campaignId,
        action: `reevaluated_${reevaluatedStatus}`,
        summary: reevaluatedSummary,
        nextActionSeconds
      };
    }

    const autoAccepted = campaignRow.autoAcceptFindings
      ? await autoAcceptEligibleCampaignEvidence(client, campaignId)
      : undefined;
    if (await shouldAwaitAcceptanceCriteriaReviewForIteration(client, campaignId, iterationRow.id)) {
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "awaiting_acceptance_criteria",
        nextActionSeconds,
        state: {
          iterationId: iterationRow.id,
          iterationNumber: iterationRow.iterationNumber,
          summary: reevaluatedSummary,
          autoAccepted
        },
        clearStateKeys: ["parserPatchGate"]
      });
      const result: AutonomousCampaignAdvanceResult = {
        campaignId,
        action: "awaiting_acceptance_criteria",
        summary: reevaluatedSummary,
        nextActionSeconds
      };
      if (autoAccepted) {
        result.autoAccepted = autoAccepted;
      }
      return result;
    }
    const count = await iterationCount(client, campaignId);
    if (count >= Number(campaignRow.maxIterations)) {
      const iterationLimitError = "Campaign reached its bounded maxIterations limit.";
      await client.query(
        `
          UPDATE training_campaigns
          SET status = 'blocked',
              auto_run_enabled = false,
              autonomous_error = $2,
              updated_at = now()
          WHERE id = $1
        `,
        [campaignId, iterationLimitError]
      );
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "iteration_limit_reached",
        error: iterationLimitError,
        state: { iterationCount: count, maxIterations: campaignRow.maxIterations, autoAccepted }
      });
      const result: AutonomousCampaignAdvanceResult = {
        campaignId,
        action: "iteration_limit_reached",
        error: iterationLimitError
      };
      if (autoAccepted) {
        result.autoAccepted = autoAccepted;
      }
      return result;
    }

    const started = await startCampaignIteration(client, campaignId);
    const summary = queuedIterationSummary(started);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "queued_next_iteration",
      nextActionSeconds,
      state: {
        previousIterationId: iterationRow.id,
        previousIterationStatus: iterationRow.status,
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        activeDocumentId: started.activeDocumentId,
        autoAccepted,
        summary
      },
      clearStateKeys: ["parserPatchGate"]
    });
    const result: AutonomousCampaignAdvanceResult = {
      campaignId,
      action: "queued_next_iteration",
      summary,
      nextActionSeconds
    };
    if (autoAccepted) {
      result.autoAccepted = autoAccepted;
    }
    return result;
  }

  await updateAutonomousCheckpoint(client, campaignId, {
    action: "unknown_iteration_state",
    nextActionSeconds,
    error: `Current iteration is ${iterationRow.status}.`
  });
  return {
    campaignId,
    action: "unknown_iteration_state",
    nextActionSeconds,
    error: `Current iteration is ${iterationRow.status}.`
  };
}

export async function advanceAutonomousCampaignsOnce(limit = 5): Promise<AutonomousCampaignAdvanceResult[]> {
  const runtimeSettings = await loadRuntimeSettings(pool);
  const pauseResult = automationPauseAdvanceResult(runtimeSettings);
  if (pauseResult) {
    return [pauseResult];
  }

  const safeLimit = Math.max(1, Math.min(25, Math.trunc(limit)));
  const claimClient = await pool.connect();
  let campaignIds: string[] = [];
  try {
    await claimClient.query("BEGIN");
    const due = await claimClient.query<{ id: string }>(
      `
        WITH due AS (
          SELECT id
          FROM training_campaigns
          WHERE auto_run_enabled = true
            AND status NOT IN ('passed', 'cancelled')
            AND next_action_at <= now()
          ORDER BY next_action_at ASC, updated_at ASC
          LIMIT $1
          FOR UPDATE SKIP LOCKED
        )
        UPDATE training_campaigns c
        SET last_autonomous_run_at = now(),
            next_action_at = now() + (c.poll_interval_seconds * interval '1 second'),
            autonomous_error = NULL,
            updated_at = now()
        FROM due
        WHERE c.id = due.id
        RETURNING c.id::text AS id
      `,
      [safeLimit]
    );
    campaignIds = due.rows.map((row) => row.id);
    await claimClient.query("COMMIT");
  } catch (error) {
    await claimClient.query("ROLLBACK");
    throw error;
  } finally {
    claimClient.release();
  }

  const results: AutonomousCampaignAdvanceResult[] = [];
  for (const campaignId of campaignIds) {
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const result = await advanceAutonomousCampaign(client, campaignId);
      await client.query("COMMIT");
      results.push(result);
    } catch (error) {
      await client.query("ROLLBACK");
      const message = errorMessage(error);
      await pool.query(
        `
          UPDATE training_campaigns
          SET autonomous_error = $2,
              next_action_at = now() + (GREATEST(poll_interval_seconds, 60) * interval '1 second'),
              updated_at = now()
          WHERE id = $1
        `,
        [campaignId, message]
      );
      results.push({ campaignId, action: "error", error: message });
    } finally {
      client.release();
    }
  }

  return results;
}

export async function registerTrainingCampaignRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/training-campaigns", async (request) => {
    const QuerySchema = z.object({
      q: z.string().trim().max(200).optional(),
      status: z.enum(["all", "draft", "running", "passed", "failed", "blocked", "cancelled"]).default("all"),
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);
    const params: unknown[] = [];
    const where: string[] = [];
    if (query.status !== "all") {
      params.push(query.status);
      where.push(`c.status = $${params.length}`);
    }
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        c.id::text ILIKE $${params.length}
        OR c.name ILIKE $${params.length}
        OR c.status ILIKE $${params.length}
      )`);
    }
    const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
    const countParams = [...params];
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM training_campaigns c
        ${whereSql}
      `,
      countParams
    );
    params.push(query.limit);
    const limitParam = `$${params.length}`;
    params.push(query.offset);
    const offsetParam = `$${params.length}`;
    const result = await pool.query(
      `
        SELECT
          c.id::text,
          c.name,
          c.status,
          c.max_iterations AS "maxIterations",
          c.acceptance_criteria_json AS "acceptanceCriteria",
          c.current_iteration_id::text AS "currentIterationId",
          c.auto_run_enabled AS "autoRunEnabled",
          c.auto_accept_findings AS "autoAcceptFindings",
          c.poll_interval_seconds AS "pollIntervalSeconds",
          c.next_action_at AS "nextActionAt",
          c.last_autonomous_run_at AS "lastAutonomousRunAt",
          c.autonomous_error AS "autonomousError",
          c.autonomous_state_json AS "autonomousState",
          c.created_at AS "createdAt",
          c.updated_at AS "updatedAt",
          COUNT(cd.source_document_id)::int AS "documentCount"
        FROM training_campaigns c
        LEFT JOIN training_campaign_documents cd ON cd.campaign_id = c.id
        ${whereSql}
        GROUP BY c.id
        ORDER BY c.updated_at DESC
        LIMIT ${limitParam}
        OFFSET ${offsetParam}
      `,
      params
    );
    return {
      campaigns: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.post("/api/training-campaigns", async (request, reply) => {
    const body = CreateCampaignBodySchema.parse(request.body);
    const criteria = normalizeAcceptanceCriteria(body.acceptanceCriteria);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const documents = await client.query(
        "SELECT id::text FROM source_documents WHERE id = ANY($1::uuid[])",
        [body.sourceDocumentIds]
      );
      const foundIds = new Set(documents.rows.map((row) => String(row.id)));
      const missing = body.sourceDocumentIds.filter((id) => !foundIds.has(id));
      if (missing.length) {
        await client.query("ROLLBACK");
        return reply.code(400).send({ error: "One or more source documents do not exist.", missingSourceDocumentIds: missing });
      }

      const campaign = await client.query(
        `
          INSERT INTO training_campaigns (
            name,
            max_iterations,
            acceptance_criteria_json,
            auto_run_enabled,
            auto_accept_findings,
            poll_interval_seconds,
            next_action_at
          )
          VALUES ($1, $2, $3::jsonb, $4, $5, $6, now())
          RETURNING id::text
        `,
        [
          body.name,
          body.maxIterations,
          JSON.stringify(criteria),
          body.autoRunEnabled,
          body.autoAcceptFindings,
          body.pollIntervalSeconds
        ]
      );
      const campaignId = String(campaign.rows[0]?.id);
      for (const sourceDocumentId of body.sourceDocumentIds) {
        await client.query(
          "INSERT INTO training_campaign_documents (campaign_id, source_document_id) VALUES ($1, $2)",
          [campaignId, sourceDocumentId]
        );
      }
      const detail = await loadCampaignDetails(client, campaignId);
      await client.query("COMMIT");
      return reply.code(201).send({ campaign: detail });
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });

  app.post("/api/training-campaigns/advance-autonomous", async (request) => {
    const body = AdvanceAutonomousBodySchema.parse(request.body ?? {});
    const results = await advanceAutonomousCampaignsOnce(body.limit);
    return { results };
  });

  app.post("/api/training-campaigns/:id/start", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const result = await pool.query(
      `
        UPDATE training_campaigns
        SET status = 'running',
            auto_run_enabled = true,
            next_action_at = now(),
            autonomous_error = NULL,
            updated_at = now()
        WHERE id = $1
          AND status NOT IN ('passed', 'cancelled')
        RETURNING id::text
      `,
      [params.id]
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Training campaign not found or cannot be started." });
    }
    const detail = await loadCampaignDetails(pool, params.id);
    return { campaign: detail };
  });

  app.post("/api/training-campaigns/:id/pause", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const result = await pool.query(
      `
        UPDATE training_campaigns
        SET auto_run_enabled = false,
            autonomous_error = NULL,
            updated_at = now()
        WHERE id = $1
        RETURNING id::text
      `,
      [params.id]
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    const detail = await loadCampaignDetails(pool, params.id);
    return { campaign: detail };
  });

  app.post("/api/training-campaigns/:id/abort", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const body = AbortCampaignBodySchema.parse(request.body ?? {});
    const result = await pool.query(
      `
        UPDATE training_campaigns
        SET status = 'cancelled',
            auto_run_enabled = false,
            autonomous_error = $2,
            updated_at = now()
        WHERE id = $1
        RETURNING id::text
      `,
      [params.id, body.reason ?? "Campaign aborted."]
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    const detail = await loadCampaignDetails(pool, params.id);
    return { campaign: detail };
  });

  app.post("/api/training-campaigns/:id/autonomy", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const body = UpdateAutonomyBodySchema.parse(request.body);
    const updates: string[] = [];
    const values: unknown[] = [];
    if (body.autoRunEnabled !== undefined) {
      values.push(body.autoRunEnabled);
      updates.push(`auto_run_enabled = $${values.length}`);
    }
    if (body.autoAcceptFindings !== undefined) {
      values.push(body.autoAcceptFindings);
      updates.push(`auto_accept_findings = $${values.length}`);
    }
    if (body.pollIntervalSeconds !== undefined) {
      values.push(body.pollIntervalSeconds);
      updates.push(`poll_interval_seconds = $${values.length}`);
    }
    if (!updates.length) {
      return reply.code(400).send({ error: "Expected at least one autonomy setting." });
    }
    updates.push("next_action_at = now()", "autonomous_error = NULL", "updated_at = now()");
    values.push(params.id);
    const result = await pool.query(
      `
        UPDATE training_campaigns
        SET ${updates.join(", ")}
        WHERE id = $${values.length}
        RETURNING id::text
      `,
      values
    );
    if (!result.rowCount) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    const detail = await loadCampaignDetails(pool, params.id);
    return { campaign: detail };
  });

  app.post("/api/training-campaigns/:id/run-iteration", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const result = await startCampaignIteration(client, params.id);
      await client.query("COMMIT");
      return reply.code(201).send({ campaign: result.campaign });
    } catch (error) {
      await client.query("ROLLBACK");
      if (error instanceof CampaignActionError) {
        return reply.code(campaignActionStatusCode(error)).send({ error: error.message, ...error.details });
      }
      throw error;
    } finally {
      client.release();
    }
  });

  app.get("/api/training-campaigns/:id", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const detail = await loadCampaignDetails(pool, params.id);
    if (!detail) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    return { campaign: detail };
  });

  app.get("/api/training-campaigns/:id/activity", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const query = ActivityQuerySchema.parse(request.query);
    const exists = await pool.query("SELECT id FROM training_campaigns WHERE id = $1", [params.id]);
    if (!exists.rowCount) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    return { events: await loadCampaignActivity(pool, params.id, query) };
  });

  app.get("/api/training-campaigns/:id/history", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const exists = await pool.query("SELECT id FROM training_campaigns WHERE id = $1", [params.id]);
    if (!exists.rowCount) {
      return reply.code(404).send({ error: "Training campaign not found." });
    }
    return { history: await loadCampaignHistory(pool, params.id) };
  });

  app.post("/api/training-campaigns/:id/evaluate", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const exists = await client.query("SELECT id FROM training_campaigns WHERE id = $1", [params.id]);
      if (!exists.rowCount) {
        await client.query("ROLLBACK");
        return reply.code(404).send({ error: "Training campaign not found." });
      }
      const summary = await evaluateCurrentIteration(client, params.id);
      const iterationStatus = String(summary.iterationStatus ?? "processing");
      await updateAutonomousCheckpoint(client, params.id, {
        action: `evaluated_${iterationStatus}`,
        state: { summary },
        clearStateKeys: ["parserPatchGate"]
      });
      const detail = await loadCampaignDetails(client, params.id);
      await client.query("COMMIT");
      return { campaign: detail, summary };
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
  });
}
