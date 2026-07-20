import { Alert, Button, Card, Checkbox, Collapse, Drawer, Empty, Image, Input, InputNumber, List, Progress, Select, Space, Tag, Typography, message } from "antd";
import { Activity, Bot, CheckCircle2, CircleDot, Eye, FileText, ListChecks, Play, Plus, RefreshCw, Search, Square, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  abortTrainingCampaign,
  apiUrl,
  createTrainingCampaign,
  fetchDocuments,
  fetchTrainingCampaignActivity,
  fetchTrainingCampaignHistory,
  fetchTrainingCampaign,
  fetchTrainingCampaignsPage,
  pauseTrainingCampaign,
  startTrainingCampaign,
  type SourceDocument,
  type TrainingCampaign,
  type TrainingCampaignEvent,
  type TrainingCampaignHistoryItem,
  type TrainingCampaignMetric
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";
import {
  BlockerList,
  DiagnosticJsonCollapse,
  FactDescriptions,
  MetricStrip,
  StatusSummary,
  WorkbenchSection,
  WorkbenchTimeline,
  formatDateTime,
  statusTone,
  type MetricItem,
  type WorkbenchTone
} from "./Workbench";

const { Text } = Typography;
const campaignAutoRefreshSeconds = 2;
const campaignPageSize = 25;
const terminalCampaignStatuses = new Set(["passed", "failed", "blocked", "cancelled"]);

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

type LiveParserStatus = "waiting" | "parsing" | "artifact" | "complete" | "failed";
type LiveReviewStatus = "waiting" | "processing" | "complete" | "failed";

interface LivePageProgress {
  key: string;
  sourceDocumentId: string;
  sourcePageId?: string | null;
  originalFilename: string;
  pageNumber: number;
  parserStatus: LiveParserStatus;
  reviewStatus: LiveReviewStatus;
  candidateCount: number;
  deterministicCandidateCount: number;
  assistedCandidateCount: number;
  runtimeReviewCount: number;
  pendingReviewCount: number;
  findingCount: number;
  feedbackCount: number;
  codexReviewedCount: number;
  codexTrustedCount: number;
  codexAppliedCount: number;
  codexProposedCount: number;
  codexBlockedCount: number;
  codexRefusedCount: number;
  renderedTableStatus?: string | null;
  latestReviewAt?: string | null;
  lastEventAt?: string | null;
  lastEventMessage?: string | null;
  historyItem?: TrainingCampaignHistoryItem;
  events: TrainingCampaignEvent[];
}

function clampPercent(value: number): number {
  return Math.min(100, Math.max(0, Math.round(value)));
}

function metricProgress(metric: TrainingCampaignMetric): number {
  if (metric.passed || ["passed", "failed", "blocked"].includes(metric.status)) {
    return 100;
  }
  if (metric.status === "queued" || metric.status === "pending") {
    return 5;
  }

  const pagesTotal = Math.max(0, metric.pagesTotal);
  const pagesReviewed = Math.min(Math.max(0, metric.pagesReviewed), pagesTotal || metric.pagesReviewed);
  const parserClaims = parserClaimCount(metric);
  const codexReviewed = Math.min(metricNumber(metric, "codexReviewedClaimCount"), parserClaims || metricNumber(metric, "codexReviewedClaimCount"));
  const codexTrusted = Math.min(metricNumber(metric, "codexTrustedClaimCount"), parserClaims || metricNumber(metric, "codexTrustedClaimCount"));
  const pagePart = pagesTotal > 0 ? (pagesReviewed / pagesTotal) * 45 : 0;

  if (parserClaims <= 0) {
    const emptyDocumentProgress = pagesTotal > 0 && pagesReviewed >= pagesTotal ? 100 : pagePart;
    return clampPercent(Math.max(metric.status === "processing" ? 35 : 0, emptyDocumentProgress));
  }

  const reviewedPart = (codexReviewed / parserClaims) * 35;
  const trustedPart = (codexTrusted / parserClaims) * 20;
  const waitingFloor = metric.status === "awaiting_codex" ? 55 : metric.status === "awaiting_parser_patch" ? 85 : 0;
  return clampPercent(Math.max(waitingFloor, metric.status === "processing" ? 35 : 0, pagePart + reviewedPart + trustedPart));
}

function currentCampaignMetrics(campaign: TrainingCampaign): TrainingCampaignMetric[] {
  const metrics = campaign.metrics ?? [];
  const iterationId = campaign.currentIterationId ?? campaign.iterations?.[0]?.id ?? null;
  return iterationId ? metrics.filter((metric) => metric.iterationId === iterationId) : metrics;
}

function campaignDocumentCount(campaign: TrainingCampaign): number {
  return campaign.documentCount ?? campaign.documents?.length ?? currentCampaignMetrics(campaign).length;
}

function campaignProgress(campaign: TrainingCampaign): number {
  const metrics = currentCampaignMetrics(campaign);
  if (terminalCampaignStatuses.has(campaign.status)) {
    return 100;
  }
  if (metrics.length) {
    return Math.round(metrics.reduce((sum, metric) => sum + metricProgress(metric), 0) / metrics.length);
  }
  const summary = latestIterationSummary(campaign);
  const documentCount = recordNumber(summary, "documentCount") || campaignDocumentCount(campaign);
  if (documentCount > 0) {
    const score = (
      recordNumber(summary, "passedDocuments") * 100
      + (recordNumber(summary, "failedDocuments") + recordNumber(summary, "blockedDocuments")) * 100
      + recordNumber(summary, "awaitingParserPatchDocuments") * 85
      + recordNumber(summary, "awaitingCodexDocuments") * 65
      + recordNumber(summary, "processingDocuments") * 35
    ) / documentCount;
    if (Number.isFinite(score) && score > 0) {
      return clampPercent(score);
    }
  }
  if (campaign.currentIterationId) {
    return 15;
  }
  return campaign.autoRunEnabled ? 5 : 0;
}

function campaignProgressStatus(campaign: TrainingCampaign): "normal" | "active" | "success" | "exception" {
  if (campaign.status === "passed") {
    return "success";
  }
  if (campaign.status === "failed" || campaign.status === "blocked" || campaign.status === "cancelled") {
    return "exception";
  }
  return campaign.autoRunEnabled ? "active" : "normal";
}

function statusColor(status: string): string {
  switch (status) {
    case "passed":
    case "success":
      return "green";
    case "failed":
    case "blocked":
    case "cancelled":
    case "danger":
      return "red";
    case "running":
    case "processing":
    case "info":
      return "blue";
    case "awaiting_codex":
    case "awaiting_parser_patch":
    case "warning":
      return "gold";
    case "queued":
      return "purple";
    default:
      return "default";
  }
}

function metricNumber(metric: TrainingCampaignMetric, key: string): number {
  const direct = (metric as unknown as Record<string, unknown>)[key];
  if (typeof direct === "number" && Number.isFinite(direct)) {
    return direct;
  }
  const nested = metric.metrics?.[key];
  if (typeof nested === "number" && Number.isFinite(nested)) {
    return nested;
  }
  const parsed = Number(nested);
  return Number.isFinite(parsed) ? parsed : 0;
}

function metricString(metric: TrainingCampaignMetric, key: string): string | null {
  const direct = (metric as unknown as Record<string, unknown>)[key];
  if (typeof direct === "string" && direct.trim()) {
    return direct;
  }
  const nested = metric.metrics?.[key];
  return typeof nested === "string" && nested.trim() ? nested : null;
}

function metricBlockers(metric: TrainingCampaignMetric): string[] {
  const value = metric.metrics?.blockers;
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function parserClaimCount(metric: TrainingCampaignMetric): number {
  return metricNumber(metric, "parserClaimCount") || metric.totalCandidateCount;
}

function parserPatchGateReason(metric: TrainingCampaignMetric): string | null {
  const gate = metric.metrics?.parserPatchGate;
  if (!gate || typeof gate !== "object" || Array.isArray(gate)) {
    return null;
  }
  const reason = (gate as { reason?: unknown }).reason;
  return typeof reason === "string" && reason.trim() ? reason : null;
}

function campaignParserPatchGateReason(campaign: TrainingCampaign): string | null {
  const directGate = campaign.autonomousState?.parserPatchGate;
  const summary = campaign.autonomousState?.summary;
  const summaryGate = summary && typeof summary === "object" && !Array.isArray(summary)
    ? (summary as { parserPatchGate?: unknown }).parserPatchGate
    : null;
  const gate = directGate ?? summaryGate;
  if (!gate || typeof gate !== "object" || Array.isArray(gate)) {
    return null;
  }
  const reason = (gate as { reason?: unknown }).reason;
  return typeof reason === "string" && reason.trim() ? reason : null;
}

function objectRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function recordNumber(record: Record<string, unknown>, key: string): number {
  const value = record[key];
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function recordOptionalNumber(record: Record<string, unknown>, key: string): number | null {
  const value = record[key];
  if (value === null || value === undefined || value === "" || typeof value === "boolean") {
    return null;
  }
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function latestTimestamp(current?: string | null, next?: string | null): string | null {
  if (!next) {
    return current ?? null;
  }
  if (!current) {
    return next;
  }
  return new Date(next).getTime() >= new Date(current).getTime() ? next : current;
}

function recordStringArray(record: Record<string, unknown>, key: string): string[] {
  const value = record[key];
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && item.trim().length > 0) : [];
}

function campaignLastAction(campaign: TrainingCampaign): string | null {
  const value = campaign.autonomousState?.lastAction;
  return typeof value === "string" && value.trim() ? value : null;
}

function campaignLastActionAt(campaign: TrainingCampaign): string | null {
  const value = campaign.autonomousState?.lastActionAt;
  return typeof value === "string" && value.trim() ? value : null;
}

function latestIterationSummary(campaign: TrainingCampaign): Record<string, unknown> {
  return objectRecord(campaign.iterations?.[0]?.summary ?? campaign.autonomousState?.summary);
}

function campaignBlockers(campaign: TrainingCampaign): string[] {
  const summary = latestIterationSummary(campaign);
  const blockers = recordStringArray(summary, "blockers");
  const gateReason = campaignParserPatchGateReason(campaign);
  return [
    ...(campaign.autonomousError ? [campaign.autonomousError] : []),
    ...(gateReason ? [gateReason] : []),
    ...blockers
  ];
}

function campaignStateDescription(campaign: TrainingCampaign): string {
  if (campaign.status === "passed") {
    return "All campaign documents have passed the configured acceptance gates.";
  }
  if (campaign.status === "blocked") {
    return "Automation cannot continue until the blocker is resolved or the campaign is manually adjusted.";
  }
  if (campaign.status === "failed") {
    return "The current iteration failed one or more acceptance gates.";
  }
  if (campaign.currentIterationId) {
    return campaign.autoRunEnabled
      ? "The campaign has an active iteration; automation will keep evaluating documents and queueing follow-up work."
      : "The campaign has an active iteration, but autonomous advancement is paused.";
  }
  return campaign.autoRunEnabled
    ? "Automation is enabled and will queue the first iteration when the campaign is due."
    : "Automation is paused before the next iteration.";
}

function acceptanceCriteriaItems(campaign: TrainingCampaign): MetricItem[] {
  const criteria = campaign.acceptanceCriteria ?? {};
  const value = (key: string, fallback: string | number | boolean): string | number | boolean => {
    const raw = criteria[key];
    return typeof raw === "string" || typeof raw === "number" || typeof raw === "boolean" ? raw : fallback;
  };
  return [
    { label: "All Pages Reviewed", value: value("requireAllPagesReviewed", true) ? "required" : "optional", tone: "info" },
    { label: "Review Failures", value: value("maxReviewFailures", 0), detail: "max", tone: "warning" },
    { label: "High Findings", value: value("maxHighFindings", 0), detail: "max", tone: "danger" },
    { label: "Medium Critical", value: value("maxMediumCriticalFindings", 0), detail: "max", tone: "warning" },
    { label: "Duplicate Rate", value: value("maxDuplicateCandidateRate", 0.05), detail: "max", tone: "warning" },
    { label: "Suspect Rate", value: value("maxSuspectCandidateRate", 0.1), detail: "max", tone: "warning" },
    { label: "Quality Failures", value: value("maxQualityFailures", 0), detail: "max", tone: "danger" },
    { label: "Route Tables", value: value("requireRouteCandidatesOnRouteTablePages", true) ? "routes required" : "not required", tone: "info" }
  ];
}

function campaignMetricItems(campaign: TrainingCampaign): MetricItem[] {
  const summary = latestIterationSummary(campaign);
  const metrics = currentCampaignMetrics(campaign);
  const passed = recordNumber(summary, "passedDocuments") || metrics.filter((metric) => metric.status === "passed").length;
  const awaitingCodex = recordNumber(summary, "awaitingCodexDocuments") || metrics.filter((metric) => metric.status === "awaiting_codex").length;
  const awaitingParserPatch = recordNumber(summary, "awaitingParserPatchDocuments") || metrics.filter((metric) => metric.status === "awaiting_parser_patch").length;
  const blocked = recordNumber(summary, "blockedDocuments") + recordNumber(summary, "failedDocuments")
    || metrics.filter((metric) => ["blocked", "failed"].includes(metric.status)).length;

  return [
    { label: "Documents", value: campaignDocumentCount(campaign), tone: "neutral" },
    { label: "Passed", value: passed, tone: passed ? "success" : "neutral" },
    { label: "Awaiting Codex", value: awaitingCodex, tone: awaitingCodex ? "warning" : "neutral" },
    { label: "Awaiting Patch", value: awaitingParserPatch, tone: awaitingParserPatch ? "warning" : "neutral" },
    { label: "Blocked / Failed", value: blocked, tone: blocked ? "danger" : "neutral" },
    { label: "Parser Feedback", value: recordNumber(summary, "codexFeedbackItems"), tone: recordNumber(summary, "codexFeedbackItems") ? "info" : "neutral" }
  ];
}

function sumMetricNumber(metrics: TrainingCampaignMetric[], key: string): number {
  return metrics.reduce((sum, metric) => sum + metricNumber(metric, key), 0);
}

function percentText(numerator: number, denominator: number): string {
  return denominator > 0 ? `${Math.round((numerator / denominator) * 100)}%` : "0%";
}

function countRatioText(numerator: number, denominator: number): string {
  return `${numerator}/${denominator}`;
}

function criteriaNumber(campaign: TrainingCampaign, key: string, fallback: number): number {
  const value = campaign.acceptanceCriteria?.[key];
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function metricParserVersions(metrics: TrainingCampaignMetric[], summary: Record<string, unknown>): string {
  const versions = new Set<string>();
  const summaryVersions = summary.parserVersions;
  if (Array.isArray(summaryVersions)) {
    for (const version of summaryVersions) {
      if (typeof version === "string" && version.trim()) {
        versions.add(version);
      }
    }
  }
  for (const metric of metrics) {
    const parserVersion = metricString(metric, "parserVersion");
    if (parserVersion) {
      versions.add(parserVersion);
    }
  }
  return versions.size ? [...versions].join(", ") : "none";
}

function metricFinishedSummaryItems(campaign: TrainingCampaign): {
  metrics: TrainingCampaignMetric[];
  summary: Record<string, unknown>;
  pagesTotal: number;
  pagesReviewed: number;
  parserClaims: number;
  codexReviewed: number;
  codexTrusted: number;
  unreviewedParserClaims: number;
  untrustedParserClaims: number;
  codexApplied: number;
  codexProposed: number;
  codexRejected: number;
  codexNeedsContext: number;
  codexRefused: number;
  codexBlocked: number;
  reviewFailures: number;
  reviewPassFailures: number;
  highFindings: number;
  mediumCriticalFindings: number;
  unresolvedRuntimeFindings: number;
  runtimeMustReviewRefs: number;
  duplicateCandidates: number;
  routeTableGaps: number;
  qualityFailures: number;
  suspectCandidates: number;
  parserFeedback: number;
  parserFeedbackInserted: number;
  blockers: string[];
  parserVersions: string;
} {
  const metrics = currentCampaignMetrics(campaign);
  const summary = latestIterationSummary(campaign);
  const blockers = [
    ...campaignBlockers(campaign),
    ...metrics.flatMap((metric) => metricBlockers(metric).map((blocker) => `${metric.originalFilename ?? metric.sourceDocumentId}: ${blocker}`))
  ];
  return {
    metrics,
    summary,
    pagesTotal: sumMetricNumber(metrics, "pagesTotal"),
    pagesReviewed: sumMetricNumber(metrics, "pagesReviewed"),
    parserClaims: metrics.reduce((sum, metric) => sum + parserClaimCount(metric), 0),
    codexReviewed: sumMetricNumber(metrics, "codexReviewedClaimCount"),
    codexTrusted: sumMetricNumber(metrics, "codexTrustedClaimCount"),
    unreviewedParserClaims: sumMetricNumber(metrics, "unreviewedParserClaimCount"),
    untrustedParserClaims: sumMetricNumber(metrics, "untrustedParserClaimCount"),
    codexApplied: sumMetricNumber(metrics, "codexAppliedCount"),
    codexProposed: sumMetricNumber(metrics, "codexProposedCount"),
    codexRejected: sumMetricNumber(metrics, "codexRejectedCount"),
    codexNeedsContext: sumMetricNumber(metrics, "codexNeedsContextCount"),
    codexRefused: sumMetricNumber(metrics, "codexRefusedCount"),
    codexBlocked: sumMetricNumber(metrics, "codexBlockedCount"),
    reviewFailures: sumMetricNumber(metrics, "reviewFailures"),
    reviewPassFailures: sumMetricNumber(metrics, "reviewPassFailures"),
    highFindings: sumMetricNumber(metrics, "highFindings"),
    mediumCriticalFindings: sumMetricNumber(metrics, "mediumCriticalFindings"),
    unresolvedRuntimeFindings: sumMetricNumber(metrics, "unresolvedRuntimeFindingCount"),
    runtimeMustReviewRefs: sumMetricNumber(metrics, "runtimeMustReviewCandidateCount"),
    duplicateCandidates: sumMetricNumber(metrics, "duplicateCandidateCount"),
    routeTableGaps: sumMetricNumber(metrics, "routeTablePagesWithoutRoutes"),
    qualityFailures: sumMetricNumber(metrics, "qualityFailureCount"),
    suspectCandidates: sumMetricNumber(metrics, "suspectCandidateCount"),
    parserFeedback: sumMetricNumber(metrics, "codexFeedbackItems"),
    parserFeedbackInserted: sumMetricNumber(metrics, "codexFeedbackItemsInserted"),
    blockers: [...new Set(blockers)],
    parserVersions: metricParserVersions(metrics, summary)
  };
}

function CampaignCompletionSummary(props: { campaign: TrainingCampaign }): JSX.Element | null {
  if (!terminalCampaignStatuses.has(props.campaign.status)) {
    return null;
  }

  const campaign = props.campaign;
  const totals = metricFinishedSummaryItems(campaign);
  const latestIteration = campaign.iterations?.[0] ?? null;
  const documentCount = campaignDocumentCount(campaign);
  const passedDocuments = recordNumber(totals.summary, "passedDocuments") || totals.metrics.filter((metric) => metric.passed).length;
  const humanFollowUp = totals.codexNeedsContext + totals.codexRejected + totals.codexRefused + totals.codexBlocked;
  const hardRuntimeIssues = totals.reviewFailures + totals.highFindings + totals.mediumCriticalFindings
    + totals.unresolvedRuntimeFindings + totals.runtimeMustReviewRefs;
  const hardClaimIssues = totals.unreviewedParserClaims + totals.untrustedParserClaims
    + totals.qualityFailures + totals.suspectCandidates + totals.routeTableGaps;
  const maxReviewPassFailures = criteriaNumber(campaign, "maxReviewPassFailures", 0);
  const trustTone = campaign.status === "passed" ? "success" : statusTone(campaign.status);

  return (
    <WorkbenchSection title="Campaign Summary" description="Final trust gates and human handoff totals.">
      <Space direction="vertical" size="middle" className="full-width">
        <StatusSummary
          title="Final Outcome"
          status={campaign.status}
          tone={trustTone}
          description={campaign.status === "passed"
            ? "The current iteration satisfied the configured trust gates."
            : "The campaign stopped before satisfying all configured trust gates."}
          facts={[
            { label: "Documents", value: countRatioText(passedDocuments, documentCount) },
            { label: "Iterations", value: `${latestIteration?.iterationNumber ?? 0}/${campaign.maxIterations}` },
            { label: "Parser", value: totals.parserVersions },
            { label: "Completed", value: formatDateTime(latestIteration?.completedAt ?? campaign.lastAutonomousRunAt) }
          ]}
        />

        <div className="campaign-summary-grid">
          <div className="campaign-summary-panel">
            <Space direction="vertical" size="small" className="full-width">
              <Text strong>Trust Gates</Text>
              <MetricStrip
                items={[
                  {
                    label: "Pages Reviewed",
                    value: countRatioText(totals.pagesReviewed, totals.pagesTotal),
                    detail: percentText(totals.pagesReviewed, totals.pagesTotal),
                    tone: totals.pagesTotal > 0 && totals.pagesReviewed >= totals.pagesTotal ? "success" : "danger"
                  },
                  {
                    label: "Hard Runtime Issues",
                    value: hardRuntimeIssues,
                    detail: "failures, critical findings, unresolved refs",
                    tone: hardRuntimeIssues ? "danger" : "success"
                  },
                  {
                    label: "Hard Claim Issues",
                    value: hardClaimIssues,
                    detail: "unreviewed, untrusted, quality gaps",
                    tone: hardClaimIssues ? "danger" : "success"
                  },
                  {
                    label: "Pass Warnings",
                    value: totals.reviewPassFailures,
                    detail: `max ${maxReviewPassFailures}`,
                    tone: totals.reviewPassFailures <= maxReviewPassFailures ? (totals.reviewPassFailures ? "warning" : "success") : "danger"
                  }
                ]}
              />
              <FactDescriptions
                columns={{ xs: 1, sm: 2, md: 3 }}
                facts={[
                  { label: "Runtime failures", value: totals.reviewFailures },
                  { label: "High findings", value: totals.highFindings },
                  { label: "Medium critical", value: totals.mediumCriticalFindings },
                  { label: "Unresolved findings", value: totals.unresolvedRuntimeFindings },
                  { label: "Must-review refs", value: totals.runtimeMustReviewRefs },
                  { label: "Route table gaps", value: totals.routeTableGaps }
                ]}
              />
            </Space>
          </div>

          <div className="campaign-summary-panel">
            <Space direction="vertical" size="small" className="full-width">
              <Text strong>Candidate Handoff</Text>
              <MetricStrip
                items={[
                  {
                    label: "Parser Claims",
                    value: totals.parserClaims,
                    detail: "source-derived candidates",
                    tone: totals.parserClaims ? "info" : "neutral"
                  },
                  {
                    label: "Codex Reviewed",
                    value: countRatioText(totals.codexReviewed, totals.parserClaims),
                    detail: percentText(totals.codexReviewed, totals.parserClaims),
                    tone: totals.codexReviewed >= totals.parserClaims && totals.parserClaims ? "success" : "warning"
                  },
                  {
                    label: "Codex Trusted",
                    value: countRatioText(totals.codexTrusted, totals.parserClaims),
                    detail: percentText(totals.codexTrusted, totals.parserClaims),
                    tone: totals.codexTrusted >= totals.parserClaims && totals.parserClaims ? "success" : "warning"
                  },
                  {
                    label: "Inserted",
                    value: totals.codexApplied,
                    detail: "canonical records",
                    tone: totals.codexApplied ? "success" : "neutral"
                  },
                  {
                    label: "Human Follow-up",
                    value: humanFollowUp,
                    detail: "needs context, rejected, refused, blocked",
                    tone: humanFollowUp ? "warning" : "success"
                  },
                  {
                    label: "Parser Feedback",
                    value: totals.parserFeedback,
                    detail: `${totals.parserFeedbackInserted} queued`,
                    tone: totals.parserFeedback ? "info" : "success"
                  }
                ]}
              />
              <FactDescriptions
                columns={{ xs: 1, sm: 2, md: 3 }}
                facts={[
                  { label: "Approved inserts", value: totals.codexApplied },
                  { label: "Needs context", value: totals.codexNeedsContext },
                  { label: "Rejected", value: totals.codexRejected },
                  { label: "Refused", value: totals.codexRefused },
                  { label: "Blocked", value: totals.codexBlocked },
                  { label: "Pending proposals", value: totals.codexProposed }
                ]}
              />
            </Space>
          </div>
        </div>

        <BlockerList blockers={totals.blockers} emptyText="No final blockers recorded." />

        <List
          size="small"
          header="Document Outcomes"
          dataSource={totals.metrics}
          locale={{ emptyText: "No document metrics recorded." }}
          renderItem={(metric) => {
            const claimCount = parserClaimCount(metric);
            const reviewed = metricNumber(metric, "codexReviewedClaimCount");
            const trusted = metricNumber(metric, "codexTrustedClaimCount");
            return (
              <List.Item>
                <Space direction="vertical" size={4} className="full-width">
                  <Space wrap>
                    <Text strong>{metric.originalFilename ?? metric.sourceDocumentId}</Text>
                    <Tag color={statusColor(metric.status)}>{metric.status}</Tag>
                    {metricString(metric, "parserVersion") ? <Tag>{metricString(metric, "parserVersion")}</Tag> : null}
                    {metric.passed ? <Tag color="green">trusted</Tag> : null}
                  </Space>
                  <FactDescriptions
                    columns={{ xs: 1, sm: 2, md: 4 }}
                    facts={[
                      { label: "Pages", value: countRatioText(metric.pagesReviewed, metric.pagesTotal) },
                      { label: "Claims reviewed", value: countRatioText(reviewed, claimCount) },
                      { label: "Claims trusted", value: countRatioText(trusted, claimCount) },
                      { label: "Inserted", value: metricNumber(metric, "codexAppliedCount") },
                      { label: "Human follow-up", value: metricNumber(metric, "codexNeedsContextCount") + metricNumber(metric, "codexRejectedCount") + metricNumber(metric, "codexRefusedCount") + metricNumber(metric, "codexBlockedCount") },
                      { label: "Pass warnings", value: metricNumber(metric, "reviewPassFailures") },
                      { label: "Quality failures", value: metricNumber(metric, "qualityFailureCount") },
                      { label: "Suspects", value: metricNumber(metric, "suspectCandidateCount") }
                    ]}
                  />
                </Space>
              </List.Item>
            );
          }}
        />
      </Space>
    </WorkbenchSection>
  );
}

function metricDiagnostic(metric: TrainingCampaignMetric): Record<string, unknown> {
  return {
    metricId: metric.id,
    campaignId: metric.campaignId,
    iterationId: metric.iterationId,
    sourceDocumentId: metric.sourceDocumentId,
    ingestionRunId: metric.ingestionRunId,
    metrics: metric.metrics
  };
}

function eventStatusColor(event: TrainingCampaignEvent): string {
  return event.status === "ok" ? "green" : statusColor(event.status);
}

function eventPhaseLabel(phase: string): string {
  return phase.replace(/_/g, " ");
}

function historyItemKey(item: TrainingCampaignHistoryItem): string {
  return [
    item.sourceDocumentId,
    item.sourcePageId ?? "document",
    item.iterationId,
    item.ingestionRunId ?? "run"
  ].join(":");
}

function historyWarnings(item: TrainingCampaignHistoryItem): string[] {
  return Array.isArray(item.warnings) ? item.warnings.filter((warning): warning is string => typeof warning === "string") : [];
}

function pageProgressKey(sourceDocumentId?: string | null, pageNumber?: number | null, sourcePageId?: string | null): string | null {
  if (sourceDocumentId && pageNumber !== null && pageNumber !== undefined) {
    return `${sourceDocumentId}:page:${pageNumber}`;
  }
  return sourcePageId ? `page:${sourcePageId}` : null;
}

function eventPageNumber(event: TrainingCampaignEvent): number | null {
  const payload = objectRecord(event.payload);
  return recordOptionalNumber(payload, "pageNumber") ?? recordOptionalNumber(payload, "page");
}

function eventPageProgressKey(event: TrainingCampaignEvent): string | null {
  return pageProgressKey(event.sourceDocumentId ?? null, eventPageNumber(event), event.sourcePageId ?? null);
}

function eventMatchesHistoryItem(event: TrainingCampaignEvent, item: TrainingCampaignHistoryItem): boolean {
  if (event.sourcePageId && item.sourcePageId && event.sourcePageId === item.sourcePageId) {
    return true;
  }
  return Boolean(
    event.sourceDocumentId
    && event.sourceDocumentId === item.sourceDocumentId
    && eventPageNumber(event) === item.pageNumber
  );
}

function parserStatusLabel(status: LiveParserStatus): string {
  switch (status) {
    case "parsing":
      return "parser running";
    case "artifact":
      return "artifact stored";
    case "complete":
      return "parser complete";
    case "failed":
      return "parser failed";
    default:
      return "parser waiting";
  }
}

function parserStatusTone(status: LiveParserStatus): WorkbenchTone {
  switch (status) {
    case "complete":
      return "success";
    case "failed":
      return "danger";
    case "parsing":
    case "artifact":
      return "info";
    default:
      return "neutral";
  }
}

function reviewStatusLabel(status: LiveReviewStatus): string {
  switch (status) {
    case "processing":
      return "runtime review running";
    case "complete":
      return "runtime reviewed";
    case "failed":
      return "runtime review failed";
    default:
      return "runtime review waiting";
  }
}

function reviewStatusTone(status: LiveReviewStatus): WorkbenchTone {
  switch (status) {
    case "complete":
      return "success";
    case "failed":
      return "danger";
    case "processing":
      return "info";
    default:
      return "neutral";
  }
}

function livePagePercent(page: LivePageProgress): number {
  if (page.parserStatus === "failed" || page.reviewStatus === "failed") {
    return 100;
  }

  const runtimeReviewed = page.runtimeReviewCount > 0 || page.reviewStatus === "complete";
  let percent = page.parserStatus === "waiting" ? 0 : page.parserStatus === "parsing" ? 18 : page.parserStatus === "artifact" ? 32 : 45;
  if (page.reviewStatus === "processing") {
    percent = Math.max(percent, 62);
  }
  if (runtimeReviewed) {
    percent = Math.max(percent, 70);
  }

  if (page.parserStatus === "complete" && runtimeReviewed && page.candidateCount === 0) {
    percent = 100;
  } else if (page.candidateCount > 0) {
    const reviewedRatio = Math.min(1, Math.max(0, page.codexReviewedCount / page.candidateCount));
    const trustedRatio = Math.min(1, Math.max(0, page.codexTrustedCount / page.candidateCount));
    if (runtimeReviewed) {
      percent = Math.max(percent, 70 + Math.round(reviewedRatio * 20) + Math.round(trustedRatio * 10));
    } else {
      percent = Math.max(percent, 45 + Math.round(reviewedRatio * 15) + Math.round(trustedRatio * 10));
    }
    if (page.parserStatus === "complete" && runtimeReviewed && page.codexTrustedCount >= page.candidateCount) {
      percent = 100;
    }
  }
  return clampPercent(percent);
}

function livePageProgressStatus(page: LivePageProgress): "normal" | "active" | "success" | "exception" {
  if (page.parserStatus === "failed" || page.reviewStatus === "failed") {
    return "exception";
  }
  if (livePagePercent(page) >= 100) {
    return "success";
  }
  if (page.parserStatus === "parsing" || page.parserStatus === "artifact" || page.reviewStatus === "processing") {
    return "active";
  }
  return "normal";
}

function livePageActivityTime(page: LivePageProgress): number {
  const timestamps = [
    page.lastEventAt,
    page.latestReviewAt,
    page.historyItem?.runCompletedAt,
    page.historyItem?.runCreatedAt
  ];
  return timestamps.reduce((latest, timestamp) => {
    const parsed = timestamp ? new Date(timestamp).getTime() : Number.NaN;
    return Number.isFinite(parsed) ? Math.max(latest, parsed) : latest;
  }, 0);
}

function livePageActiveRank(page: LivePageProgress): number {
  if (page.parserStatus === "parsing" || page.parserStatus === "artifact" || page.reviewStatus === "processing") {
    return 5;
  }
  if (page.pendingReviewCount > 0) {
    return 4;
  }
  if (page.candidateCount > 0 && page.codexTrustedCount < page.candidateCount) {
    return 3;
  }
  if (page.feedbackCount > 0 || page.findingCount > 0) {
    return 2;
  }
  return livePagePercent(page) < 100 ? 1 : 0;
}

function livePagePhaseLabel(page: LivePageProgress): string {
  if (page.parserStatus === "parsing") {
    return "Parser running";
  }
  if (page.parserStatus === "artifact") {
    return "Parser artifact written";
  }
  if (page.reviewStatus === "processing") {
    return "Runtime review running";
  }
  if (page.pendingReviewCount > 0) {
    return "Runtime review pending";
  }
  if (page.candidateCount > 0 && page.codexReviewedCount < page.candidateCount) {
    return "Codex claim review pending";
  }
  if (page.candidateCount > 0 && page.codexTrustedCount < page.candidateCount) {
    return "Codex trust pending";
  }
  if (page.feedbackCount > 0 || page.findingCount > 0) {
    return "Review findings recorded";
  }
  if (livePagePercent(page) >= 100) {
    return "Page complete";
  }
  return "Waiting";
}

function activeLivePage(pages: LivePageProgress[]): LivePageProgress | null {
  return pages.reduce<LivePageProgress | null>((activePage, page) => {
    if (!activePage) {
      return page;
    }
    const rankDelta = livePageActiveRank(page) - livePageActiveRank(activePage);
    if (rankDelta !== 0) {
      return rankDelta > 0 ? page : activePage;
    }
    const activityDelta = livePageActivityTime(page) - livePageActivityTime(activePage);
    if (activityDelta !== 0) {
      return activityDelta > 0 ? page : activePage;
    }
    if (page.originalFilename !== activePage.originalFilename) {
      return page.originalFilename.localeCompare(activePage.originalFilename) < 0 ? page : activePage;
    }
    return page.pageNumber < activePage.pageNumber ? page : activePage;
  }, null);
}

function nextSelectedHistoryItem(current: TrainingCampaignHistoryItem | null, history: TrainingCampaignHistoryItem[]): TrainingCampaignHistoryItem | null {
  const pageItems = history.filter((item) => item.pageNumber !== null && item.pageNumber !== undefined);
  if (!current) {
    return pageItems[0] ?? history[0] ?? null;
  }
  const currentKey = historyItemKey(current);
  const matched = history.find((item) => historyItemKey(item) === currentKey) ?? null;
  if (matched && (matched.pageNumber !== null && matched.pageNumber !== undefined || !pageItems.length)) {
    return matched;
  }
  return pageItems[0] ?? matched ?? history[0] ?? null;
}

function buildLivePageProgress(
  campaign: TrainingCampaign | null,
  events: TrainingCampaignEvent[],
  history: TrainingCampaignHistoryItem[]
): LivePageProgress[] {
  const documentNames = new Map<string, string>();
  for (const document of campaign?.documents ?? []) {
    documentNames.set(document.sourceDocumentId, document.originalFilename);
  }
  for (const item of history) {
    documentNames.set(item.sourceDocumentId, item.originalFilename);
  }

  const pages = new Map<string, LivePageProgress>();
  const ensurePage = (
    sourceDocumentId: string,
    pageNumber: number,
    originalFilename: string,
    sourcePageId?: string | null
  ): LivePageProgress => {
    const key = pageProgressKey(sourceDocumentId, pageNumber, sourcePageId) ?? `${sourceDocumentId}:page:${pageNumber}`;
    const existing = pages.get(key);
    if (existing) {
      existing.sourcePageId = existing.sourcePageId ?? sourcePageId ?? null;
      existing.originalFilename = originalFilename || existing.originalFilename;
      return existing;
    }
    const page: LivePageProgress = {
      key,
      sourceDocumentId,
      sourcePageId: sourcePageId ?? null,
      originalFilename,
      pageNumber,
      parserStatus: "waiting",
      reviewStatus: "waiting",
      candidateCount: 0,
      deterministicCandidateCount: 0,
      assistedCandidateCount: 0,
      runtimeReviewCount: 0,
      pendingReviewCount: 0,
      findingCount: 0,
      feedbackCount: 0,
      codexReviewedCount: 0,
      codexTrustedCount: 0,
      codexAppliedCount: 0,
      codexProposedCount: 0,
      codexBlockedCount: 0,
      codexRefusedCount: 0,
      events: []
    };
    pages.set(key, page);
    return page;
  };

  for (const item of history) {
    if (item.pageNumber === null || item.pageNumber === undefined) {
      continue;
    }
    const page = ensurePage(item.sourceDocumentId, item.pageNumber, item.originalFilename, item.sourcePageId);
    const previousIteration = page.historyItem?.iterationNumber ?? -1;
    if (!page.historyItem || item.iterationNumber >= previousIteration) {
      page.historyItem = item;
    }
    page.parserStatus = item.runStatus === "failed" ? "failed" : "complete";
    page.candidateCount = Math.max(page.candidateCount, item.candidateCount);
    page.deterministicCandidateCount = Math.max(page.deterministicCandidateCount, item.deterministicCandidateCount);
    page.assistedCandidateCount = Math.max(page.assistedCandidateCount, item.assistedCandidateCount);
    page.runtimeReviewCount = Math.max(page.runtimeReviewCount, item.runtimeReviewCount);
    page.pendingReviewCount = Math.max(page.pendingReviewCount, item.pendingReviewCount);
    page.findingCount = Math.max(page.findingCount, item.findingCount);
    page.feedbackCount = Math.max(page.feedbackCount, item.feedbackCount);
    page.codexReviewedCount = Math.max(page.codexReviewedCount, item.codexReviewedCount);
    page.codexTrustedCount = Math.max(page.codexTrustedCount, item.codexTrustedCount);
    page.codexAppliedCount = Math.max(page.codexAppliedCount, item.codexAppliedCount);
    page.codexProposedCount = Math.max(page.codexProposedCount, item.codexProposedCount);
    page.codexBlockedCount = Math.max(page.codexBlockedCount, item.codexBlockedCount);
    page.codexRefusedCount = Math.max(page.codexRefusedCount, item.codexRefusedCount);
    page.latestReviewAt = latestTimestamp(page.latestReviewAt, item.latestReviewAt);
    if (item.runtimeReviewCount > 0) {
      page.reviewStatus = "complete";
    } else if (item.pendingReviewCount > 0) {
      page.reviewStatus = "processing";
    }
  }

  const sortedEvents = [...events].sort((a, b) => new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime());
  for (const event of sortedEvents) {
    const pageNumber = eventPageNumber(event);
    const key = eventPageProgressKey(event);
    if (!key || !event.sourceDocumentId || pageNumber === null) {
      continue;
    }
    const originalFilename = documentNames.get(event.sourceDocumentId) ?? "Document";
    const page = ensurePage(event.sourceDocumentId, pageNumber, originalFilename, event.sourcePageId);
    const payload = objectRecord(event.payload);
    page.events.push(event);
    page.lastEventAt = latestTimestamp(page.lastEventAt, event.createdAt);
    page.lastEventMessage = event.message;
    if (event.eventType === "page_parse_started") {
      page.parserStatus = page.parserStatus === "complete" ? "complete" : "parsing";
    } else if (event.eventType === "page_artifact_written") {
      page.parserStatus = page.parserStatus === "complete" ? "complete" : "artifact";
    } else if (event.eventType === "rendered_table_extraction") {
      page.renderedTableStatus = event.status;
    } else if (event.eventType === "deterministic_candidates_written") {
      page.parserStatus = "complete";
      page.candidateCount = Math.max(page.candidateCount, recordNumber(payload, "candidateCount"));
      page.deterministicCandidateCount = Math.max(page.deterministicCandidateCount, recordNumber(payload, "candidateCount"));
    } else if (event.eventType === "runtime_review_started") {
      page.reviewStatus = page.reviewStatus === "complete" ? "complete" : "processing";
    } else if (event.eventType === "runtime_review_completed") {
      page.reviewStatus = "complete";
      page.runtimeReviewCount = Math.max(page.runtimeReviewCount, 1);
      page.findingCount = Math.max(page.findingCount, recordNumber(payload, "findingCount"));
      page.feedbackCount = Math.max(page.feedbackCount, recordNumber(payload, "feedbackCount"));
      page.latestReviewAt = latestTimestamp(page.latestReviewAt, event.createdAt);
    } else if (event.eventType === "runtime_review_failed") {
      page.reviewStatus = "failed";
    }
  }

  return [...pages.values()].sort((a, b) => {
    if (a.originalFilename !== b.originalFilename) {
      return a.originalFilename.localeCompare(b.originalFilename);
    }
    return a.pageNumber - b.pageNumber;
  });
}

function livePageMetricItems(pages: LivePageProgress[]): MetricItem[] {
  const parserComplete = pages.filter((page) => page.parserStatus === "complete").length;
  const parserActive = pages.filter((page) => page.parserStatus === "parsing" || page.parserStatus === "artifact").length;
  const reviewComplete = pages.filter((page) => page.runtimeReviewCount > 0 || page.reviewStatus === "complete").length;
  const reviewActive = pages.filter((page) => page.reviewStatus === "processing").length;
  const parserClaims = pages.reduce((sum, page) => sum + page.candidateCount, 0);
  const reviewedClaims = pages.reduce((sum, page) => sum + page.codexReviewedCount, 0);
  const trustedClaims = pages.reduce((sum, page) => sum + page.codexTrustedCount, 0);
  return [
    { label: "Pages", value: pages.length, detail: parserActive ? `${parserActive} active` : "tracked", tone: parserActive ? "info" : "neutral" },
    { label: "Parser Complete", value: parserComplete, detail: pages.length ? `of ${pages.length}` : "waiting", tone: parserComplete ? "success" : "neutral" },
    { label: "Runtime Reviewed", value: reviewComplete, detail: reviewActive ? `${reviewActive} active` : "per page", tone: reviewActive ? "info" : reviewComplete ? "success" : "neutral" },
    { label: "Parser Claims", value: parserClaims, detail: "reviewable output", tone: parserClaims ? "info" : "neutral" },
    { label: "Codex Reviewed", value: reviewedClaims, detail: parserClaims ? `of ${parserClaims}` : "waiting", tone: reviewedClaims ? "success" : "neutral" },
    { label: "Codex Trusted", value: trustedClaims, detail: parserClaims ? `of ${parserClaims}` : "waiting", tone: trustedClaims === parserClaims && parserClaims ? "success" : trustedClaims ? "warning" : "neutral" }
  ];
}

function groupCampaignHistory(history: TrainingCampaignHistoryItem[]): Array<{
  documentId: string;
  originalFilename: string;
  pages: Array<{
    pageKey: string;
    pageNumber: number | null;
    items: TrainingCampaignHistoryItem[];
  }>;
}> {
  const documents = new Map<string, { documentId: string; originalFilename: string; pages: Map<string, { pageKey: string; pageNumber: number | null; items: TrainingCampaignHistoryItem[] }> }>();
  for (const item of history) {
    let document = documents.get(item.sourceDocumentId);
    if (!document) {
      document = {
        documentId: item.sourceDocumentId,
        originalFilename: item.originalFilename,
        pages: new Map()
      };
      documents.set(item.sourceDocumentId, document);
    }
    const pageKey = item.sourcePageId ?? `${item.sourceDocumentId}:document`;
    let page = document.pages.get(pageKey);
    if (!page) {
      page = {
        pageKey,
        pageNumber: item.pageNumber ?? null,
        items: []
      };
      document.pages.set(pageKey, page);
    }
    page.items.push(item);
  }
  return [...documents.values()].map((document) => ({
    documentId: document.documentId,
    originalFilename: document.originalFilename,
    pages: [...document.pages.values()].sort((a, b) => (a.pageNumber ?? 0) - (b.pageNumber ?? 0))
  }));
}

export function CampaignConsole(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [campaigns, setCampaigns] = useState<TrainingCampaign[]>([]);
  const [campaignPage, setCampaignPage] = useState<PageState>({ current: 1, pageSize: campaignPageSize, total: 0 });
  const [selectedCampaign, setSelectedCampaign] = useState<TrainingCampaign | null>(null);
  const [campaignEvents, setCampaignEvents] = useState<TrainingCampaignEvent[]>([]);
  const [campaignHistory, setCampaignHistory] = useState<TrainingCampaignHistoryItem[]>([]);
  const [selectedHistoryItem, setSelectedHistoryItem] = useState<TrainingCampaignHistoryItem | null>(null);
  const [activityDrawerOpen, setActivityDrawerOpen] = useState(false);
  const [pageDrawerOpen, setPageDrawerOpen] = useState(false);
  const [campaignName, setCampaignName] = useState("Codex ingestion campaign");
  const [campaignQuery, setCampaignQuery] = useState("");
  const [documentQuery, setDocumentQuery] = useState("");
  const [selectedDocumentIds, setSelectedDocumentIds] = useState<string[]>([]);
  const [maxIterations, setMaxIterations] = useState(5);
  const [autoAcceptFindings, setAutoAcceptFindings] = useState(true);
  const [pollIntervalSeconds, setPollIntervalSeconds] = useState(30);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [nextDocuments, campaignResult] = await Promise.all([
        fetchDocuments({
          ...(documentQuery.trim() ? { q: documentQuery.trim() } : {}),
          limit: 50
        }),
        fetchTrainingCampaignsPage({
          ...(campaignQuery.trim() ? { q: campaignQuery.trim() } : {}),
          limit: campaignPage.pageSize,
          offset: (campaignPage.current - 1) * campaignPage.pageSize
        })
      ]);
      setDocuments(nextDocuments);
      setCampaigns(campaignResult.campaigns);
      setCampaignPage((current) => ({ ...current, total: campaignResult.pagination.total }));
      if (selectedCampaign?.id) {
        const [campaignDetail, events, history] = await Promise.all([
          fetchTrainingCampaign(selectedCampaign.id),
          fetchTrainingCampaignActivity({ campaignId: selectedCampaign.id, limit: 200 }),
          fetchTrainingCampaignHistory(selectedCampaign.id)
        ]);
        setSelectedCampaign(campaignDetail);
        setCampaignEvents(events);
        setCampaignHistory(history);
        setSelectedHistoryItem((current) => nextSelectedHistoryItem(current, history));
      }
      setLastUpdatedAt(new Date());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load campaigns");
    } finally {
      setLoading(false);
    }
  }, [campaignPage.current, campaignPage.pageSize, campaignQuery, documentQuery, selectedCampaign?.id]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    setCampaignPage((current) => current.current === 1 ? current : { ...current, current: 1 });
  }, [campaignQuery]);

  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: campaignAutoRefreshSeconds * 1000,
    onRefresh: refresh,
    paused: loading
  });

  const documentOptions = useMemo(
    () => documents.map((document) => ({
      label: `${document.originalFilename} (${document.status})`,
      value: document.id
    })),
    [documents]
  );
  const historyGroups = useMemo(() => groupCampaignHistory(campaignHistory), [campaignHistory]);
  const recentEvents = useMemo(() => [...campaignEvents].reverse().slice(0, 80), [campaignEvents]);
  const livePages = useMemo(() => buildLivePageProgress(selectedCampaign, campaignEvents, campaignHistory), [campaignEvents, campaignHistory, selectedCampaign]);
  const liveMetrics = useMemo(() => livePageMetricItems(livePages), [livePages]);
  const currentLivePage = useMemo(() => activeLivePage(livePages), [livePages]);
  const selectedHistoryEvents = useMemo(
    () => selectedHistoryItem
      ? [...campaignEvents].filter((event) => eventMatchesHistoryItem(event, selectedHistoryItem)).reverse()
      : [],
    [campaignEvents, selectedHistoryItem]
  );

  const createCampaign = async () => {
    if (!selectedDocumentIds.length) {
      message.error("Select at least one document.");
      return;
    }
    setCreating(true);
    try {
      const campaign = await createTrainingCampaign({
        name: campaignName.trim() || "Codex ingestion campaign",
        sourceDocumentIds: selectedDocumentIds,
        maxIterations,
        autoRunEnabled: true,
        autoAcceptFindings,
        pollIntervalSeconds
      });
      setSelectedCampaign(campaign);
      setCampaignEvents([]);
      setCampaignHistory([]);
      setSelectedHistoryItem(null);
      setSelectedDocumentIds([]);
      message.success("Campaign created and started");
      await refresh();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not create campaign");
    } finally {
      setCreating(false);
    }
  };

  const runCampaignAction = async (campaign: TrainingCampaign, action: "start" | "pause" | "abort") => {
    try {
      const next = action === "start"
        ? await startTrainingCampaign(campaign.id)
        : action === "pause"
        ? await pauseTrainingCampaign(campaign.id)
        : await abortTrainingCampaign(campaign.id, "Aborted from campaign console.");
      setSelectedCampaign(next);
      await refresh();
    } catch (error) {
      message.error(error instanceof Error ? error.message : `Could not ${action} campaign`);
    }
  };

  const selectCampaign = async (campaign: TrainingCampaign) => {
    setLoading(true);
    try {
      const [campaignDetail, events, history] = await Promise.all([
        fetchTrainingCampaign(campaign.id),
        fetchTrainingCampaignActivity({ campaignId: campaign.id, limit: 200 }),
        fetchTrainingCampaignHistory(campaign.id)
      ]);
      setSelectedCampaign(campaignDetail);
      setCampaignEvents(events);
      setCampaignHistory(history);
      setSelectedHistoryItem(nextSelectedHistoryItem(null, history));
      setPageDrawerOpen(false);
      setActivityDrawerOpen(false);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load campaign");
    } finally {
      setLoading(false);
    }
  };

  const openPageDetails = (item: TrainingCampaignHistoryItem) => {
    setSelectedHistoryItem(item);
    setPageDrawerOpen(true);
  };

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small" className="document-card">
        <Space wrap>
          <Button icon={<RefreshCw size={16} />} onClick={() => void refresh()} loading={loading}>Refresh</Button>
          <AutoRefreshControl
            enabled={autoRefreshEnabled}
            intervalSeconds={campaignAutoRefreshSeconds}
            lastUpdatedAt={lastUpdatedAt}
            onEnabledChange={setAutoRefreshEnabled}
            paused={loading}
            pausedReason="loading"
          />
        </Space>
      </Card>

      <div className="campaign-grid">
        <Card title="New Campaign" className="document-card" size="small">
          <Space direction="vertical" size="small" className="full-width">
            <Input value={campaignName} onChange={(event) => setCampaignName(event.target.value)} />
            <Select
              mode="multiple"
              value={selectedDocumentIds}
              options={documentOptions}
              onChange={setSelectedDocumentIds}
              onSearch={setDocumentQuery}
              showSearch
              filterOption={false}
              placeholder="Documents"
              className="full-width"
              optionFilterProp="label"
            />
            <Space wrap>
              <label className="payload-field">
                <Text type="secondary">Max iterations</Text>
                <InputNumber min={1} max={50} value={maxIterations} onChange={(value) => setMaxIterations(typeof value === "number" ? value : 5)} />
              </label>
              <label className="payload-field">
                <Text type="secondary">Poll seconds</Text>
                <InputNumber min={5} max={86400} value={pollIntervalSeconds} onChange={(value) => setPollIntervalSeconds(typeof value === "number" ? value : 30)} />
              </label>
              <Checkbox checked={autoAcceptFindings} onChange={(event) => setAutoAcceptFindings(event.target.checked)}>
                Auto-accept eligible evidence
              </Checkbox>
            </Space>
            <Button type="primary" icon={<Plus size={16} />} onClick={() => void createCampaign()} loading={creating}>
              Create and start
            </Button>
          </Space>
        </Card>

        <Card title="Campaigns" className="document-card" size="small">
          <Input
            aria-label="Search campaigns"
            value={campaignQuery}
            onChange={(event) => setCampaignQuery(event.target.value)}
            placeholder="Search campaigns"
            prefix={<Search size={16} />}
            className="search-input campaign-search"
            allowClear
          />
          {campaigns.length ? (
            <List
              loading={loading}
              dataSource={campaigns}
              pagination={{
                current: campaignPage.current,
                pageSize: campaignPage.pageSize,
                total: campaignPage.total,
                showSizeChanger: true,
                pageSizeOptions: [10, 25, 50, 100],
                onChange: (page, pageSize) => {
                  setCampaignPage({ current: page, pageSize, total: campaignPage.total });
                }
              }}
              renderItem={(campaign) => (
                <List.Item>
                  <button
                    type="button"
                    className={`review-list-button${selectedCampaign?.id === campaign.id ? " selected" : ""}`}
                    onClick={() => void selectCampaign(campaign)}
                  >
                    <Space direction="vertical" size={6} className="full-width">
                      <Space wrap>
                        <Text strong>{campaign.name}</Text>
                        <Tag color={statusColor(campaign.status)}>{campaign.status}</Tag>
                        <Tag>{campaignDocumentCount(campaign)} docs</Tag>
                        {campaignLastAction(campaign) ? <Tag>{campaignLastAction(campaign)}</Tag> : null}
                      </Space>
                      <Progress percent={campaignProgress(campaign)} status={campaignProgressStatus(campaign)} size="small" />
                      <Text type="secondary">
                        {campaign.nextActionAt ? `Next ${formatDateTime(campaign.nextActionAt)}` : "No scheduled action"}
                      </Text>
                    </Space>
                  </button>
                </List.Item>
              )}
            />
          ) : (
            <Empty description="No campaigns yet" />
          )}
        </Card>
      </div>

      {selectedCampaign ? (
        <Card
          title={selectedCampaign.name}
          className="document-card"
          extra={(
            <Space wrap>
              <Button icon={<Play size={16} />} onClick={() => void runCampaignAction(selectedCampaign, "start")}>Start</Button>
              <Button icon={<Square size={16} />} onClick={() => void runCampaignAction(selectedCampaign, "pause")}>Pause</Button>
              <Button danger icon={<X size={16} />} onClick={() => void runCampaignAction(selectedCampaign, "abort")}>Abort</Button>
            </Space>
          )}
        >
          <Space direction="vertical" size="middle" className="full-width">
            <StatusSummary
              title="Campaign State"
              status={selectedCampaign.status}
              tone={statusTone(selectedCampaign.status)}
              description={campaignStateDescription(selectedCampaign)}
              facts={[
                { label: "Autonomy", value: selectedCampaign.autoRunEnabled ? "running" : "paused" },
                { label: "Documents", value: campaignDocumentCount(selectedCampaign) },
                { label: "Iteration", value: selectedCampaign.iterations?.[0]?.iterationNumber ?? "none" },
                { label: "Last action", value: campaignLastAction(selectedCampaign) ?? "none" },
                { label: "Last action at", value: formatDateTime(campaignLastActionAt(selectedCampaign)) },
                { label: "Next action", value: formatDateTime(selectedCampaign.nextActionAt) },
                { label: "Auto-accept", value: selectedCampaign.autoAcceptFindings ? "enabled" : "disabled" },
                { label: "Poll", value: `${selectedCampaign.pollIntervalSeconds}s` },
                { label: "Max iterations", value: selectedCampaign.maxIterations }
              ]}
            />
            <Progress percent={campaignProgress(selectedCampaign)} status={campaignProgressStatus(selectedCampaign)} />
            <CampaignCompletionSummary campaign={selectedCampaign} />

            <WorkbenchSection
              title="Live Campaign Preview"
              description="Track parser, runtime review, and Codex claim review at page level."
              extra={(
                <Button icon={<Activity size={16} />} onClick={() => setActivityDrawerOpen(true)}>
                  Activity
                </Button>
              )}
            >
              <Space direction="vertical" size="small" className="full-width">
                <MetricStrip items={liveMetrics} />
                {currentLivePage ? (
                  <div className="active-page-panel" aria-live="polite">
                    <div className="active-page-heading">
                      <Space direction="vertical" size={4} className="active-page-title-block">
                        <Space wrap>
                          <span className="page-progress-title"><CircleDot size={16} />Page {currentLivePage.pageNumber}</span>
                          <Tag color="blue">Active page</Tag>
                          <Tag>{livePagePhaseLabel(currentLivePage)}</Tag>
                          <Tag>{currentLivePage.originalFilename}</Tag>
                        </Space>
                        <Text type="secondary" className="page-progress-event">
                          {currentLivePage.lastEventMessage
                            ? `${currentLivePage.lastEventMessage}${currentLivePage.lastEventAt ? ` (${formatDateTime(currentLivePage.lastEventAt)})` : ""}`
                            : currentLivePage.latestReviewAt
                            ? `Latest review ${formatDateTime(currentLivePage.latestReviewAt)}`
                            : "No page timestamp recorded"}
                        </Text>
                      </Space>
                      {currentLivePage.historyItem ? (
                        <Button size="small" icon={<Eye size={16} />} onClick={() => openPageDetails(currentLivePage.historyItem!)}>
                          Inspect
                        </Button>
                      ) : null}
                    </div>
                    <Progress percent={livePagePercent(currentLivePage)} status={livePageProgressStatus(currentLivePage)} size="small" />
                    <div className="page-progress-meta active-page-meta">
                      <span><FileText size={14} />{parserStatusLabel(currentLivePage.parserStatus)}</span>
                      <span><Bot size={14} />{reviewStatusLabel(currentLivePage.reviewStatus)}</span>
                      <span><ListChecks size={14} />Codex reviewed {currentLivePage.codexReviewedCount}/{currentLivePage.candidateCount}</span>
                      <span><CheckCircle2 size={14} />Trusted {currentLivePage.codexTrustedCount}/{currentLivePage.candidateCount}</span>
                    </div>
                  </div>
                ) : null}
                <div className="comparison-panel">
                  <Space direction="vertical" size="small" className="full-width">
                    <Space wrap>
                      <Text strong>Page Workbench</Text>
                      <Tag>{livePages.length} page(s)</Tag>
                      <Tag>{campaignEvents.length} event(s)</Tag>
                    </Space>
                    {livePages.length ? (
                      <List
                        className="campaign-page-progress-list"
                        dataSource={livePages}
                        pagination={livePages.length > 12 ? { pageSize: 12, showSizeChanger: false, size: "small" } : false}
                        renderItem={(page) => {
                          const parserTone = parserStatusTone(page.parserStatus);
                          const reviewTone = reviewStatusTone(page.reviewStatus);
                          const hasDetails = Boolean(page.historyItem);
                          const selected = Boolean(selectedHistoryItem && page.historyItem && historyItemKey(selectedHistoryItem) === historyItemKey(page.historyItem));
                          const isActivePage = currentLivePage?.key === page.key;
                          return (
                            <List.Item>
                              <button
                                type="button"
                                className={`review-list-button campaign-page-progress-button${selected ? " selected" : ""}${isActivePage ? " active-page" : ""}`}
                                onClick={() => {
                                  if (page.historyItem) {
                                    openPageDetails(page.historyItem);
                                  }
                                }}
                                disabled={!hasDetails}
                                aria-current={isActivePage ? "step" : undefined}
                                aria-label={hasDetails ? `Inspect page ${page.pageNumber}` : `Page ${page.pageNumber} details are not available yet`}
                              >
                                <div className="page-progress-heading">
                                  <Space wrap>
                                    <span className="page-progress-title"><FileText size={16} />Page {page.pageNumber}</span>
                                    {isActivePage ? <Tag color="blue">Active page</Tag> : null}
                                    <Tag>{page.originalFilename}</Tag>
                                    <Tag color={statusColor(parserTone)}>{parserStatusLabel(page.parserStatus)}</Tag>
                                    <Tag color={statusColor(reviewTone)}>{reviewStatusLabel(page.reviewStatus)}</Tag>
                                    {page.renderedTableStatus ? <Tag>tables {page.renderedTableStatus}</Tag> : null}
                                  </Space>
                                  {hasDetails ? <Eye size={16} aria-hidden="true" /> : null}
                                </div>
                                <Progress percent={livePagePercent(page)} status={livePageProgressStatus(page)} size="small" />
                                <div className="page-progress-meta">
                                  <span><CircleDot size={14} />{page.candidateCount} parser claims</span>
                                  <span><Bot size={14} />{page.runtimeReviewCount} runtime review(s)</span>
                                  <span><ListChecks size={14} />Codex reviewed {page.codexReviewedCount}/{page.candidateCount}</span>
                                  <span><CheckCircle2 size={14} />Trusted {page.codexTrustedCount}/{page.candidateCount}</span>
                                </div>
                                {page.lastEventMessage ? (
                                  <Text type="secondary" className="page-progress-event">
                                    {page.lastEventMessage} {page.lastEventAt ? `(${formatDateTime(page.lastEventAt)})` : ""}
                                  </Text>
                                ) : page.latestReviewAt ? (
                                  <Text type="secondary" className="page-progress-event">Latest review {formatDateTime(page.latestReviewAt)}</Text>
                                ) : null}
                              </button>
                            </List.Item>
                          );
                        }}
                      />
                    ) : (
                      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No page-level parser or review activity recorded yet" />
                    )}
                  </Space>
                </div>
              </Space>
            </WorkbenchSection>

            <Drawer
              title={selectedHistoryItem?.pageNumber ? `Page ${selectedHistoryItem.pageNumber} Details` : "Page Details"}
              width={980}
              open={pageDrawerOpen}
              onClose={() => setPageDrawerOpen(false)}
            >
              {selectedHistoryItem ? (
                <Space direction="vertical" size="middle" className="full-width">
                  <Space wrap>
                    <Text strong>{selectedHistoryItem.originalFilename}</Text>
                    <Tag>Loop {selectedHistoryItem.iterationNumber}</Tag>
                    <Tag color={statusColor(selectedHistoryItem.iterationStatus)}>{selectedHistoryItem.iterationStatus}</Tag>
                    {selectedHistoryItem.runStatus ? <Tag color={statusColor(selectedHistoryItem.runStatus)}>{selectedHistoryItem.runStatus}</Tag> : null}
                  </Space>
                  <div className="campaign-drawer-grid">
                    <div className="comparison-panel">
                      <Space direction="vertical" size="small" className="full-width">
                        <Space wrap>
                          <Text strong>Source Page</Text>
                          {selectedHistoryItem.parser ? <Tag>{selectedHistoryItem.parser}</Tag> : null}
                          {selectedHistoryItem.mode ? <Tag>{selectedHistoryItem.mode}</Tag> : null}
                          {selectedHistoryItem.confidence !== null && selectedHistoryItem.confidence !== undefined ? (
                            <Tag>{Math.round(selectedHistoryItem.confidence * 100)}% confidence</Tag>
                          ) : null}
                        </Space>
                        {selectedHistoryItem.imageUrl ? (
                          <Image
                            src={apiUrl(selectedHistoryItem.imageUrl)}
                            alt={selectedHistoryItem.pageNumber ? `Page ${selectedHistoryItem.pageNumber}` : selectedHistoryItem.originalFilename}
                            className="candidate-page-image"
                          />
                        ) : (
                          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No page image available" />
                        )}
                        <pre className="source-preview">{selectedHistoryItem.textPreview || "No text extracted"}</pre>
                      </Space>
                    </div>
                    <div className="comparison-panel">
                      <Space direction="vertical" size="small" className="full-width">
                        <Text strong>Review Output</Text>
                        {historyWarnings(selectedHistoryItem).length ? (
                          <Alert type="warning" showIcon message={historyWarnings(selectedHistoryItem).join(" ")} />
                        ) : null}
                        <FactDescriptions
                          columns={{ xs: 1, sm: 2, md: 2 }}
                          facts={[
                            { label: "Candidates", value: selectedHistoryItem.candidateCount },
                            { label: "Deterministic", value: selectedHistoryItem.deterministicCandidateCount },
                            { label: "LLM assisted", value: selectedHistoryItem.assistedCandidateCount },
                            { label: "Runtime reviews", value: selectedHistoryItem.runtimeReviewCount },
                            { label: "Findings", value: `${selectedHistoryItem.pendingFindingCount}/${selectedHistoryItem.findingCount} pending` },
                            { label: "Parser feedback", value: `${selectedHistoryItem.pendingFeedbackCount}/${selectedHistoryItem.feedbackCount} pending` },
                            { label: "Codex reviewed", value: selectedHistoryItem.codexReviewedCount },
                            { label: "Codex trusted", value: selectedHistoryItem.codexTrustedCount },
                            { label: "Final stamps", value: `${selectedHistoryItem.codexAppliedCount} applied, ${selectedHistoryItem.codexProposedCount} proposed` }
                          ]}
                        />
                        <Collapse
                          size="small"
                          items={[
                            {
                              key: "events",
                              label: `Page events (${selectedHistoryEvents.length})`,
                              children: selectedHistoryEvents.length ? (
                                <List
                                  size="small"
                                  dataSource={selectedHistoryEvents}
                                  renderItem={(event) => (
                                    <List.Item>
                                      <Space direction="vertical" size={4} className="full-width">
                                        <Space wrap>
                                          <Tag>{eventPhaseLabel(event.phase)}</Tag>
                                          <Tag color={eventStatusColor(event)}>{event.status}</Tag>
                                          <Tag>{event.eventType}</Tag>
                                          <Text type="secondary">{formatDateTime(event.createdAt)}</Text>
                                        </Space>
                                        <Text>{event.message}</Text>
                                        <DiagnosticJsonCollapse value={event.payload} label="Event payload" />
                                      </Space>
                                    </List.Item>
                                  )}
                                />
                              ) : (
                                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No page events recorded" />
                              )
                            }
                          ]}
                        />
                        <DiagnosticJsonCollapse value={selectedHistoryItem} label="History diagnostics" />
                      </Space>
                    </div>
                  </div>
                </Space>
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Select a page with history to inspect it" />
              )}
            </Drawer>

            <Drawer
              title="Campaign Activity"
              width={760}
              open={activityDrawerOpen}
              onClose={() => setActivityDrawerOpen(false)}
            >
              <Space direction="vertical" size="middle" className="full-width">
                <Collapse
                  defaultActiveKey={["events"]}
                  items={[
                    {
                      key: "events",
                      label: (
                        <Space wrap>
                          <Text strong>Recent events</Text>
                          <Tag>{campaignEvents.length} total</Tag>
                        </Space>
                      ),
                      children: recentEvents.length ? (
                        <List
                          size="small"
                          dataSource={recentEvents}
                          renderItem={(event) => (
                            <List.Item>
                              <Space direction="vertical" size={4} className="full-width">
                                <Space wrap>
                                  <Tag>{eventPhaseLabel(event.phase)}</Tag>
                                  <Tag color={eventStatusColor(event)}>{event.status}</Tag>
                                  <Tag>{event.eventType}</Tag>
                                  <Text type="secondary">{formatDateTime(event.createdAt)}</Text>
                                </Space>
                                <Text>{event.message}</Text>
                                {event.sourcePageId ? <Text type="secondary">Page ref {event.sourcePageId.slice(0, 8)}</Text> : null}
                                <DiagnosticJsonCollapse value={event.payload} label="Event payload" />
                              </Space>
                            </List.Item>
                          )}
                        />
                      ) : (
                        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No campaign activity recorded yet" />
                      )
                    },
                    {
                      key: "history",
                      label: (
                        <Space wrap>
                          <Text strong>Document and page history</Text>
                          <Tag>{campaignHistory.length} page iteration(s)</Tag>
                        </Space>
                      ),
                      children: historyGroups.length ? (
                        <Collapse
                          items={historyGroups.map((document) => ({
                            key: document.documentId,
                            label: (
                              <Space wrap>
                                <Text strong>{document.originalFilename}</Text>
                                <Tag>{document.pages.length} page(s)</Tag>
                              </Space>
                            ),
                            children: (
                              <Collapse
                                size="small"
                                items={document.pages.map((page) => ({
                                  key: page.pageKey,
                                  label: (
                                    <Space wrap>
                                      <Text strong>{page.pageNumber ? `Page ${page.pageNumber}` : "Document level"}</Text>
                                      <Tag>{page.items.length} loop(s)</Tag>
                                    </Space>
                                  ),
                                  children: (
                                    <List
                                      size="small"
                                      dataSource={page.items}
                                      renderItem={(item) => {
                                        const selected = selectedHistoryItem ? historyItemKey(selectedHistoryItem) === historyItemKey(item) : false;
                                        return (
                                          <List.Item>
                                            <button
                                              type="button"
                                              className={`review-list-button campaign-history-button${selected ? " selected" : ""}`}
                                              onClick={() => openPageDetails(item)}
                                            >
                                              <Space direction="vertical" size={4} className="full-width">
                                                <Space wrap>
                                                  <Tag>Loop {item.iterationNumber}</Tag>
                                                  <Tag color={statusColor(item.iterationStatus)}>{item.iterationStatus}</Tag>
                                                  {item.runStatus ? <Tag color={statusColor(item.runStatus)}>{item.runStatus}</Tag> : null}
                                                </Space>
                                                <Text>
                                                  {item.candidateCount} candidates, {item.findingCount} finding(s), Codex trusted {item.codexTrustedCount}/{item.candidateCount}
                                                </Text>
                                              </Space>
                                            </button>
                                          </List.Item>
                                        );
                                      }}
                                    />
                                  )
                                }))}
                              />
                            )
                          }))}
                        />
                      ) : (
                        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No page history recorded yet" />
                      )
                    }
                  ]}
                />
              </Space>
            </Drawer>

            <WorkbenchSection title="Current Gate Results" description="These counters explain why the campaign can pass, wait, or block.">
              <MetricStrip items={campaignMetricItems(selectedCampaign)} />
              <BlockerList blockers={campaignBlockers(selectedCampaign)} emptyText="No campaign blockers recorded for the latest iteration." />
            </WorkbenchSection>

            <WorkbenchSection title="Acceptance Gates" description="Effective defaults are shown when the campaign has no override.">
              <MetricStrip items={acceptanceCriteriaItems(selectedCampaign)} />
            </WorkbenchSection>

            <List
              header="Documents"
              dataSource={currentCampaignMetrics(selectedCampaign)}
              locale={{ emptyText: "No metrics recorded yet" }}
              renderItem={(metric) => (
                <List.Item>
                  <Space direction="vertical" size={4} className="full-width">
                    <Space wrap>
                      <Text strong>{metric.originalFilename ?? metric.sourceDocumentId}</Text>
                      <Tag color={statusColor(metric.status)}>{metric.status}</Tag>
                      <Tag>{metric.pagesReviewed}/{metric.pagesTotal} pages reviewed</Tag>
                      <Tag>{metric.totalCandidateCount} parser claims</Tag>
                      <Tag color={metricNumber(metric, "codexTrustedClaimCount") === parserClaimCount(metric) ? "green" : "gold"}>
                        Codex trusted {metricNumber(metric, "codexTrustedClaimCount")}/{parserClaimCount(metric)}
                      </Tag>
                      {metricNumber(metric, "unreviewedParserClaimCount") > 0 ? (
                        <Tag color="gold">{metricNumber(metric, "unreviewedParserClaimCount")} awaiting Codex</Tag>
                      ) : null}
                      {metricNumber(metric, "untrustedParserClaimCount") - metricNumber(metric, "unreviewedParserClaimCount") > 0 ? (
                        <Tag color="red">
                          {metricNumber(metric, "untrustedParserClaimCount") - metricNumber(metric, "unreviewedParserClaimCount")} not trusted
                        </Tag>
                      ) : null}
                      {metricNumber(metric, "codexProposedCount") > 0 ? <Tag>{metricNumber(metric, "codexProposedCount")} final stamp pending</Tag> : null}
                      {metricNumber(metric, "codexAppliedCount") > 0 ? <Tag color="green">{metricNumber(metric, "codexAppliedCount")} inserted</Tag> : null}
                      {metricNumber(metric, "codexFeedbackItems") > 0 ? <Tag color="blue">{metricNumber(metric, "codexFeedbackItems")} parser feedback</Tag> : null}
                      {metricString(metric, "parserVersion") ? <Tag>{metricString(metric, "parserVersion")}</Tag> : null}
                      {metric.passed ? <Tag color="green">passed</Tag> : null}
                    </Space>
                    {parserPatchGateReason(metric) ? (
                      <Text type="secondary">{parserPatchGateReason(metric)}</Text>
                    ) : null}
                    {metricBlockers(metric).length ? (
                      <Text type="secondary">{metricBlockers(metric).join("; ")}</Text>
                    ) : null}
                    <FactDescriptions
                      columns={{ xs: 1, sm: 2, md: 4 }}
                      facts={[
                        { label: "Run", value: metric.ingestionRunId ?? "none" },
                        { label: "Routes", value: metric.routeCandidateCount },
                        { label: "Duplicates", value: metric.duplicateCandidateCount },
                        { label: "Runtime failures", value: metric.reviewFailures },
                        { label: "High findings", value: metric.highFindings },
                        { label: "Medium critical", value: metric.mediumCriticalFindings },
                        { label: "Route-table gaps", value: metric.routeTablePagesWithoutRoutes },
                        { label: "Reviewed by Codex", value: metricNumber(metric, "codexReviewedClaimCount") }
                      ]}
                    />
                    <Progress percent={metricProgress(metric)} status={metric.passed ? "success" : metric.status === "failed" || metric.status === "blocked" ? "exception" : "active"} size="small" />
                    <DiagnosticJsonCollapse value={metricDiagnostic(metric)} label="Metric diagnostics" />
                  </Space>
                </List.Item>
              )}
            />

            {selectedCampaign.iterations?.length ? (
              <WorkbenchSection title="Iteration Timeline" description="Newest iterations are shown first.">
                <WorkbenchTimeline
                  items={selectedCampaign.iterations.slice(0, 8).map((iteration) => {
                    const summary = objectRecord(iteration.summary);
                    const blockers = recordStringArray(summary, "blockers");
                    return {
                      key: iteration.id,
                      label: `#${iteration.iterationNumber}`,
                      tone: statusTone(iteration.status),
                      children: (
                        <Space direction="vertical" size={4} className="full-width">
                          <Space wrap>
                            <Tag color={statusColor(iteration.status)}>{iteration.status}</Tag>
                            {iteration.parserVersion ? <Tag>{iteration.parserVersion}</Tag> : null}
                            <Text type="secondary">
                              {formatDateTime(iteration.startedAt)} - {formatDateTime(iteration.completedAt)}
                            </Text>
                          </Space>
                          <MetricStrip
                            items={[
                              { label: "Passed", value: recordNumber(summary, "passedDocuments"), tone: "success" },
                              { label: "Awaiting Codex", value: recordNumber(summary, "awaitingCodexDocuments"), tone: "warning" },
                              { label: "Awaiting Patch", value: recordNumber(summary, "awaitingParserPatchDocuments"), tone: "warning" },
                              { label: "Blocked", value: recordNumber(summary, "blockedDocuments") + recordNumber(summary, "failedDocuments"), tone: "danger" }
                            ]}
                          />
                          {blockers.length ? <BlockerList blockers={blockers} title="Iteration blockers" /> : null}
                          <DiagnosticJsonCollapse value={iteration.summary} label="Iteration summary JSON" />
                        </Space>
                      )
                    };
                  })}
                />
              </WorkbenchSection>
            ) : null}
          </Space>
        </Card>
      ) : null}
    </Space>
  );
}
