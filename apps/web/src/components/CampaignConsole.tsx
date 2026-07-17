import { Button, Card, Checkbox, Descriptions, Empty, Input, InputNumber, List, Progress, Select, Space, Tag, Typography, message } from "antd";
import { Play, Plus, RefreshCw, Search, Square, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  abortTrainingCampaign,
  createTrainingCampaign,
  fetchDocuments,
  fetchTrainingCampaign,
  fetchTrainingCampaignsPage,
  pauseTrainingCampaign,
  startTrainingCampaign,
  type SourceDocument,
  type TrainingCampaign,
  type TrainingCampaignMetric
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";

const { Text } = Typography;
const campaignAutoRefreshSeconds = 10;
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

export function CampaignConsole(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [campaigns, setCampaigns] = useState<TrainingCampaign[]>([]);
  const [campaignPage, setCampaignPage] = useState<PageState>({ current: 1, pageSize: campaignPageSize, total: 0 });
  const [selectedCampaign, setSelectedCampaign] = useState<TrainingCampaign | null>(null);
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
        setSelectedCampaign(await fetchTrainingCampaign(selectedCampaign.id));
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
      setSelectedCampaign(await fetchTrainingCampaign(campaign.id));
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
                      </Space>
                      <Progress percent={campaignProgress(campaign)} status={campaignProgressStatus(campaign)} size="small" />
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
            <Progress percent={campaignProgress(selectedCampaign)} status={campaignProgressStatus(selectedCampaign)} />
            <Descriptions size="small" column={{ xs: 1, sm: 2, md: 4 }}>
              <Descriptions.Item label="Status"><Tag color={statusColor(selectedCampaign.status)}>{selectedCampaign.status}</Tag></Descriptions.Item>
              <Descriptions.Item label="Autonomy">{selectedCampaign.autoRunEnabled ? "running" : "paused"}</Descriptions.Item>
              <Descriptions.Item label="Iteration">{selectedCampaign.iterations?.[0]?.iterationNumber ?? "none"}</Descriptions.Item>
              <Descriptions.Item label="Next action">{selectedCampaign.nextActionAt ?? "none"}</Descriptions.Item>
              <Descriptions.Item label="Auto-accept">{selectedCampaign.autoAcceptFindings ? "enabled" : "disabled"}</Descriptions.Item>
              <Descriptions.Item label="Poll">{selectedCampaign.pollIntervalSeconds}s</Descriptions.Item>
              <Descriptions.Item label="Error">{selectedCampaign.autonomousError ?? "none"}</Descriptions.Item>
            </Descriptions>
            {campaignParserPatchGateReason(selectedCampaign) ? (
              <Text type="secondary">{campaignParserPatchGateReason(selectedCampaign)}</Text>
            ) : null}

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
                    <Progress percent={metricProgress(metric)} status={metric.passed ? "success" : metric.status === "failed" || metric.status === "blocked" ? "exception" : "active"} size="small" />
                  </Space>
                </List.Item>
              )}
            />
          </Space>
        </Card>
      ) : null}
    </Space>
  );
}
