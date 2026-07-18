import { Button, Card, Empty, List, Space, Tag, Typography, message } from "antd";
import { BrainCircuit, FileText, GitBranch, RefreshCw, Settings, ShieldCheck } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  fetchAutoPatchRunsPage,
  fetchCandidatesPage,
  fetchCodexCandidateDecisionProposalsPage,
  fetchDocumentsPage,
  fetchParserGapsPage,
  fetchRuntimeReviewsPage,
  fetchRuntimeSettings,
  fetchTailscaleStatus,
  fetchTrainingCampaignsPage,
  type AutoPatchRun,
  type CandidateEntity,
  type CodexCandidateDecisionProposal,
  type ParserGapListItem,
  type RuntimeReviewListItem,
  type RuntimeSettingsResponse,
  type SourceDocument,
  type TailscaleStatusResponse,
  type TrainingCampaign
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";
import { MetricStrip, StatusSummary, WorkbenchSection, formatDateTime, statusColor, statusTone, toneColor, type MetricItem, type WorkbenchTone } from "./Workbench";

const { Text } = Typography;
const attentionAutoRefreshSeconds = 15;
const attentionLimit = 12;

interface AttentionItem {
  id: string;
  title: string;
  kind: string;
  status: string;
  tone: WorkbenchTone;
  reason: string;
  actionLabel: string;
  tab: string;
  context?: string | undefined;
  tags?: string[] | undefined;
  updatedAt?: string | null | undefined;
}

interface AttentionSnapshot {
  activeDocuments: SourceDocument[];
  failedDocuments: SourceDocument[];
  pendingCandidates: CandidateEntity[];
  finalStampProposals: CodexCandidateDecisionProposal[];
  runtimeReviews: RuntimeReviewListItem[];
  parserGaps: ParserGapListItem[];
  campaigns: TrainingCampaign[];
  patchRuns: AutoPatchRun[];
  settings: RuntimeSettingsResponse | null;
  tailscale: TailscaleStatusResponse | null;
}

function latestRun(document: SourceDocument): SourceDocument["ingestionRuns"][number] | undefined {
  return document.ingestionRuns[0];
}

function isSafetySensitive(candidate: CandidateEntity): boolean {
  return candidate.entityType === "access_note" || candidate.entityType === "hazard_note";
}

function candidateLabel(candidate: CandidateEntity): string {
  return candidate.displayName?.trim() || `${candidate.entityType} parser claim`;
}

function campaignLastAction(campaign: TrainingCampaign): string | null {
  const action = campaign.autonomousState?.lastAction;
  return typeof action === "string" && action.trim() ? action : null;
}

