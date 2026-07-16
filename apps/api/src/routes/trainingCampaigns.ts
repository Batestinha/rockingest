import type { FastifyInstance } from "fastify";
import type pg from "pg";
import { z } from "zod";
import { automationPauseReason, type HostPressure } from "../automationSafety.js";
import { pool } from "../db.js";
import { loadRuntimeSettings, type RuntimeSettings } from "../runtimeSettings.js";
import { refreshParserGapClusters } from "./parserGaps.js";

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

const AdvanceAutonomousBodySchema = z.object({
  limit: z.coerce.number().int().positive().max(25).default(5)
});

const criticalFindingTypes = ["missing_candidate", "wrong_candidate", "normalization_error", "citation_error"];
const routeEntityTypes = ["sport_route", "boulder_problem", "multipitch_route", "pitch"];
const routeEntityTypeSet = new Set(routeEntityTypes);
const activeIterationStatuses = ["queued", "processing"];
const autonomousFeedbackComponents = ["route_parser", "normalizer"];
const unsafeAutonomousEvidencePattern = /\b(access|hazard|danger|rockfall|loose|closed|restricted|private|ban|banned|perigo|queda|privad|interdito|proibido)\b/i;

type QueryClient = Pick<pg.Pool | pg.PoolClient, "query">;

