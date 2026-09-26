import type { FastifyInstance } from "fastify";
import type { QueryResult } from "pg";
import { z } from "zod";
import { pool } from "../db.js";

const ParserGapStatusSchema = z.enum([
  "collecting",
  "eligible",
  "patching",
  "blocked",
  "pr_opened",
  "merged",
  "rejected",
  "superseded"
]);
const ManualParserGapStatusSchema = z.enum(["collecting", "eligible", "merged", "rejected", "superseded"]);
const ParamsSchema = z.object({ id: z.string().uuid() });
const UpdateParserGapStatusBodySchema = z.object({ status: ManualParserGapStatusSchema });

type Queryable = {
  query<T extends Record<string, unknown> = Record<string, unknown>>(
    statement: string,
    values?: unknown[]
  ): Promise<QueryResult<T>>;
};

type Severity = "low" | "medium" | "high";
type EvidenceSourceKind = "runtime_review_finding" | "deterministic_feedback";

interface FindingEvidenceRow extends Record<string, unknown> {
  sourceKind: "runtime_review_finding";
  sourceId: string;
  reviewId: string;
  sourceDocumentId: string;
  sourcePageId: string | null;
  parserVersion: string;
  humanStatus: "accepted" | "rejected";
  severity: Severity;
  findingType: string;
  entityType: string | null;
  evidenceText: string;
  reason: string | null;
  currentValue: unknown;
  suggestedValue: unknown;
  createdAt: Date;
  updatedAt: Date;
}

interface FeedbackEvidenceRow extends Record<string, unknown> {
  sourceKind: "deterministic_feedback";
  sourceId: string;
  reviewId: string;
  sourceDocumentId: string;
  sourcePageId: string | null;
  parserVersion: string;
  humanStatus: "useful" | "ignored" | "implemented";
  severity: Severity;
  component: string;
  problem: string;
  suggestedRule: string;
  componentFixture?: Record<string, unknown> | null;
  findingType?: string | null;
  evidenceText: string | null;
  createdAt: Date;
  updatedAt: Date;
}

type EvidenceRow = FindingEvidenceRow | FeedbackEvidenceRow;

interface ParserGapEvidence {
  sourceKind: EvidenceSourceKind;
  sourceId: string;
  reviewId: string;
  sourceDocumentId: string;
  sourcePageId: string | null;
  parserVersion: string;
  component: string;
  gapKey: string;
  summary: string;
  humanStatus: string;
  severity: Severity;
  findingType?: string | null;
  entityType?: string | null;
  evidenceText?: string | null;
  problem?: string | null;
  suggestedRule?: string | null;
  currentValue?: unknown;
  suggestedValue?: unknown;
  createdAt: Date;
  updatedAt: Date;
}

interface ClusterStatsRow extends Record<string, unknown> {
  id: string;
  status: string;
  component: string;
  gapKey: string;
  acceptedCount: number;
  rejectedCount: number;
  sourceDocumentCount: number;
  findingCount: number;
  feedbackCount: number;
  severity: Severity;
  firstSeenAt: Date | null;
  lastSeenAt: Date | null;
}

export interface ClusterEligibility {
  eligible: boolean;
  acceptedThreshold: number;
  sourceDocumentThreshold: number;
  maxRejected: number;
  reasons: string[];
}

const acceptedStatuses = new Set(["accepted", "useful", "implemented"]);
const rejectedStatuses = new Set(["rejected", "ignored"]);
const routeParserEntityTypes = new Set(["sport_route", "boulder_problem", "multipitch_route", "pitch"]);
const manuallyLockedStatuses = new Set(["patching", "pr_opened"]);

export function canManuallySetParserGapStatus(input: {
  currentStatus: string;
  nextStatus: string;
}): { allowed: boolean; reason?: string } {
  if (!ManualParserGapStatusSchema.safeParse(input.nextStatus).success) {
    return { allowed: false, reason: `Status ${input.nextStatus} cannot be set manually.` };
  }
  if (manuallyLockedStatuses.has(input.currentStatus)) {
    return {
      allowed: false,
      reason: `Parser gap is ${input.currentStatus}; finish or cancel its patch run before changing status.`
    };
  }
  return { allowed: true };
}

