import { Alert, Button, Card, Checkbox, Collapse, Descriptions, Empty, Image, Input, InputNumber, List, Progress, Select, Space, Tag, Typography, message } from "antd";
import { Play, Plus, RefreshCw, Search, Square, X } from "lucide-react";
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
  type MetricItem
} from "./Workbench";

const { Text } = Typography;
const campaignAutoRefreshSeconds = 2;
const campaignPageSize = 25;

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

function metricProgress(metric: TrainingCampaignMetric): number {
  if (["passed", "failed", "blocked"].includes(metric.status)) {
    return 100;
  }
  if (metric.status === "awaiting_codex" || metric.status === "awaiting_parser_patch") {
    return 85;
  }
  if (metric.status === "queued" || metric.status === "pending") {
    return 5;
  }
  if (metric.pagesTotal > 0) {
    return Math.min(95, Math.max(15, Math.round((metric.pagesReviewed / metric.pagesTotal) * 100)));
  }
  return metric.status === "processing" ? 35 : 0;
}

function campaignProgress(campaign: TrainingCampaign): number {
  const metrics = campaign.metrics ?? [];
  if (campaign.status === "passed" || campaign.status === "failed" || campaign.status === "cancelled") {
    return 100;
  }
  if (metrics.length) {
    return Math.round(metrics.reduce((sum, metric) => sum + metricProgress(metric), 0) / metrics.length);
  }
  if (campaign.currentIterationId) {
    return 10;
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
      return "green";
    case "failed":
    case "blocked":
    case "cancelled":
      return "red";
    case "running":
    case "processing":
      return "blue";
    case "awaiting_codex":
    case "awaiting_parser_patch":
      return "gold";
    case "queued":
      return "purple";
    default:
      return "default";
  }
}

function metricNumber(metric: TrainingCampaignMetric, key: keyof TrainingCampaignMetric): number {
  const direct = metric[key];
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

function metricString(metric: TrainingCampaignMetric, key: keyof TrainingCampaignMetric): string | null {
  const direct = metric[key];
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
  const metrics = campaign.metrics ?? [];
  const passed = recordNumber(summary, "passedDocuments") || metrics.filter((metric) => metric.status === "passed").length;
  const awaitingCodex = recordNumber(summary, "awaitingCodexDocuments") || metrics.filter((metric) => metric.status === "awaiting_codex").length;
  const awaitingParserPatch = recordNumber(summary, "awaitingParserPatchDocuments") || metrics.filter((metric) => metric.status === "awaiting_parser_patch").length;
  const blocked = recordNumber(summary, "blockedDocuments") + recordNumber(summary, "failedDocuments")
    || metrics.filter((metric) => ["blocked", "failed"].includes(metric.status)).length;

  return [
    { label: "Documents", value: campaign.documentCount, tone: "neutral" },
    { label: "Passed", value: passed, tone: passed ? "success" : "neutral" },
    { label: "Awaiting Codex", value: awaitingCodex, tone: awaitingCodex ? "warning" : "neutral" },
    { label: "Awaiting Patch", value: awaitingParserPatch, tone: awaitingParserPatch ? "warning" : "neutral" },
    { label: "Blocked / Failed", value: blocked, tone: blocked ? "danger" : "neutral" },
    { label: "Parser Feedback", value: recordNumber(summary, "codexFeedbackItems"), tone: recordNumber(summary, "codexFeedbackItems") ? "info" : "neutral" }
  ];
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
        setSelectedHistoryItem((current) => {
          if (!current) {
            return history[0] ?? null;
          }
          const key = historyItemKey(current);
          return history.find((item) => historyItemKey(item) === key) ?? history[0] ?? null;
        });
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
      setSelectedHistoryItem(history[0] ?? null);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load campaign");
    } finally {
      setLoading(false);
    }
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
                        <Tag>{campaign.documentCount} docs</Tag>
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

            <WorkbenchSection
              title="Live Campaign Preview"
              description="Watch parser, runtime review, Codex review, and patch activity as campaign loops progress."
            >
              <div className="campaign-live-grid">
                <div className="comparison-panel">
                  <Space direction="vertical" size="small" className="full-width">
                    <Space wrap>
                      <Text strong>Activity</Text>
                      <Tag>{campaignEvents.length} event(s)</Tag>
                    </Space>
                    {recentEvents.length ? (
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
                    )}
                  </Space>
                </div>
                <div className="comparison-panel">
                  <Space direction="vertical" size="small" className="full-width">
                    <Space wrap>
                      <Text strong>Document and page history</Text>
                      <Tag>{campaignHistory.length} page iteration(s)</Tag>
                    </Space>
                    {historyGroups.length ? (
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
                                            onClick={() => setSelectedHistoryItem(item)}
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
                    )}
                  </Space>
                </div>
              </div>
              {selectedHistoryItem ? (
                <div className="campaign-selected-output">
                  <div className="review-comparison-grid">
                    <div className="comparison-panel">
                      <Space direction="vertical" size="small" className="full-width">
                        <Space wrap>
                          <Text strong>{selectedHistoryItem.pageNumber ? `Page ${selectedHistoryItem.pageNumber}` : selectedHistoryItem.originalFilename}</Text>
                          <Tag>Loop {selectedHistoryItem.iterationNumber}</Tag>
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
                        <Space wrap>
                          <Text strong>Output for loop {selectedHistoryItem.iterationNumber}</Text>
                          <Tag>{selectedHistoryItem.parser ?? "unknown parser"}</Tag>
                          {selectedHistoryItem.mode ? <Tag>{selectedHistoryItem.mode}</Tag> : null}
                          {selectedHistoryItem.confidence !== null && selectedHistoryItem.confidence !== undefined ? (
                            <Tag>{Math.round(selectedHistoryItem.confidence * 100)}% confidence</Tag>
                          ) : null}
                        </Space>
                        {historyWarnings(selectedHistoryItem).length ? (
                          <Alert type="warning" showIcon message={historyWarnings(selectedHistoryItem).join(" ")} />
                        ) : null}
                        <FactDescriptions
                          columns={{ xs: 1, sm: 2, md: 3 }}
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
                        <DiagnosticJsonCollapse value={selectedHistoryItem} label="History diagnostics" />
                      </Space>
                    </div>
                  </div>
                </div>
              ) : null}
            </WorkbenchSection>

            <WorkbenchSection title="Current Gate Results" description="These counters explain why the campaign can pass, wait, or block.">
              <MetricStrip items={campaignMetricItems(selectedCampaign)} />
              <BlockerList blockers={campaignBlockers(selectedCampaign)} emptyText="No campaign blockers recorded for the latest iteration." />
            </WorkbenchSection>

            <WorkbenchSection title="Acceptance Gates" description="Effective defaults are shown when the campaign has no override.">
              <MetricStrip items={acceptanceCriteriaItems(selectedCampaign)} />
            </WorkbenchSection>

            <List
              header="Documents"
              dataSource={selectedCampaign.metrics ?? []}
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
