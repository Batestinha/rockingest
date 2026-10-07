import { z } from "zod";
import {
  defaultAcceptanceCriteria,
  normalizeAcceptanceCriteria,
  type CampaignAcceptanceCriteria
} from "./routes/trainingCampaigns.js";
import type { QueryClient } from "./reviewers.js";

const CodexRiskClassSchema = z.enum(["low", "medium", "high"]);

export const CodexAcceptanceCriteriaProposalSchema = z.object({
  campaignId: z.string().uuid(),
  proposedCriteria: z.record(z.string(), z.unknown()),
  rationale: z.string().min(1).max(4000),
  riskClass: CodexRiskClassSchema.default("medium"),
  requiresHuman: z.boolean().default(false),
  confidence: z.number().min(0).max(1).optional()
});

export const CodexAcceptanceCriteriaImportSchema = z.object({
  schemaVersion: z.literal("codex-acceptance-criteria-proposals-v1").default("codex-acceptance-criteria-proposals-v1"),
  proposedBy: z.string().min(1).default("codex-local"),
  proposals: z.array(CodexAcceptanceCriteriaProposalSchema).max(100)
});

export const CodexAcceptanceCriteriaContextQuerySchema = z.object({
  campaignId: z.string().uuid().optional(),
  limit: z.coerce.number().int().positive().max(100).default(25)
});

export type CodexAcceptanceCriteriaProposal = z.infer<typeof CodexAcceptanceCriteriaProposalSchema>;
export type CodexAcceptanceCriteriaImport = z.infer<typeof CodexAcceptanceCriteriaImportSchema>;

export interface DbClient extends QueryClient {
  release: () => void;
}

export interface DbPool {
  connect: () => Promise<DbClient>;
}

export interface CodexAcceptanceCriteriaEvaluation {
  allowed: boolean;
  blockReasons: string[];
  normalizedCriteria: CampaignAcceptanceCriteria;
}

export interface CodexAcceptanceCriteriaImportResult {
  schemaVersion: "codex-acceptance-criteria-result-v1";
  importedAt: string;
  results: Array<{
    campaignId: string;
    status: "applied" | "blocked" | "failed";
    proposalId?: string;
    blockReasons: string[];
    error?: string;
  }>;
}

const MIN_CODEX_CRITERIA_CONFIDENCE = 0;

const integerThresholdFields = [
  "maxReviewFailures",
  "maxHighFindings",
  "maxMediumCriticalFindings",
  "maxQualityFailures"
] as const;

const rateThresholdFields = [
  "maxDuplicateCandidateRate"
] as const;

const boundedRelaxationFields = {
  maxReviewPassFailures: 25,
  maxSuspectCandidateRate: 0.35
} as const;

const booleanMustStayTrueFields = [
  "requireAllPagesReviewed",
  "requireRouteCandidatesOnRouteTablePages"
] as const;

function criteriaSafetyPolicy(): Record<string, unknown> {
  return {
    minCodexConfidence: MIN_CODEX_CRITERIA_CONFIDENCE,
    allowedChanges: [
      "lower numeric thresholds",
      "raise maxReviewPassFailures only for source-trusted manual-review recommendations",
      "raise maxSuspectCandidateRate only for source-authored placeholders or manually reviewed non-parser-suspect warnings",
      "keep boolean review requirements true",
      "make route-table candidate requirements stricter or unchanged"
    ],
    blockedChanges: [
      "disabling all-page review",
      "allowing unresolved runtime findings or must-review candidate references",
      "allowing more failed runtime reviews or high/medium-critical findings",
      "raising duplicate tolerances",
      "raising suspect-candidate tolerance above the bounded policy limit",
      "disabling route candidates on detected route-table pages"
    ],
    defaults: defaultAcceptanceCriteria
  };
}