export function normalizeGapText(value: string | null | undefined, maxLength = 90): string {
  const normalized = String(value ?? "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLength)
    .trim();
  return normalized || "unspecified";
}

function hasCitedMissingRouteFact(row: FindingEvidenceRow): boolean {
  if (row.findingType !== "missing_candidate" || !row.suggestedValue || typeof row.suggestedValue !== "object") return false;
  const fact = (row.suggestedValue as Record<string, unknown>).expectedFact;
  if (!fact || typeof fact !== "object") return false;
  const value = fact as Record<string, unknown>;
  return ["route", "boulder_problem", "sport_route", "multipitch_route"].includes(String(value.entityType))
    && typeof value.displayName === "string" && Boolean(value.displayName.trim())
    && typeof value.sourceText === "string" && Boolean(value.sourceText.trim())
    && value.sourcePageId === row.sourcePageId && value.extractionVersion === row.parserVersion;
}

function hasCitedRouteFieldFact(row: FindingEvidenceRow): boolean {
  if (row.findingType !== "normalization_error" || !row.suggestedValue || typeof row.suggestedValue !== "object") return false;
  const fact = (row.suggestedValue as Record<string, unknown>).expectedFact;
  if (!fact || typeof fact !== "object") return false;
  const value = fact as Record<string, unknown>;
  const sourceText = String(value.sourceText ?? "");
  const normalizedSource = sourceText.normalize("NFC").toLocaleLowerCase().replace(/\s+/g, " ");
  const supportedName = typeof value.displayName === "string" && Boolean(value.displayName.trim())
    && normalizedSource.includes(value.displayName.normalize("NFC").toLocaleLowerCase().replace(/\s+/g, " "));
  const supportedGrade = value.grade === undefined || (typeof value.grade === "string"
    && normalizedSource.includes(value.grade.normalize("NFC").toLocaleLowerCase().replace(/\s+/g, " ")));
  const supportedTextFields = ["description", "firstAscent"].some((key) =>
    typeof value[key] === "string" && Boolean(String(value[key]).trim())
    && normalizedSource.includes(String(value[key]).normalize("NFC").toLocaleLowerCase().replace(/\s+/g, " ")));
  const supportedExpo = Array.isArray(value.safetyWarnings)
    && value.safetyWarnings.length === 1 && value.safetyWarnings[0] === "EXPO"
    && /\bEXPO!?\b/i.test(sourceText);
  const supportedColumns = Array.isArray(value.sourceColumns) && value.sourceColumns.length > 0
    && value.sourceColumns.length <= 32 && value.sourceColumns.every((column, index) =>
      column && typeof column === "object"
      && (column as Record<string, unknown>).columnIndex === index
      && typeof (column as Record<string, unknown>).header === "string"
      && typeof (column as Record<string, unknown>).rawValue === "string");
  return routeParserEntityTypes.has(String(value.entityType))
    && supportedName && supportedGrade
    && typeof value.sourceText === "string" && Boolean(sourceText.trim())
    && value.sourcePageId === row.sourcePageId && value.extractionVersion === row.parserVersion
    && (supportedTextFields || supportedExpo || supportedColumns);
}

function hasCitedWrongRouteFact(row: FindingEvidenceRow): boolean {
  if (row.findingType !== "wrong_candidate" || !row.currentValue || typeof row.currentValue !== "object") return false;
  const fact = (row.currentValue as Record<string, unknown>).expectedFact;
  if (!fact || typeof fact !== "object") return false;
  const value = fact as Record<string, unknown>;
  const sourceText = String(value.sourceText ?? "");
  return routeParserEntityTypes.has(String(value.entityType))
    && typeof value.displayName === "string" && Boolean(value.displayName.trim())
    && sourceText.normalize("NFC").toLocaleLowerCase().includes(value.displayName.normalize("NFC").toLocaleLowerCase())
    && value.sourcePageId === row.sourcePageId && value.extractionVersion === row.parserVersion;
}

function componentForFinding(row: FindingEvidenceRow): string {
  const entityType = row.entityType ?? "";
  if (routeParserEntityTypes.has(entityType) || hasCitedMissingRouteFact(row) || hasCitedRouteFieldFact(row) || hasCitedWrongRouteFact(row)) {
    return "route_parser";
  }
  if (["approach", "parking", "access_note", "hazard_note"].includes(entityType)) {
    return "note_parser";
  }
  if (entityType === "topo_image") {
    return "topo_parser";
  }
  if (row.findingType === "normalization_error") {
    return "normalizer";
  }
  return "deterministic_parser";
}

function routeParserBucket(row: FindingEvidenceRow): { key: string; summary: string } | null {
  if (!routeParserEntityTypes.has(row.entityType ?? "") && !hasCitedMissingRouteFact(row) && !hasCitedRouteFieldFact(row) && !hasCitedWrongRouteFact(row)) {
    return null;
  }

  if (hasCitedMissingRouteFact(row)) {
    return {
      key: "route_table_candidate_detection",
      summary: "Source-grounded route rows should produce candidate rows."
    };
  }
  if (hasCitedRouteFieldFact(row)) {
    return {
      key: "route_field_integrity",
      summary: "Source-grounded route descriptions, first ascents, and safety warnings should be retained."
    };
  }
  if (hasCitedWrongRouteFact(row)) {
    return {
      key: "route_prose_false_positives",
      summary: "Narrative and access prose should not produce unsupported route candidates."
    };
  }

  const text = `${row.findingType} ${row.entityType ?? ""} ${row.reason ?? ""} ${row.evidenceText ?? ""}`.toLowerCase();

  if (row.findingType === "citation_error") {
    return {
      key: "citation_provenance",
      summary: "Route candidate citations should retain page and spatial provenance."
    };
  }
  if (/\b(fingerprint|accent|accented|diacritic|unicode|non-ascii)\b/.test(text)) {
    return {
      key: "fingerprint_diacritic_normalization",
      summary: "Route fingerprints should preserve stable diacritic-folded base characters."
    };
  }
  if (/\b(1ºl|2ºl|pitch|length|continuation|ordinal|blank label|blank number)\b/.test(text)) {
    return {
      key: "pitch_continuation_rows",
      summary: "Route table continuation and pitch rows should preserve parent-child structure."
    };
  }
  if (/\b(rotated|orientation|revers|vertical caption|caption|isolated fragments)\b/.test(text)) {
    return {
      key: "orientation_and_caption_rows",
      summary: "Route parser should use oriented text and rendered-page cues for route rows and captions."
    };
  }
  if (/\b(unknown|placeholder|unnamed|question mark|punctuation-only)\b/.test(text) || text.includes("?")) {
    return {
      key: "unknown_name_rows",
      summary: "Route table rows with unknown-name markers should stay explicit instead of being dropped or renamed."
    };
  }
  if (/\b(column|protections|protecc|cotacao|source-label|source label|numeric-only|terminal|blank cell|horizontally aligned)\b/.test(text)) {
    return {
      key: "table_column_alignment",
      summary: "Route table parsing should preserve column boundaries for labels, names, grades, and protection values."
    };
  }
  if (
    row.findingType === "missing_candidate"
    && /\b(table|row|numbered|name-grade|name and grade|rendered table|visible table|dropped|no candidates|empty)\b/.test(text)
  ) {
    return {
      key: "route_table_candidate_detection",
      summary: "Route table rows with labels, names, grades, or project status should produce candidate rows."
    };
  }
  if (/\b(grade|proj|font|french|roman|slash|uncertainty|suffix|bare integer)\b/.test(text)) {
    return {
      key: "grade_token_normalization",
      summary: "Route grade parsing should preserve project markers, suffixes, and ambiguous grade tokens safely."
    };
  }
  if (/\b(table|row|numbered|name-grade|name and grade|rendered table|visible table|dropped|no candidates|empty)\b/.test(text)) {
    return {
      key: "route_table_candidate_detection",
      summary: "Route table rows with labels, names, grades, or project status should produce candidate rows."
    };
  }

  return null;
}

function entityTypeForFeedback(row: FeedbackEvidenceRow): string | null {
  if (row.component !== "route_parser") {
    return null;
  }
  const text = `${row.problem} ${row.suggestedRule} ${row.evidenceText ?? ""}`;
  if (/\b(route|rendered table row|route table|cotação|cotacao|prote[cç][oõ]es|n[ºo._ ]*da[ _]*via|grade)\b/i.test(text)) {
    return "sport_route";
  }
  return null;
}

export function buildParserGapEvidence(row: EvidenceRow): ParserGapEvidence {
  if (row.sourceKind === "runtime_review_finding") {
    const component = componentForFinding(row);
    const entityType = row.entityType ?? "unknown";
    const normalizedReason = normalizeGapText(row.reason ?? row.evidenceText);
    const bucket = component === "route_parser" ? routeParserBucket(row) : null;
    const gapKey = bucket
      ? ["finding", component, bucket.key].join(":")
      : ["finding", component, row.findingType, entityType, normalizedReason].join(":");
    const summary = bucket?.summary
      ?? `${row.findingType}${row.entityType ? ` / ${row.entityType}` : ""}: ${row.reason ?? row.evidenceText}`.slice(0, 240);
    return {
      sourceKind: row.sourceKind,
      sourceId: row.sourceId,
      reviewId: row.reviewId,
      sourceDocumentId: row.sourceDocumentId,
      sourcePageId: row.sourcePageId,
      parserVersion: row.parserVersion,
      component,
      gapKey,
      summary,
      humanStatus: row.humanStatus,
      severity: row.severity,
      findingType: row.findingType,
      entityType: row.entityType,
      evidenceText: row.evidenceText,
      currentValue: row.currentValue,
      suggestedValue: row.suggestedValue,
      createdAt: row.createdAt,
      updatedAt: row.updatedAt
    };
  }

  const normalizedProblem = normalizeGapText(row.problem);
  const normalizedRule = normalizeGapText(row.suggestedRule);
  const entityType = entityTypeForFeedback(row);
  return {
    sourceKind: row.sourceKind,
    sourceId: row.sourceId,
    reviewId: row.reviewId,
    sourceDocumentId: row.sourceDocumentId,
    sourcePageId: row.sourcePageId,
    parserVersion: row.parserVersion,
    component: row.component,
    gapKey: ["feedback", row.component, normalizedProblem, normalizedRule].join(":"),
    summary: `${row.problem}: ${row.suggestedRule}`.slice(0, 240),
    humanStatus: row.humanStatus,
    severity: row.severity,
    entityType,
    evidenceText: row.evidenceText,
    problem: row.problem,
    suggestedRule: row.suggestedRule,
    findingType: row.findingType ?? null,
    suggestedValue: row.componentFixture ? { componentFixture: row.componentFixture } : undefined,
    createdAt: row.createdAt,
    updatedAt: row.updatedAt
  };
}

export function jsonbParameter(value: unknown): string | null {
  return value === undefined || value === null ? null : JSON.stringify(value);
}

export function evaluateClusterEligibility(input: {
  component: string;
  gapKey?: string;
  acceptedCount: number;
  rejectedCount: number;
  sourceDocumentCount: number;
}): ClusterEligibility {
  const isRouteParser = input.component === "route_parser";
  const isRouteTableCandidateDetection = isRouteParser && String(input.gapKey ?? "").includes("route_table_candidate_detection");
  const isCodexCandidateFeedback = String(input.gapKey ?? "").startsWith("feedback:")
    && String(input.gapKey ?? "").includes("codex");
  const isNormalizer = input.component === "normalizer" || input.component.includes("normalization");
  const acceptedThreshold = isCodexCandidateFeedback ? 1 : isRouteTableCandidateDetection ? 6 : isRouteParser ? 12 : isNormalizer ? 5 : 8;
  const sourceDocumentThreshold = isCodexCandidateFeedback || isRouteTableCandidateDetection ? 1 : isNormalizer ? 2 : 3;
  const maxRejected = 1;
  const reasons: string[] = [];

  if (input.acceptedCount < acceptedThreshold) {
    reasons.push(`${acceptedThreshold - input.acceptedCount} more accepted examples required`);
  }
  if (input.sourceDocumentCount < sourceDocumentThreshold) {
    reasons.push(`${sourceDocumentThreshold - input.sourceDocumentCount} more source document(s) required`);
  }
  if (input.rejectedCount > maxRejected) {
    reasons.push(`${input.rejectedCount - maxRejected} too many rejected or ignored examples`);
  }

  return {
    eligible: reasons.length === 0,
    acceptedThreshold,
    sourceDocumentThreshold,
    maxRejected,
    reasons
  };
}

async function loadEvidenceRows(client: Queryable): Promise<EvidenceRow[]> {
  const findings = await client.query<FindingEvidenceRow>(
    `
      SELECT
        'runtime_review_finding' AS "sourceKind",
        f.id::text AS "sourceId",
        r.id::text AS "reviewId",
        r.source_document_id::text AS "sourceDocumentId",
        r.source_page_id::text AS "sourcePageId",
        r.deterministic_parser_version AS "parserVersion",
        f.status AS "humanStatus",
        f.severity,
        f.finding_type AS "findingType",
        f.entity_type AS "entityType",
        f.evidence_text AS "evidenceText",
        f.reason,
        f.current_value_json AS "currentValue",
        f.suggested_value_json AS "suggestedValue",
        f.created_at AS "createdAt",
        f.updated_at AS "updatedAt"
      FROM llm_runtime_review_findings f
      JOIN llm_runtime_reviews r ON r.id = f.review_id
      WHERE f.status IN ('accepted', 'rejected')
        AND r.status <> 'failed'
    `
  );

  const feedback = await client.query<FeedbackEvidenceRow>(
    `
      SELECT
        'deterministic_feedback' AS "sourceKind",
        d.id::text AS "sourceId",
        r.id::text AS "reviewId",
        r.source_document_id::text AS "sourceDocumentId",
        r.source_page_id::text AS "sourcePageId",
        r.deterministic_parser_version AS "parserVersion",
        d.status AS "humanStatus",
        d.severity,
        d.component,
        d.problem,
        d.suggested_rule AS "suggestedRule",
        example.payload->'componentFixture' AS "componentFixture",
        example.payload->>'findingType' AS "findingType",
        d.evidence_text AS "evidenceText",
        d.created_at AS "createdAt",
        d.updated_at AS "updatedAt"
      FROM deterministic_feedback_items d
      JOIN llm_runtime_reviews r ON r.id = d.review_id
      LEFT JOIN LATERAL (
        SELECT a.payload FROM extraction_artifacts a
        WHERE a.source_page_id=r.source_page_id AND a.ingestion_run_id=r.ingestion_run_id
          AND a.artifact_type='parser_gap_example_v1' AND a.payload->>'feedbackId'=d.id::text
        ORDER BY a.created_at,a.id LIMIT 1
      ) example ON true
      WHERE d.status IN ('useful', 'ignored', 'implemented')
        AND r.status <> 'failed'
    `
  );

  return [...findings.rows, ...feedback.rows];
}

async function upsertEvidence(client: Queryable, evidence: ParserGapEvidence): Promise<string> {
  const cluster = await client.query<{ id: string }>(
    `
      INSERT INTO parser_gap_clusters (
        component,
        gap_key,
        summary,
        parser_version,
        severity,
        first_seen_at,
        last_seen_at
      )
      VALUES ($1, $2, $3, $4, $5, $6, $7)
      ON CONFLICT (parser_version, gap_key) DO UPDATE
      SET
        component = EXCLUDED.component,
        summary = EXCLUDED.summary,
        severity = EXCLUDED.severity,
        updated_at = now()
      RETURNING id::text AS id
    `,
    [
      evidence.component,
      evidence.gapKey,
      evidence.summary,
      evidence.parserVersion,
      evidence.severity,
      evidence.createdAt,
      evidence.updatedAt
    ]
  );
  const clusterId = cluster.rows[0]?.id;
  if (!clusterId) {
    throw new Error("Could not upsert parser gap cluster.");
  }

  await client.query(
    `
      INSERT INTO parser_gap_evidence (
        cluster_id,
        source_kind,
        source_id,
        source_document_id,
        source_page_id,
        review_id,
        parser_version,
        component,
        gap_key,
        human_status,
        severity,
        finding_type,
        entity_type,
        evidence_text,
        problem,
        suggested_rule,
        current_value_json,
        suggested_value_json,
        created_at,
        updated_at
      )
      VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17::jsonb, $18::jsonb, $19, $20)
      ON CONFLICT (source_kind, source_id, parser_version) DO UPDATE
      SET
        cluster_id = EXCLUDED.cluster_id,
        component = EXCLUDED.component,
        gap_key = EXCLUDED.gap_key,
        human_status = EXCLUDED.human_status,
        severity = EXCLUDED.severity,
        finding_type = EXCLUDED.finding_type,
        entity_type = EXCLUDED.entity_type,
        evidence_text = EXCLUDED.evidence_text,
        problem = EXCLUDED.problem,
        suggested_rule = EXCLUDED.suggested_rule,
        current_value_json = EXCLUDED.current_value_json,
        suggested_value_json = EXCLUDED.suggested_value_json,
        updated_at = CASE
          WHEN parser_gap_evidence.cluster_id IS DISTINCT FROM EXCLUDED.cluster_id
            OR parser_gap_evidence.component IS DISTINCT FROM EXCLUDED.component
            OR parser_gap_evidence.gap_key IS DISTINCT FROM EXCLUDED.gap_key
            OR parser_gap_evidence.human_status IS DISTINCT FROM EXCLUDED.human_status
            OR parser_gap_evidence.severity IS DISTINCT FROM EXCLUDED.severity
            OR parser_gap_evidence.finding_type IS DISTINCT FROM EXCLUDED.finding_type
            OR parser_gap_evidence.entity_type IS DISTINCT FROM EXCLUDED.entity_type
            OR parser_gap_evidence.evidence_text IS DISTINCT FROM EXCLUDED.evidence_text
            OR parser_gap_evidence.problem IS DISTINCT FROM EXCLUDED.problem
            OR parser_gap_evidence.suggested_rule IS DISTINCT FROM EXCLUDED.suggested_rule
            OR parser_gap_evidence.current_value_json IS DISTINCT FROM EXCLUDED.current_value_json
            OR parser_gap_evidence.suggested_value_json IS DISTINCT FROM EXCLUDED.suggested_value_json
          THEN now()
          ELSE EXCLUDED.updated_at
        END
    `,
    [
      clusterId,
      evidence.sourceKind,
      evidence.sourceId,
      evidence.sourceDocumentId,
      evidence.sourcePageId,
      evidence.reviewId,
      evidence.parserVersion,
      evidence.component,
      evidence.gapKey,
      evidence.humanStatus,
      evidence.severity,
      evidence.findingType ?? null,
      evidence.entityType ?? null,
      evidence.evidenceText ?? null,
      evidence.problem ?? null,
      evidence.suggestedRule ?? null,
      jsonbParameter(evidence.currentValue),
      jsonbParameter(evidence.suggestedValue),
      evidence.createdAt,
      evidence.updatedAt
    ]
  );

  return clusterId;
}

async function refreshClusterStats(client: Queryable): Promise<number> {
  const stats = await client.query<ClusterStatsRow>(
    `
      SELECT
        c.id::text AS id,
        c.status,
        c.component,
        c.gap_key AS "gapKey",
        COUNT(e.id) FILTER (WHERE e.human_status = ANY($1))::int AS "acceptedCount",
        COUNT(e.id) FILTER (WHERE e.human_status = ANY($2))::int AS "rejectedCount",
        COUNT(DISTINCT e.source_document_id)::int AS "sourceDocumentCount",
        COUNT(e.id) FILTER (WHERE e.source_kind = 'runtime_review_finding')::int AS "findingCount",
        COUNT(e.id) FILTER (WHERE e.source_kind = 'deterministic_feedback')::int AS "feedbackCount",
        CASE MAX(CASE e.severity WHEN 'high' THEN 2 WHEN 'medium' THEN 1 ELSE 0 END)
          WHEN 2 THEN 'high'
          WHEN 1 THEN 'medium'
          ELSE 'low'
        END AS severity,
        MIN(e.created_at) AS "firstSeenAt",
        MAX(e.updated_at) AS "lastSeenAt"
      FROM parser_gap_clusters c
      LEFT JOIN parser_gap_evidence e ON e.cluster_id = c.id
      GROUP BY c.id
    `,
    [[...acceptedStatuses], [...rejectedStatuses]]
  );

  for (const row of stats.rows) {
    const eligibility = evaluateClusterEligibility(row);
    const hasEvidence = row.findingCount + row.feedbackCount > 0;
    const nextStatus = ["collecting", "eligible", "superseded"].includes(row.status)
      ? !hasEvidence ? "superseded" : eligibility.eligible ? "eligible" : "collecting"
      : row.status;
    await client.query(
      `
        UPDATE parser_gap_clusters
        SET
          status = $2,
          accepted_count = $3,
          rejected_count = $4,
          source_document_count = $5,
          finding_count = $6,
          feedback_count = $7,
          severity = $8,
          eligibility_json = $9::jsonb,
          first_seen_at = $10,
          last_seen_at = $11,
          updated_at = now()
        WHERE id = $1
      `,
      [
        row.id,
        nextStatus,
        row.acceptedCount,
        row.rejectedCount,
        row.sourceDocumentCount,
        row.findingCount,
        row.feedbackCount,
        row.severity,
        JSON.stringify(eligibility),
        row.firstSeenAt,
        row.lastSeenAt
      ]
    );
  }

  return stats.rowCount ?? 0;
}

export async function refreshParserGapClusters(client: Queryable = pool): Promise<{
  evidenceRows: number;
  clustersUpdated: number;
}> {
  const ownsTransaction = client === pool;
  const transactionClient = ownsTransaction ? await pool.connect() : client;
  try {
    if (ownsTransaction) {
      await transactionClient.query("BEGIN");
    }

    // A failed review can reject findings as a side effect of import failure.
    // Those findings do not constitute negative parser evidence, including
    // when an earlier refresh already copied them into the evidence table.
    await transactionClient.query(`
      DELETE FROM parser_gap_evidence e
      USING llm_runtime_reviews r
      WHERE e.review_id = r.id AND r.status = 'failed'
    `);

    const rows = await loadEvidenceRows(transactionClient);
    for (const row of rows) {
      await upsertEvidence(transactionClient, buildParserGapEvidence(row));
    }
    const clustersUpdated = await refreshClusterStats(transactionClient);

    if (ownsTransaction) {
      await transactionClient.query("COMMIT");
    }
    return { evidenceRows: rows.length, clustersUpdated };
  } catch (error) {
    if (ownsTransaction) {
      await transactionClient.query("ROLLBACK");
    }
    throw error;
  } finally {
    if (ownsTransaction && "release" in transactionClient) {
      (transactionClient as { release: () => void }).release();
    }
  }
}

export async function registerParserGapRoutes(app: FastifyInstance): Promise<void> {
  app.post("/api/parser-gaps/refresh", async () => refreshParserGapClusters());

  app.post("/api/parser-gaps/:id/status", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const body = UpdateParserGapStatusBodySchema.parse(request.body ?? {});
    const current = await pool.query<{ status: string }>(
      "SELECT status FROM parser_gap_clusters WHERE id = $1",
      [params.id]
    );
    const row = current.rows[0];
    if (!row) {
      return reply.code(404).send({ error: "Parser gap cluster not found." });
    }

    const decision = canManuallySetParserGapStatus({ currentStatus: row.status, nextStatus: body.status });
    if (!decision.allowed) {
      return reply.code(409).send({ error: decision.reason });
    }

    const result = await pool.query(
      `
        UPDATE parser_gap_clusters
        SET status = $2, updated_at = now()
        WHERE id = $1
        RETURNING
          id::text,
          status,
          component,
          gap_key AS "gapKey",
          summary,
          parser_version AS "parserVersion",
          severity,
          accepted_count AS "acceptedCount",
          rejected_count AS "rejectedCount",
          source_document_count AS "sourceDocumentCount",
          finding_count AS "findingCount",
          feedback_count AS "feedbackCount",
          eligibility_json AS eligibility,
          branch_name AS "branchName",
          pr_url AS "prUrl",
          first_seen_at AS "firstSeenAt",
          last_seen_at AS "lastSeenAt",
          created_at AS "createdAt",
          updated_at AS "updatedAt"
      `,
      [params.id, body.status]
    );

    return { gap: result.rows[0] };
  });

  app.get("/api/parser-gaps", async (request) => {
    const QuerySchema = z.object({
      status: z.union([ParserGapStatusSchema, z.literal("all")]).default("eligible"),
      q: z.string().trim().max(200).optional(),
      limit: z.coerce.number().int().positive().max(200).default(25),
      offset: z.coerce.number().int().nonnegative().default(0)
    });
    const query = QuerySchema.parse(request.query);
    const params: unknown[] = [];
    const where: string[] = [];
    if (query.status !== "all") {
      params.push(query.status);
      where.push(`status = $${params.length}`);
    }
    if (query.q) {
      params.push(`%${query.q}%`);
      where.push(`(
        summary ILIKE $${params.length}
        OR gap_key ILIKE $${params.length}
        OR component ILIKE $${params.length}
        OR parser_version ILIKE $${params.length}
        OR severity ILIKE $${params.length}
      )`);
    }
    const countParams = [...params];
    const countResult = await pool.query(
      `
        SELECT COUNT(*)::int AS total
        FROM parser_gap_clusters
        ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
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
          id::text,
          status,
          component,
          gap_key AS "gapKey",
          summary,
          parser_version AS "parserVersion",
          severity,
          accepted_count AS "acceptedCount",
          rejected_count AS "rejectedCount",
          source_document_count AS "sourceDocumentCount",
          finding_count AS "findingCount",
          feedback_count AS "feedbackCount",
          eligibility_json AS eligibility,
          branch_name AS "branchName",
          pr_url AS "prUrl",
          first_seen_at AS "firstSeenAt",
          last_seen_at AS "lastSeenAt",
          created_at AS "createdAt",
          updated_at AS "updatedAt"
        FROM parser_gap_clusters
        ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
        ORDER BY
          CASE status WHEN 'eligible' THEN 0 WHEN 'collecting' THEN 1 ELSE 2 END,
          accepted_count DESC,
          updated_at DESC
        LIMIT ${limitParam}
        OFFSET ${offsetParam}
      `,
      params
    );

    return {
      gaps: result.rows,
      pagination: {
        limit: query.limit,
        offset: query.offset,
        total: Number(countResult.rows[0]?.total ?? 0)
      }
    };
  });

  app.get("/api/parser-gaps/:id", async (request, reply) => {
    const params = ParamsSchema.parse(request.params);
    const cluster = await pool.query(
      `
        SELECT
          id::text,
          status,
          component,
          gap_key AS "gapKey",
          summary,
          parser_version AS "parserVersion",
          severity,
          accepted_count AS "acceptedCount",
          rejected_count AS "rejectedCount",
          source_document_count AS "sourceDocumentCount",
          finding_count AS "findingCount",
          feedback_count AS "feedbackCount",
          eligibility_json AS eligibility,
          branch_name AS "branchName",
          pr_url AS "prUrl",
          first_seen_at AS "firstSeenAt",
          last_seen_at AS "lastSeenAt",
          created_at AS "createdAt",
          updated_at AS "updatedAt"
        FROM parser_gap_clusters
        WHERE id = $1
      `,
      [params.id]
    );
    if (!cluster.rowCount) {
      return reply.code(404).send({ error: "Parser gap cluster not found." });
    }

    const evidence = await pool.query(
      `
        SELECT
          e.id::text,
          e.source_kind AS "sourceKind",
          e.source_id::text AS "sourceId",
          e.review_id::text AS "reviewId",
          e.source_document_id::text AS "sourceDocumentId",
          e.source_page_id::text AS "sourcePageId",
          e.parser_version AS "parserVersion",
          e.component,
          e.gap_key AS "gapKey",
          e.human_status AS "humanStatus",
          e.severity,
          e.finding_type AS "findingType",
          e.entity_type AS "entityType",
          e.evidence_text AS "evidenceText",
          e.problem,
          e.suggested_rule AS "suggestedRule",
          e.current_value_json AS "currentValue",
          e.suggested_value_json AS "suggestedValue",
          e.created_at AS "createdAt",
          e.updated_at AS "updatedAt",
          d.original_filename AS "sourceFilename",
          p.page_number AS "pageNumber"
        FROM parser_gap_evidence e
        JOIN source_documents d ON d.id = e.source_document_id
        LEFT JOIN source_pages p ON p.id = e.source_page_id
        WHERE e.cluster_id = $1
        ORDER BY
          CASE e.human_status WHEN 'accepted' THEN 0 WHEN 'implemented' THEN 1 WHEN 'useful' THEN 2 ELSE 3 END,
          CASE e.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
          e.updated_at DESC
      `,
      [params.id]
    );

    const patchRuns = await pool.query(
      `
        SELECT
          id::text,
          cluster_id::text AS "clusterId",
          base_branch AS "baseBranch",
          branch_name AS "branchName",
          base_sha AS "baseSha",
          commit_sha AS "commitSha",
          status,
          risk_level AS "riskLevel",
          trigger_reason AS "triggerReason",
          generated_test_paths AS "generatedTestPaths",
          changed_file_paths AS "changedFilePaths",
          test_report_json AS "testReport",
          eval_report_json AS "evalReport",
          verification_report_json AS "verificationReport",
          shadow_report_json AS "shadowReport",
          rollback_report_json AS "rollbackReport",
          rollback_commit_sha AS "rollbackCommitSha",
          deployment_status AS "deploymentStatus",
          deployment_requested_at AS "deploymentRequestedAt",
          deployment_started_at AS "deploymentStartedAt",
          deployment_completed_at AS "deploymentCompletedAt",
          deployment_commit_sha AS "deploymentCommitSha",
          deployment_report_json AS "deploymentReport",
          parser_version_before AS "parserVersionBefore",
          parser_version_after AS "parserVersionAfter",
          approved_for_auto_merge AS "approvedForAutoMerge",
          pr_url AS "prUrl",
          error_message AS "errorMessage",
          started_at AS "startedAt",
          completed_at AS "completedAt",
          rollback_requested_at AS "rollbackRequestedAt",
          created_at AS "createdAt",
          updated_at AS "updatedAt"
        FROM auto_patch_runs
        WHERE cluster_id = $1
        ORDER BY created_at DESC
      `,
      [params.id]
    );

    return { gap: cluster.rows[0], evidence: evidence.rows, patchRuns: patchRuns.rows };
  });
}