function attentionItems(snapshot: AttentionSnapshot): AttentionItem[] {
  const activeDocuments = snapshot.activeDocuments.map((document) => {
    const run = latestRun(document);
    const status = run?.status ?? document.status;
    return {
      id: `document-active-${document.id}`,
      title: document.originalFilename,
      kind: "Guide ingestion",
      status,
      tone: statusTone(status),
      context: `${document.pageCount} pages, ${document.candidateCount} candidates emitted`,
      reason: status === "queued" ? "This guide is waiting for ingestion." : "This guide is being ingested; candidates are not ready for review yet.",
      actionLabel: "Open guides",
      tab: "documents",
      updatedAt: run?.completedAt ?? run?.startedAt ?? run?.createdAt ?? document.updatedAt
    } satisfies AttentionItem;
  });

  const failedDocuments = snapshot.failedDocuments.map((document) => {
    const run = latestRun(document);
    return {
      id: `document-failed-${document.id}`,
      title: document.originalFilename,
      kind: "Guide ingestion",
      status: run?.status ?? document.status,
      tone: "danger",
      context: `${document.pageCount} pages, ${document.candidateCount} candidates emitted`,
      reason: run?.errorMessage?.trim() || "The latest ingestion run did not complete.",
      actionLabel: "Inspect guide",
      tab: "documents",
      updatedAt: run?.completedAt ?? run?.startedAt ?? run?.createdAt ?? document.updatedAt
    } satisfies AttentionItem;
  });

  const pendingCandidates = snapshot.pendingCandidates.map((candidate) => {
    const safetySensitive = isSafetySensitive(candidate);
    return {
      id: `candidate-${candidate.id}`,
      title: candidateLabel(candidate),
      kind: safetySensitive ? "Safety-sensitive parser claim" : "Parser claim",
      status: candidate.reviewState,
      tone: safetySensitive ? "danger" : "warning",
      context: `${candidate.sourceDocument.originalFilename}${candidate.sourcePage ? `, page ${candidate.sourcePage.pageNumber}` : ""}`,
      reason: safetySensitive
        ? "Access and hazard notes must be explicitly reviewed before promotion."
        : "The parser claim needs reviewer triage before it can move through Codex verification.",
      actionLabel: "Open runtime reviews",
      tab: "llm-review",
      tags: [candidate.entityType],
      updatedAt: candidate.updatedAt
    } satisfies AttentionItem;
  });

  const finalStamp = snapshot.finalStampProposals.map((proposal) => ({
    id: `proposal-${proposal.id}`,
    title: candidateLabel(proposal.candidate),
    kind: "Final stamp",
    status: proposal.status,
    tone: proposal.riskClass === "low" && !proposal.requiresHuman ? "warning" : "danger",
    context: `${proposal.candidate.sourceDocument.originalFilename}${proposal.candidate.sourcePage ? `, page ${proposal.candidate.sourcePage.pageNumber}` : ""}`,
    reason: proposal.requiresHuman
      ? "Codex produced a proposal that requires human final approval before insertion."
      : "Codex produced a low-risk proposal that still needs an explicit final stamp.",
    actionLabel: "Final stamp",
    tab: "codex",
    tags: [proposal.appliedDecision, `${proposal.riskClass} risk`],
    updatedAt: proposal.finalizedAt ?? proposal.createdAt
  } satisfies AttentionItem));

  const runtimeReviews = snapshot.runtimeReviews.map((review) => ({
    id: `runtime-review-${review.id}`,
    title: review.sourceDocument.originalFilename,
    kind: "Runtime review",
    status: review.status,
    tone: review.pendingFindingCount > 0 ? "danger" : "warning",
    context: review.sourcePage ? `Page ${review.sourcePage.pageNumber}` : "Document review",
    reason: `${review.pendingFindingCount} finding(s) and ${review.pendingFeedbackCount} parser feedback item(s) need a decision.`,
    actionLabel: "Open review",
    tab: "llm-review",
    tags: [review.promptVersion],
    updatedAt: review.updatedAt
  } satisfies AttentionItem));

  const parserGaps = snapshot.parserGaps.map((gap) => ({
    id: `parser-gap-${gap.id}`,
    title: gap.summary,
    kind: "Parser gap",
    status: gap.status,
    tone: gap.severity === "high" ? "danger" : "warning",
    context: `${gap.acceptedCount} accepted across ${gap.sourceDocumentCount} documents`,
    reason: gap.eligibility.reasons.length
      ? gap.eligibility.reasons.join("; ")
      : "This gap meets the thresholds for automatic patch branch generation.",
    actionLabel: "Open gap",
    tab: "parser-gaps",
    tags: [gap.component, gap.severity],
    updatedAt: gap.updatedAt
  } satisfies AttentionItem));

  const campaigns = snapshot.campaigns
    .filter((campaign) => ["running", "blocked", "failed"].includes(campaign.status))
    .map((campaign) => ({
      id: `campaign-${campaign.id}`,
      title: campaign.name,
      kind: "Campaign",
      status: campaign.status,
      tone: campaign.status === "blocked" || campaign.status === "failed" ? "danger" : "info",
      context: `${campaign.documentCount} documents${campaignLastAction(campaign) ? `, last action ${campaignLastAction(campaign)}` : ""}`,
      reason: campaign.autonomousError?.trim()
        || (campaign.autoRunEnabled ? "Automation is active; inspect current blockers and next scheduled action." : "Automation is paused for this campaign."),
      actionLabel: "Open campaign",
      tab: "campaigns",
      tags: campaign.nextActionAt ? [`next ${formatDateTime(campaign.nextActionAt)}`] : undefined,
      updatedAt: campaign.lastAutonomousRunAt ?? campaign.nextActionAt
    } satisfies AttentionItem));

  const patchRuns = snapshot.patchRuns.map((run) => ({
    id: `patch-run-${run.id}`,
    title: run.branchName,
    kind: "Parser patch",
    status: run.status,
    tone: run.riskLevel === "high" || run.errorMessage ? "danger" : "warning",
    context: run.changedFilePaths.length ? `${run.changedFilePaths.length} changed file(s)` : run.baseBranch,
    reason: run.errorMessage?.trim() || run.triggerReason?.trim() || "A parser patch run needs operator attention.",
    actionLabel: "Open patches",
    tab: "parser-gaps",
    tags: [`${run.riskLevel} risk`, run.deploymentStatus],
    updatedAt: run.updatedAt
  } satisfies AttentionItem));

  return [
    ...failedDocuments,
    ...pendingCandidates,
    ...finalStamp,
    ...runtimeReviews,
    ...parserGaps,
    ...campaigns,
    ...patchRuns,
    ...activeDocuments
  ].slice(0, 40);
}