class CampaignActionError extends Error {
  constructor(
    public readonly code: "not_found" | "active_iteration" | "max_iterations",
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
  queuedRuns: number;
  reusedActiveRuns: number;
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

export interface DocumentAcceptanceInput {
  pagesTotal: number;
  pagesReviewed: number;
  reviewFailures: number;
  reviewPassFailures: number;
  highFindings: number;
  mediumCriticalFindings: number;
  totalCandidateCount: number;
  duplicateCandidateCount: number;
  routeTablePagesWithoutRoutes: number;
  qualityFailureCount: number;
  suspectCandidateCount: number;
}

export interface DocumentAcceptanceResult {
  passed: boolean;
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
  if (duplicateCandidateRate > criteria.maxDuplicateCandidateRate) {
    blockers.push(`duplicate candidate rate ${duplicateCandidateRate.toFixed(3)} exceeds ${criteria.maxDuplicateCandidateRate}`);
  }
  if (criteria.requireRouteCandidatesOnRouteTablePages && input.routeTablePagesWithoutRoutes > 0) {
    blockers.push(`${input.routeTablePagesWithoutRoutes} route-table page(s) with no route candidates`);
  }
  if (input.qualityFailureCount > criteria.maxQualityFailures) {
    blockers.push(`${input.qualityFailureCount} deterministic quality gate failure(s)`);
  }
  if (suspectCandidateRate > criteria.maxSuspectCandidateRate) {
    blockers.push(`suspect candidate rate ${suspectCandidateRate.toFixed(3)} exceeds ${criteria.maxSuspectCandidateRate}`);
  }

  return {
    passed: blockers.length === 0,
    duplicateCandidateRate,
    suspectCandidateRate,
    blockers
  };
}

async function queueIngestionRun(client: QueryClient, documentId: string, llmProvider: string): Promise<IngestionRunRow> {
  const run = await client.query(
    `
      INSERT INTO ingestion_runs (source_document_id, status, parser_plan)
      VALUES ($1, 'queued', $2)
      RETURNING id::text, status, created_at AS "createdAt"
    `,
    [
      documentId,
      {
        strategy: "auto",
        candidates: ["docling", "pdfplumber", "ocrmypdf", "tesseract", "paddleocr"],
        llmProvider
      }
    ]
  );
  const row = run.rows[0];
  if (!row) {
    throw new Error("Could not queue ingestion run.");
  }
  return row as IngestionRunRow;
}

async function startCampaignIteration(
  client: QueryClient,
  campaignId: string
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

  const runtimeSettings = await loadRuntimeSettings(client);
  const docs = await client.query<{ id: string }>(
    "SELECT source_document_id::text AS id FROM training_campaign_documents WHERE campaign_id = $1 ORDER BY created_at ASC",
    [campaignId]
  );
  let queuedRuns = 0;
  let reusedActiveRuns = 0;

  for (const doc of docs.rows) {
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
    const run = existingRun ?? await queueIngestionRun(client, documentId, runtimeSettings.llm.provider);
    if (existingRun) {
      reusedActiveRuns += 1;
    } else {
      queuedRuns += 1;
    }
    const status = String(run.status) === "processing" ? "processing" : "queued";
    await client.query("UPDATE source_documents SET status = $2, updated_at = now() WHERE id = $1", [documentId, status]);
    await client.query(
      `
        UPDATE training_campaign_documents
        SET status = $3,
            latest_ingestion_run_id = $4,
            updated_at = now()
        WHERE campaign_id = $1 AND source_document_id = $2
      `,
      [campaignId, documentId, status, run.id]
    );
    await upsertMetric(client, campaignId, iterationId, documentId, String(run.id), status, {
      passed: false,
      blockers: [`ingestion run ${status}`]
    });
  }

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
    documentCount: docs.rows.length,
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
        m.total_candidate_count AS "totalCandidateCount",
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

  return { ...row, documents: documents.rows, iterations: iterations.rows, metrics: metrics.rows };
}

async function collectCompletedRunMetrics(
  client: QueryClient,
  documentId: string,
  ingestionRunId: string,
  criteria: CampaignAcceptanceCriteria
): Promise<Record<string, unknown>> {
  const pages = await client.query(
    "SELECT COUNT(*)::int AS count FROM source_pages WHERE source_document_id = $1",
    [documentId]
  );
  const reviews = await client.query(
    `
      SELECT
        COUNT(DISTINCT source_page_id) FILTER (WHERE status IN ('pending', 'reviewed'))::int AS "pagesReviewed",
        COUNT(*) FILTER (WHERE status = 'failed')::int AS "reviewFailures",
        COUNT(DISTINCT source_page_id) FILTER (
          WHERE status IN ('pending', 'reviewed')
            AND (
              COALESCE(summary_json->>'passRecommendation', 'pass_with_manual_review') <> 'pass'
              OR COALESCE(summary_json #>> '{checklist,checkedEveryCandidate}', 'false') <> 'true'
              OR CASE
                WHEN COALESCE(summary_json #>> '{candidateAudit,suspectCandidateCount}', '0') ~ '^[0-9]+$'
                THEN (summary_json #>> '{candidateAudit,suspectCandidateCount}')::int
                ELSE 0
              END > 0
              OR CASE
                WHEN COALESCE(summary_json #>> '{candidateAudit,rejectedCandidateCount}', '0') ~ '^[0-9]+$'
                THEN (summary_json #>> '{candidateAudit,rejectedCandidateCount}')::int
                ELSE 0
              END > 0
              OR jsonb_array_length(COALESCE(summary_json->'mustReviewCandidateIds', '[]'::jsonb)) > 0
            )
        )::int AS "reviewPassFailures"
      FROM llm_runtime_reviews
      WHERE ingestion_run_id = $1
    `,
    [ingestionRunId]
  );
  const findings = await client.query(
    `
      SELECT
        COUNT(*) FILTER (WHERE f.severity = 'high' AND f.status <> 'rejected')::int AS "highFindings",
        COUNT(*) FILTER (
          WHERE f.severity = 'medium'
            AND f.finding_type = ANY($2)
            AND f.status <> 'rejected'
        )::int AS "mediumCriticalFindings"
      FROM llm_runtime_review_findings f
      JOIN llm_runtime_reviews r ON r.id = f.review_id
      WHERE r.ingestion_run_id = $1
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
          AND text_content ~* '(nome\\s+grau|emon.*uarg|cotação|cotacao|n[ºo._ ]*da[ _]*via|sector\\s+[0-9]+|setor\\s+[0-9]+|tecto do cavalo)'
      )
      SELECT COUNT(*)::int AS count
      FROM route_table_pages p
      WHERE NOT EXISTS (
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

  const input: DocumentAcceptanceInput = {
    pagesTotal: Number(pages.rows[0]?.count ?? 0),
    pagesReviewed: Number(reviews.rows[0]?.pagesReviewed ?? 0),
    reviewFailures: Number(reviews.rows[0]?.reviewFailures ?? 0),
    reviewPassFailures: Number(reviews.rows[0]?.reviewPassFailures ?? 0),
    highFindings: Number(findings.rows[0]?.highFindings ?? 0),
    mediumCriticalFindings: Number(findings.rows[0]?.mediumCriticalFindings ?? 0),
    totalCandidateCount: Number(candidates.rows[0]?.totalCandidateCount ?? 0),
    duplicateCandidateCount: Number(duplicates.rows[0]?.count ?? 0),
    routeTablePagesWithoutRoutes: Number(emptyRouteTables.rows[0]?.count ?? 0),
    qualityFailureCount,
    suspectCandidateCount: suspectCandidateIds.size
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
        r.status AS "runStatus"
      FROM training_campaign_documents cd
      LEFT JOIN ingestion_runs r ON r.id = cd.latest_ingestion_run_id
      WHERE cd.campaign_id = $1
      ORDER BY cd.created_at ASC
    `,
    [campaignId]
  );

  const summary = {
    documentCount: docs.rows.length,
    passedDocuments: 0,
    failedDocuments: 0,
    processingDocuments: 0,
    blockedDocuments: 0,
    blockers: [] as string[],
    iterationStatus: "processing",
    campaignStatus: "running"
  };

  for (const doc of docs.rows) {
    const documentId = String(doc.sourceDocumentId);
    const runId = doc.latestIngestionRunId ? String(doc.latestIngestionRunId) : null;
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
    const status = metrics.passed ? "passed" : "failed";
    if (metrics.passed) {
      summary.passedDocuments += 1;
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
    : summary.blockedDocuments > 0
    ? "blocked"
    : summary.failedDocuments > 0
    ? "failed"
    : "passed";
  const campaignStatus = iterationStatus === "passed" ? "passed" : iterationStatus === "blocked" ? "blocked" : "running";
  summary.iterationStatus = iterationStatus;
  summary.campaignStatus = campaignStatus;

  await client.query(
    `
      UPDATE training_campaign_iterations
      SET status = $2,
          completed_at = CASE WHEN $2 IN ('passed', 'failed', 'blocked') THEN now() ELSE completed_at END,
          summary_json = $3::jsonb,
          updated_at = now()
      WHERE id = $1
    `,
    [campaignRow.currentIterationId, iterationStatus, JSON.stringify(summary)]
  );
  await client.query(
    "UPDATE training_campaigns SET status = $2, updated_at = now() WHERE id = $1",
    [campaignId, campaignStatus]
  );
  if (iterationStatus === "failed" || iterationStatus === "blocked") {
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
          autonomous_state_json = autonomous_state_json || $4::jsonb,
          updated_at = now()
      WHERE id = $1
    `,
    [campaignId, input.nextActionSeconds ?? null, input.error ?? null, JSON.stringify(state)]
  );
}

async function iterationCount(client: QueryClient, campaignId: string): Promise<number> {
  const result = await client.query<{ count: number }>(
    "SELECT COUNT(*)::int AS count FROM training_campaign_iterations WHERE campaign_id = $1",
    [campaignId]
  );
  return Number(result.rows[0]?.count ?? 0);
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
    const started = await startCampaignIteration(client, campaignId);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "queued_iteration",
      nextActionSeconds,
      state: {
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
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
    const started = await startCampaignIteration(client, campaignId);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "recovered_missing_iteration",
      nextActionSeconds,
      state: { iterationId: started.iterationId, iterationNumber: started.iterationNumber }
    });
    return { campaignId, action: "recovered_missing_iteration", nextActionSeconds };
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
      state: { summary, autoAccepted }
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
    await updateAutonomousCheckpoint(client, campaignId, { action: "passed" });
    return { campaignId, action: "passed" };
  }

  if (["failed", "blocked"].includes(iterationRow.status)) {
    const autoAccepted = campaignRow.autoAcceptFindings
      ? await autoAcceptEligibleCampaignEvidence(client, campaignId)
      : undefined;
    const count = await iterationCount(client, campaignId);
    if (count >= Number(campaignRow.maxIterations)) {
      const quotaError = "Campaign reached maxIterations quota.";
      await client.query(
        `
          UPDATE training_campaigns
          SET status = 'blocked',
              auto_run_enabled = false,
              autonomous_error = $2,
              updated_at = now()
          WHERE id = $1
        `,
        [campaignId, quotaError]
      );
      await updateAutonomousCheckpoint(client, campaignId, {
        action: "quota_exhausted",
        error: quotaError,
        state: { iterationCount: count, maxIterations: campaignRow.maxIterations, autoAccepted }
      });
      const result: AutonomousCampaignAdvanceResult = { campaignId, action: "quota_exhausted", error: quotaError };
      if (autoAccepted) {
        result.autoAccepted = autoAccepted;
      }
      return result;
    }

    const started = await startCampaignIteration(client, campaignId);
    await updateAutonomousCheckpoint(client, campaignId, {
      action: "queued_next_iteration",
      nextActionSeconds,
      state: {
        previousIterationId: iterationRow.id,
        previousIterationStatus: iterationRow.status,
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        autoAccepted
      }
    });
    const result: AutonomousCampaignAdvanceResult = {
      campaignId,
      action: "queued_next_iteration",
      summary: {
        iterationId: started.iterationId,
        iterationNumber: started.iterationNumber,
        documentCount: started.documentCount,
        queuedRuns: started.queuedRuns,
        reusedActiveRuns: started.reusedActiveRuns
      },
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
  app.get("/api/training-campaigns", async () => {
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
        GROUP BY c.id
        ORDER BY c.updated_at DESC
      `
    );
    return { campaigns: result.rows };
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
        state: { summary }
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