export function evaluateCodexAcceptanceCriteriaProposal(input: {
  currentCriteria: CampaignAcceptanceCriteria;
  proposal: CodexAcceptanceCriteriaProposal;
}): CodexAcceptanceCriteriaEvaluation {
  const normalizedCriteria = normalizeAcceptanceCriteria(input.proposal.proposedCriteria);
  const blockReasons: string[] = [];

  for (const field of integerThresholdFields) {
    if (normalizedCriteria[field] > input.currentCriteria[field]) {
      blockReasons.push(`${field} cannot increase from ${input.currentCriteria[field]} to ${normalizedCriteria[field]}.`);
    }
  }
  for (const field of rateThresholdFields) {
    if (normalizedCriteria[field] > input.currentCriteria[field]) {
      blockReasons.push(`${field} cannot increase from ${input.currentCriteria[field]} to ${normalizedCriteria[field]}.`);
    }
  }
  if (normalizedCriteria.maxReviewPassFailures > boundedRelaxationFields.maxReviewPassFailures) {
    blockReasons.push(
      `maxReviewPassFailures cannot exceed ${boundedRelaxationFields.maxReviewPassFailures}.`
    );
  }
  if (normalizedCriteria.maxSuspectCandidateRate > boundedRelaxationFields.maxSuspectCandidateRate) {
    blockReasons.push(
      `maxSuspectCandidateRate cannot exceed ${boundedRelaxationFields.maxSuspectCandidateRate}.`
    );
  }
  for (const field of booleanMustStayTrueFields) {
    if (input.currentCriteria[field] && !normalizedCriteria[field]) {
      blockReasons.push(`${field} cannot be disabled by Codex.`);
    }
  }

  return {
    allowed: blockReasons.length === 0,
    blockReasons,
    normalizedCriteria
  };
}