function statusDescription(snapshot: AttentionSnapshot): string {
  if (snapshot.settings?.effective.automation.safeModeEnabled) {
    return snapshot.settings.effective.automation.safeModeReason?.trim() || "Automation safe mode is enabled.";
  }
  if (snapshot.tailscale?.state && snapshot.tailscale.state !== "connected") {
    return `Tailscale is ${snapshot.tailscale.state}; remote access may need attention.`;
  }
  return "Automation is active; review queues still require explicit human decisions.";
}

export function AttentionDashboard(props: {
  active?: boolean;
  onOpenTab?: (tab: string) => void;
}): JSX.Element {
  const active = props.active ?? true;
  const [snapshot, setSnapshot] = useState<AttentionSnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [
        activeDocuments,
        failedDocuments,
        pendingCandidates,
        finalStampProposals,
        runtimeReviews,
        parserGaps,
        campaigns,
        patchRuns,
        settingsResult,
        tailscale
      ] = await Promise.all([
        fetchDocumentsPage({ runStatus: "active", limit: attentionLimit }),
        fetchDocumentsPage({ runStatus: "failed", limit: attentionLimit }),
        fetchCandidatesPage({ state: "pending", limit: attentionLimit }),
        fetchCodexCandidateDecisionProposalsPage({ status: "proposed", limit: attentionLimit }),
        fetchRuntimeReviewsPage({ status: "pending", limit: attentionLimit }),
        fetchParserGapsPage({ status: "eligible", limit: attentionLimit }),
        fetchTrainingCampaignsPage({ status: "all", limit: attentionLimit }),
        fetchAutoPatchRunsPage({ status: "patch_required", limit: attentionLimit }),
        fetchRuntimeSettings(),
        fetchTailscaleStatus()
      ]);
      setSnapshot({
        activeDocuments: activeDocuments.documents,
        failedDocuments: failedDocuments.documents,
        pendingCandidates: pendingCandidates.candidates,
        finalStampProposals: finalStampProposals.proposals,
        runtimeReviews: runtimeReviews.reviews,
        parserGaps: parserGaps.gaps,
        campaigns: campaigns.campaigns,
        patchRuns: patchRuns.runs,
        settings: settingsResult,
        tailscale
      });
      setLastUpdatedAt(new Date());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load attention dashboard");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: attentionAutoRefreshSeconds * 1000,
    onRefresh: refresh,
    paused: loading
  });

  const items = useMemo(() => snapshot ? attentionItems(snapshot) : [], [snapshot]);
  const metrics = useMemo<MetricItem[]>(() => {
    if (!snapshot) {
      return [];
    }
    const safetyClaims = snapshot.pendingCandidates.filter(isSafetySensitive).length;
    return [
      { label: "Attention Items", value: items.length, tone: items.length ? "warning" : "success" },
      { label: "Safety Claims", value: safetyClaims, tone: safetyClaims ? "danger" : "success" },
      { label: "Final Stamps", value: snapshot.finalStampProposals.length, tone: snapshot.finalStampProposals.length ? "warning" : "success" },
      { label: "Runtime Findings", value: snapshot.runtimeReviews.reduce((sum, review) => sum + review.pendingFindingCount, 0), tone: "warning" },
      { label: "Parser Gaps", value: snapshot.parserGaps.length, tone: snapshot.parserGaps.length ? "warning" : "success" },
      { label: "Active Campaigns", value: snapshot.campaigns.filter((campaign) => campaign.status === "running").length, tone: "info" }
    ];
  }, [items.length, snapshot]);

  const automationStatus = snapshot?.settings?.effective.automation.safeModeEnabled ? "paused" : "active";
  const automationTone = snapshot?.settings?.effective.automation.safeModeEnabled ? "danger" : "success";

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small" className="document-card">
        <Space wrap>
          <Button icon={<RefreshCw size={16} />} onClick={() => void refresh()} loading={loading}>Refresh</Button>
          <AutoRefreshControl
            enabled={autoRefreshEnabled}
            intervalSeconds={attentionAutoRefreshSeconds}
            lastUpdatedAt={lastUpdatedAt}
            onEnabledChange={setAutoRefreshEnabled}
            paused={loading}
            pausedReason="loading"
          />
        </Space>
      </Card>

      <div className="attention-grid">
        <Card className="document-card" title="Attention Queue" loading={loading}>
          <Space direction="vertical" size="middle" className="full-width">
            <StatusSummary
              title="Operational State"
              status={automationStatus}
              tone={automationTone}
              description={snapshot ? statusDescription(snapshot) : "Loading current queues and automation settings."}
              facts={[
                { label: "Tailscale", value: <Tag color={statusColor(snapshot?.tailscale?.state ?? "unknown")}>{snapshot?.tailscale?.state ?? "unknown"}</Tag> },
                { label: "Auto patch", value: snapshot?.settings?.effective.autoPatch.enabled ? "enabled" : "disabled" },
                { label: "Budget", value: `${snapshot?.settings?.effective.llm.dailyBudgetEur ?? "-"} EUR/day` }
              ]}
            />
            {metrics.length ? <MetricStrip items={metrics} /> : null}
            {items.length ? (
              <List
                dataSource={items}
                renderItem={(item) => (
                  <List.Item>
                    <div className={`attention-item attention-item-${item.tone}`}>
                      <Space direction="vertical" size={6} className="full-width">
                        <div className="attention-heading">
                          <Text strong>{item.title}</Text>
                          <Tag color={toneColor(item.tone)}>{item.kind}</Tag>
                          <Tag color={statusColor(item.status)}>{item.status}</Tag>
                          {item.tags?.map((tag) => <Tag key={tag}>{tag}</Tag>)}
                        </div>
                        {item.context ? <Text type="secondary">{item.context}</Text> : null}
                        <Text>{item.reason}</Text>
                        <Space wrap>
                          <Button size="small" type="primary" onClick={() => props.onOpenTab?.(item.tab)}>
                            {item.actionLabel}
                          </Button>
                          {item.updatedAt ? <Text type="secondary">Updated {formatDateTime(item.updatedAt)}</Text> : null}
                        </Space>
                      </Space>
                    </div>
                  </List.Item>
                )}
              />
            ) : (
              <Empty description="No attention items in the current queues" />
            )}
          </Space>
        </Card>

        <Card className="document-card" title="Primary Workflows">
          <WorkbenchSection title="Review Boundary" description="Extraction output is evidence until a reviewer or final-stamp decision promotes it.">
            <Space direction="vertical" className="full-width">
              <Button icon={<FileText size={16} />} onClick={() => props.onOpenTab?.("documents")}>Guides and extracted pages</Button>
              <Button icon={<BrainCircuit size={16} />} onClick={() => props.onOpenTab?.("llm-review")}>Runtime page reviews</Button>
              <Button icon={<ShieldCheck size={16} />} onClick={() => props.onOpenTab?.("codex")}>Codex final stamp</Button>
              <Button icon={<GitBranch size={16} />} onClick={() => props.onOpenTab?.("parser-gaps")}>Parser gaps and patches</Button>
              <Button icon={<Settings size={16} />} onClick={() => props.onOpenTab?.("settings")}>Runtime settings and health</Button>
            </Space>
          </WorkbenchSection>
        </Card>
      </div>
    </Space>
  );
}