export async function exportCodexAcceptanceCriteriaContexts(
  client: QueryClient,
  input: unknown = {}
): Promise<Record<string, unknown>> {
  const query = CodexAcceptanceCriteriaContextQuerySchema.parse(input);
  const params: unknown[] = [];
  const where: string[] = [];
  if (query.campaignId) {
    params.push(query.campaignId);
    where.push(`c.id = $${params.length}`);
  }
  params.push(query.limit);

  const campaigns = await client.query(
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
        c.autonomous_state_json AS "autonomousState",
        c.autonomous_error AS "autonomousError",
        i.iteration_number AS "currentIterationNumber",
        i.status AS "currentIterationStatus",
        i.summary_json AS "currentIterationSummary",
        COALESCE((
          SELECT json_agg(
            json_build_object(
              'sourceDocumentId', m.source_document_id::text,
              'ingestionRunId', m.ingestion_run_id::text,
              'status', m.status,
              'passed', m.passed,
              'pagesTotal', m.pages_total,
              'pagesReviewed', m.pages_reviewed,
              'reviewFailures', m.review_failures,
              'highFindings', m.high_findings,
              'mediumCriticalFindings', m.medium_critical_findings,
              'totalCandidateCount', m.total_candidate_count,
              'routeCandidateCount', m.route_candidate_count,
              'duplicateCandidateCount', m.duplicate_candidate_count,
              'routeTablePagesWithoutRoutes', m.route_table_pages_without_routes,
              'metrics', m.metrics_json
            )
            ORDER BY m.updated_at DESC
          )
          FROM training_campaign_metrics m
          WHERE m.campaign_id = c.id
            AND (c.current_iteration_id IS NULL OR m.iteration_id = c.current_iteration_id)
        ), '[]'::json) AS metrics
      FROM training_campaigns c
      LEFT JOIN training_campaign_iterations i ON i.id = c.current_iteration_id
      ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      ORDER BY c.updated_at DESC
      LIMIT $${params.length}
    `,
    params
  );

  return {
    schemaVersion: "codex-acceptance-criteria-contexts-v1",
    generatedAt: new Date().toISOString(),
    instructions: [
      "Return JSON with schemaVersion codex-acceptance-criteria-proposals-v1.",
      "Propose criteria changes only when the current metrics show the parser claims are source-trusted but the campaign is blocked by policy thresholds.",
      "Return an empty proposals array when no safe criteria change is appropriate.",
      "Do not disable all-page review or route-table route requirements.",
      "Do not raise tolerated review failures, unresolved runtime findings, must-review candidate references, high findings, medium critical findings, quality failures, or duplicate rate.",
      "You may raise maxReviewPassFailures for source-trusted pass_with_manual_review pages, and maxSuspectCandidateRate for source-authored placeholders or non-parser-suspect warnings, within the safety policy bounds."
    ].join(" "),
    safetyPolicy: criteriaSafetyPolicy(),
    proposalSchema: {
      schemaVersion: "codex-acceptance-criteria-proposals-v1",
      proposals: [
        {
          campaignId: "campaign uuid",
          proposedCriteria: defaultAcceptanceCriteria,
          rationale: "short source-grounded reason",
          riskClass: "low | medium | high",
          requiresHuman: false,
          confidence: "0..1 optional"
        }
      ]
    },
    campaigns: campaigns.rows.map((row) => ({
      ...row,
      acceptanceCriteria: normalizeAcceptanceCriteria(row.acceptanceCriteria)
    }))
  };
}

async function insertProposal(input: {
  client: QueryClient;
  campaignId: string;
  status: "applied" | "blocked";
  proposedBy: string;
  rationale: string;
  currentCriteria: CampaignAcceptanceCriteria;
  proposedCriteria: unknown;
  normalizedCriteria: CampaignAcceptanceCriteria;
  blockReasons: string[];
}): Promise<string> {
  const result = await input.client.query(
    `
      INSERT INTO codex_acceptance_criteria_proposals (
        campaign_id,
        status,
        proposed_by,
        rationale,
        current_criteria_json,
        proposed_criteria_json,
        normalized_criteria_json,
        safety_report_json,
        applied_at
      )
      VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7::jsonb, $8::jsonb, CASE WHEN $2 = 'applied' THEN now() ELSE NULL END)
      RETURNING id::text
    `,
    [
      input.campaignId,
      input.status,
      input.proposedBy,
      input.rationale,
      JSON.stringify(input.currentCriteria),
      JSON.stringify(input.proposedCriteria),
      JSON.stringify(input.normalizedCriteria),
      JSON.stringify({ blockReasons: input.blockReasons, safetyPolicy: criteriaSafetyPolicy() })
    ]
  );
  const proposalId = result.rows[0]?.id;
  if (typeof proposalId !== "string") {
    throw new Error("Codex acceptance-criteria proposal insert did not return an id.");
  }
  return proposalId;
}

export async function applyCodexAcceptanceCriteriaProposalInTransaction(input: {
  client: QueryClient;
  proposedBy: string;
  proposal: CodexAcceptanceCriteriaProposal;
}): Promise<{
  campaignId: string;
  status: "applied" | "blocked";
  proposalId: string;
  blockReasons: string[];
}> {
  const campaign = await input.client.query(
    `
      SELECT id::text, acceptance_criteria_json AS "acceptanceCriteria"
      FROM training_campaigns
      WHERE id = $1
      FOR UPDATE
    `,
    [input.proposal.campaignId]
  );
  const row = campaign.rows[0];
  if (!row) {
    throw new Error("Training campaign not found.");
  }

  const currentCriteria = normalizeAcceptanceCriteria(row.acceptanceCriteria);
  const evaluation = evaluateCodexAcceptanceCriteriaProposal({
    currentCriteria,
    proposal: input.proposal
  });
  const status = evaluation.allowed ? "applied" : "blocked";
  const proposalId = await insertProposal({
    client: input.client,
    campaignId: input.proposal.campaignId,
    status,
    proposedBy: input.proposedBy,
    rationale: input.proposal.rationale,
    currentCriteria,
    proposedCriteria: input.proposal.proposedCriteria,
    normalizedCriteria: evaluation.normalizedCriteria,
    blockReasons: evaluation.blockReasons
  });

  if (evaluation.allowed) {
    await input.client.query(
      `
        UPDATE training_campaigns
        SET acceptance_criteria_json = $2::jsonb,
            updated_at = now()
        WHERE id = $1
      `,
      [input.proposal.campaignId, JSON.stringify(evaluation.normalizedCriteria)]
    );
  }

  return {
    campaignId: input.proposal.campaignId,
    status,
    proposalId,
    blockReasons: evaluation.blockReasons
  };
}

export async function applyCodexAcceptanceCriteriaImport(
  db: DbPool,
  input: unknown
): Promise<CodexAcceptanceCriteriaImportResult> {
  const parsed = CodexAcceptanceCriteriaImportSchema.parse(input);
  const results: CodexAcceptanceCriteriaImportResult["results"] = [];

  for (const proposal of parsed.proposals) {
    const client = await db.connect();
    try {
      await client.query("BEGIN");
      const result = await applyCodexAcceptanceCriteriaProposalInTransaction({
        client,
        proposedBy: parsed.proposedBy,
        proposal
      });
      await client.query("COMMIT");
      results.push(result);
    } catch (error) {
      await client.query("ROLLBACK").catch(() => undefined);
      results.push({
        campaignId: proposal.campaignId,
        status: "failed",
        blockReasons: [],
        error: error instanceof Error ? error.message : "Unknown Codex acceptance-criteria import error."
      });
    } finally {
      client.release();
    }
  }

  return {
    schemaVersion: "codex-acceptance-criteria-result-v1",
    importedAt: new Date().toISOString(),
    results
  };
}
