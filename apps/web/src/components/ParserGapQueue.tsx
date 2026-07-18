import { Alert, Button, Card, Empty, Input, List, Select, Space, Tag, Typography, message } from "antd";
import { Check, GitBranch, Plus, RefreshCw, Search, ShieldAlert, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  approveAutoPatchRunAutoMerge,
  cancelAutoPatchRun,
  createParserGapPatchRun,
  fetchAutoPatchMetrics,
  fetchParserGap,
  fetchParserGapsPage,
  requestAutoPatchRollback,
  refreshParserGaps,
  updateParserGapStatus,
  type AutoPatchMetrics,
  type AutoPatchRun,
  type ParserGapDetail,
  type ParserGapEvidenceItem,
  type ParserGapListItem,
  type ParserGapManualStatus
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";
import { DiagnosticJsonCollapse, MetricStrip, type MetricItem, type WorkbenchTone } from "./Workbench";

const { Text } = Typography;
const parserGapAutoRefreshSeconds = 10;
const parserGapPageSize = 25;

interface RefreshOptions {
  silent?: boolean;
}

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

const statusOptions = [
  { label: "Eligible", value: "eligible" },
  { label: "Collecting", value: "collecting" },
  { label: "Patching", value: "patching" },
  { label: "PR Opened", value: "pr_opened" },
  { label: "Merged", value: "merged" },
  { label: "Rejected", value: "rejected" },
  { label: "Superseded", value: "superseded" },
  { label: "All", value: "all" }
];

function severityColor(severity: string): string {
  switch (severity) {
    case "high":
      return "red";
    case "medium":
      return "gold";
    default:
      return "blue";
  }
}

function statusColor(status: string): string {
  switch (status) {
    case "eligible":
    case "merged":
    case "implemented":
    case "accepted":
    case "useful":
    case "verified":
    case "superseded":
    case "rolled_back":
      return "green";
    case "rejected":
    case "ignored":
    case "failed":
      return "red";
    case "patching":
    case "pr_opened":
    case "queued":
    case "claimed":
    case "fixtures_generated":
    case "verifying":
    case "patched":
    case "auto_merge_queued":
    case "rollback_queued":
      return "purple";
    case "patch_required":
      return "orange";
    default:
      return "default";
  }
}

function riskColor(risk: string): string {
  switch (risk) {
    case "low":
      return "green";
    case "high":
      return "red";
    default:
      return "gold";
  }
}

function canCancelPatchRun(run: AutoPatchRun): boolean {
  return !["verified", "pr_opened", "merged", "rolled_back", "failed", "cancelled"].includes(run.status);
}

function canApproveAutoMerge(run: AutoPatchRun): boolean {
  return Boolean(run.commitSha) && run.riskLevel === "low" && !run.approvedForAutoMerge && ["verified", "pr_opened"].includes(run.status);
}

function canRequestRollback(run: AutoPatchRun): boolean {
  return Boolean(run.commitSha) && ["verified", "pr_opened", "merged"].includes(run.status);
}

function JsonBlock(props: { value: unknown }): JSX.Element | null {
  if (props.value === undefined || props.value === null) {
    return null;
  }
  return <pre className="review-json-block">{JSON.stringify(props.value, null, 2)}</pre>;
}

function hasObjectFields(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) && Object.keys(value).length > 0;
}

function reportStatus(value: unknown): { value: string; tone: WorkbenchTone } {
  if (!hasObjectFields(value)) {
    return { value: "not recorded", tone: "neutral" };
  }
  const status = value.status;
  if (typeof status === "string" && status.trim()) {
    if (["passed", "success", "ok", "verified", "completed"].includes(status)) {
      return { value: status, tone: "success" };
    }
    if (["failed", "error", "blocked"].includes(status)) {
      return { value: status, tone: "danger" };
    }
    return { value: status, tone: "info" };
  }
  if (value.ok === true || value.passed === true) {
    return { value: "passed", tone: "success" };
  }
  if (value.ok === false || value.passed === false) {
    return { value: "failed", tone: "danger" };
  }
  return { value: "recorded", tone: "info" };
}

function patchRunMetrics(run: AutoPatchRun): MetricItem[] {
  const test = reportStatus(run.testReport);
  const evaluation = reportStatus(run.evalReport);
  const verification = reportStatus(run.verificationReport);
  const shadow = hasObjectFields(run.shadowReport) ? reportStatus(run.shadowReport) : reportStatus(run.rollbackReport);
  const deployment = reportStatus(hasObjectFields(run.deploymentReport) ? run.deploymentReport : { status: run.deploymentStatus });
  return [
    { label: "Tests", value: test.value, tone: test.tone },
    { label: "Evaluation", value: evaluation.value, tone: evaluation.tone },
    { label: "Verification", value: verification.value, tone: verification.tone },
    { label: "Shadow / rollback", value: shadow.value, tone: shadow.tone },
    { label: "Deployment", value: deployment.value, tone: deployment.tone },
    { label: "Changed files", value: run.changedFilePaths.length, tone: run.changedFilePaths.length ? "info" : "neutral" }
  ];
}

function gapSearchText(gap: ParserGapListItem): string {
  return [
    gap.id,
    gap.status,
    gap.component,
    gap.gapKey,
    gap.summary,
    gap.parserVersion,
    gap.severity,
    gap.branchName,
    gap.prUrl,
    ...gap.eligibility.reasons
  ]
    .filter((value) => value !== undefined && value !== null)
    .join(" ")
    .toLowerCase();
}

function EvidenceCard(props: { evidence: ParserGapEvidenceItem }): JSX.Element {
  const { evidence } = props;
  return (
    <div className="review-finding">
      <Space direction="vertical" size="small" className="full-width">
        <Space wrap>
          <Tag color={severityColor(evidence.severity)}>{evidence.severity}</Tag>
          <Tag color={statusColor(evidence.humanStatus)}>{evidence.humanStatus}</Tag>
          <Tag>{evidence.sourceKind === "runtime_review_finding" ? "finding" : "feedback"}</Tag>
          {evidence.findingType ? <Tag>{evidence.findingType}</Tag> : null}
          {evidence.entityType ? <Tag>{evidence.entityType}</Tag> : null}
          {evidence.pageNumber ? <Tag>Page {evidence.pageNumber}</Tag> : null}
        </Space>
        <Text strong>{evidence.sourceFilename}</Text>
        {evidence.problem ? <Text>{evidence.problem}</Text> : null}
        {evidence.suggestedRule ? <Text type="secondary">{evidence.suggestedRule}</Text> : null}
        {evidence.evidenceText ? <Text>{evidence.evidenceText}</Text> : null}
        <div className="review-comparison-grid">
          <div>
            <Text type="secondary">Current</Text>
            <JsonBlock value={evidence.currentValue} />
          </div>
          <div>
            <Text type="secondary">Suggested</Text>
            <JsonBlock value={evidence.suggestedValue} />
          </div>
        </div>
      </Space>
    </div>
  );
}

function GapDetailPanel(props: {
  detail: ParserGapDetail | null;
  loading: boolean;
  onCreatePatchRun: () => Promise<void>;
  onCancelPatchRun: (runId: string) => Promise<void>;
  onApproveAutoMerge: (runId: string) => Promise<void>;
  onRequestRollback: (runId: string) => Promise<void>;
  onUpdateStatus: (status: ParserGapManualStatus) => Promise<void>;
  patchBusy: boolean;
  statusBusy: boolean;
}): JSX.Element {
  const {
    detail,
    loading,
    onCreatePatchRun,
    onCancelPatchRun,
    onApproveAutoMerge,
    onRequestRollback,
    onUpdateStatus,
    patchBusy,
    statusBusy
  } = props;
  if (!detail) {
    return <Empty description="No parser gap selected" />;
  }

  const { gap, evidence, patchRuns } = detail;
  const statusLocked = ["patching", "pr_opened"].includes(gap.status);
  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card className="document-card" loading={loading} title={gap.summary}>
        <Space direction="vertical" size="small" className="full-width">
          <Space wrap>
            <Tag color={statusColor(gap.status)}>{gap.status}</Tag>
            <Tag color={severityColor(gap.severity)}>{gap.severity}</Tag>
            <Tag>{gap.component}</Tag>
            <Tag>{gap.parserVersion}</Tag>
            <Tag>{gap.acceptedCount} accepted</Tag>
            <Tag>{gap.sourceDocumentCount} documents</Tag>
            {gap.rejectedCount ? <Tag color="red">{gap.rejectedCount} rejected</Tag> : null}
          </Space>
          {gap.eligibility.reasons.length ? (
            <Alert type="info" showIcon message={gap.eligibility.reasons.join("; ")} />
          ) : (
            <Alert type="success" showIcon message="Thresholds met for automatic patch branch generation." />
          )}
          <Text type="secondary">{gap.gapKey}</Text>
          {gap.branchName || gap.prUrl ? (
            <Space wrap>
              {gap.branchName ? <Tag icon={<GitBranch size={14} />}>{gap.branchName}</Tag> : null}
              {gap.prUrl ? <a href={gap.prUrl}>PR</a> : null}
            </Space>
          ) : null}
          <Space wrap>
            <Button
              type="primary"
              icon={<Plus size={16} />}
              onClick={() => void onCreatePatchRun()}
              loading={patchBusy}
              disabled={gap.status !== "eligible"}
            >
              Create Patch Run
            </Button>
            <Button
              icon={<Check size={16} />}
              onClick={() => void onUpdateStatus("merged")}
              loading={statusBusy}
              disabled={statusLocked || gap.status === "merged"}
            >
              Mark Merged
            </Button>
            <Button
              icon={<RefreshCw size={16} />}
              onClick={() => void onUpdateStatus("superseded")}
              loading={statusBusy}
              disabled={statusLocked || gap.status === "superseded"}
            >
              Supersede
            </Button>
            <Button
              danger
              icon={<X size={16} />}
              onClick={() => void onUpdateStatus("rejected")}
              loading={statusBusy}
              disabled={statusLocked || gap.status === "rejected"}
            >
              Reject
            </Button>
          </Space>
        </Space>
      </Card>

      {patchRuns.length ? (
        <Card className="document-card" title="Patch Runs">
          <List
            dataSource={patchRuns}
            renderItem={(run) => (
              <List.Item>
                <Space direction="vertical" size="small" className="full-width">
                  <Space wrap>
                    <Tag color={statusColor(run.status)}>{run.status}</Tag>
                    <Tag color={riskColor(run.riskLevel)}>{run.riskLevel} risk</Tag>
                    <Tag>{run.branchName}</Tag>
                    {run.commitSha ? <Tag>{run.commitSha.slice(0, 8)}</Tag> : null}
                    {run.parserVersionBefore ? <Tag>{run.parserVersionBefore}</Tag> : null}
                    {run.parserVersionAfter ? <Tag>{run.parserVersionAfter}</Tag> : null}
                    {run.approvedForAutoMerge ? <Tag color="green">auto-merge approved</Tag> : null}
                    {run.deploymentStatus !== "not_requested" ? (
                      <Tag color={run.deploymentStatus === "deployed" ? "green" : run.deploymentStatus === "failed" ? "red" : "blue"}>
                        deploy {run.deploymentStatus}
                      </Tag>
                    ) : null}
                    {run.prUrl ? <a href={run.prUrl}>PR</a> : null}
                  </Space>
                  {run.triggerReason ? <Text type="secondary">{run.triggerReason}</Text> : null}
                  {run.generatedTestPaths.length ? (
                    <Space wrap>
                      {run.generatedTestPaths.map((path) => <Tag key={path}>{path}</Tag>)}
                    </Space>
                  ) : null}
                  {run.changedFilePaths.length ? (
                    <Space wrap>
                      {run.changedFilePaths.map((path) => <Tag key={path}>{path}</Tag>)}
                    </Space>
                  ) : null}
                  <MetricStrip items={patchRunMetrics(run)} />
                  <DiagnosticJsonCollapse
                    value={{
                      testReport: run.testReport,
                      evalReport: run.evalReport,
                      verificationReport: run.verificationReport,
                      shadowReport: run.shadowReport,
                      rollbackReport: run.rollbackReport,
                      deploymentReport: hasObjectFields(run.deploymentReport) ? run.deploymentReport : { status: run.deploymentStatus }
                    }}
                    label="Patch run diagnostics"
                  />
                  {run.errorMessage ? <Text type="danger">{run.errorMessage}</Text> : null}
                  <Space wrap>
                    {canApproveAutoMerge(run) ? (
                      <Button
                        icon={<Check size={16} />}
                        loading={patchBusy}
                        onClick={() => void onApproveAutoMerge(run.id)}
                      >
                        Approve Auto-Merge
                      </Button>
                    ) : null}
                    {canRequestRollback(run) ? (
                      <Button
                        danger
                        icon={<ShieldAlert size={16} />}
                        loading={patchBusy}
                        onClick={() => void onRequestRollback(run.id)}
                      >
                        Roll Back
                      </Button>
                    ) : null}
                    {canCancelPatchRun(run) ? (
                      <Button
                        danger
                        icon={<X size={16} />}
                        loading={patchBusy}
                        onClick={() => void onCancelPatchRun(run.id)}
                      >
                        Cancel
                      </Button>
                    ) : null}
                  </Space>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      ) : null}

      {evidence.length ? (
        <List
          dataSource={evidence}
          renderItem={(item) => (
            <List.Item>
              <EvidenceCard evidence={item} />
            </List.Item>
          )}
        />
      ) : (
        <Empty description="No evidence in this cluster" />
      )}
    </Space>
  );
}

export function ParserGapQueue(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [status, setStatus] = useState("eligible");
  const [query, setQuery] = useState("");
  const [gaps, setGaps] = useState<ParserGapListItem[]>([]);
  const [gapPage, setGapPage] = useState<PageState>({ current: 1, pageSize: parserGapPageSize, total: 0 });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ParserGapDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [refreshingClusters, setRefreshingClusters] = useState(false);
  const [patchBusy, setPatchBusy] = useState(false);
  const [statusBusy, setStatusBusy] = useState(false);
  const [metrics, setMetrics] = useState<AutoPatchMetrics | null>(null);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  const refreshList = useCallback(async (options: RefreshOptions = {}) => {
    const silent = options.silent === true;
    if (!silent) {
      setLoading(true);
    }
    try {
      const result = await fetchParserGapsPage({
        status,
        ...(query.trim() ? { q: query.trim() } : {}),
        limit: gapPage.pageSize,
        offset: (gapPage.current - 1) * gapPage.pageSize
      });
      const items = result.gaps;
      setGaps(items);
      setGapPage((current) => ({ ...current, total: result.pagination.total }));
      setSelectedId((current) => current && items.some((item) => item.id === current) ? current : items[0]?.id ?? null);
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load parser gaps");
      }
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, [gapPage.current, gapPage.pageSize, query, status]);

  const refreshDetail = useCallback(async (options: RefreshOptions = {}) => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    const silent = options.silent === true;
    if (!silent) {
      setDetailLoading(true);
    }
    try {
      setDetail(await fetchParserGap(selectedId));
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load parser gap");
      }
    } finally {
      if (!silent) {
        setDetailLoading(false);
      }
    }
  }, [selectedId]);

  const refreshAll = useCallback(async (options: RefreshOptions = {}) => {
    const silent = options.silent === true;
    await refreshList(options);
    await refreshDetail(options);
    try {
      setMetrics(await fetchAutoPatchMetrics());
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load auto-patch metrics");
      }
    }
  }, [refreshDetail, refreshList]);

  const runClusterRefresh = async () => {
    setRefreshingClusters(true);
    try {
      const result = await refreshParserGaps();
      message.success(`Refreshed ${result.evidenceRows} evidence rows`);
      await refreshAll();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not refresh parser gap clusters");
    } finally {
      setRefreshingClusters(false);
    }
  };

  const createPatchRun = async () => {
    if (!detail) {
      return;
    }
    setPatchBusy(true);
    try {
      await createParserGapPatchRun({ gapId: detail.gap.id });
      message.success("Patch run queued");
      await refreshAll();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not create patch run");
    } finally {
      setPatchBusy(false);
    }
  };

  const cancelPatchRun = async (runId: string) => {
    setPatchBusy(true);
    try {
      await cancelAutoPatchRun(runId);
      message.success("Patch run cancelled");
      await refreshAll();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not cancel patch run");
    } finally {
      setPatchBusy(false);
    }
  };

  const approveAutoMerge = async (runId: string) => {
    setPatchBusy(true);
    try {
      await approveAutoPatchRunAutoMerge(runId);
      message.success("Auto-merge approved");
      await refreshAll();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not approve auto-merge");
    } finally {
      setPatchBusy(false);
    }
  };

  const requestRollback = async (runId: string) => {
    setPatchBusy(true);
    try {
      await requestAutoPatchRollback(runId);
      message.success("Rollback queued");
      await refreshAll();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not request rollback");
    } finally {
      setPatchBusy(false);
    }
  };

  const updateGapStatus = async (nextStatus: ParserGapManualStatus) => {
    if (!detail) {
      return;
    }
    setStatusBusy(true);
    try {
      await updateParserGapStatus({ gapId: detail.gap.id, status: nextStatus });
      message.success(`Parser gap marked ${nextStatus}`);
      await refreshAll();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not update parser gap status");
    } finally {
      setStatusBusy(false);
    }
  };

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  useEffect(() => {
    setGapPage((current) => current.current === 1 ? current : { ...current, current: 1 });
  }, [query, status]);

  useEffect(() => {
    void refreshDetail();
  }, [refreshDetail]);

  useEffect(() => {
    fetchAutoPatchMetrics().then((nextMetrics) => {
      setMetrics(nextMetrics);
      setLastUpdatedAt(new Date());
    }).catch(() => undefined);
  }, []);

  const autoRefreshPaused = loading || detailLoading || refreshingClusters || patchBusy || statusBusy;
  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: parserGapAutoRefreshSeconds * 1000,
    onRefresh: () => refreshAll({ silent: true }),
    paused: autoRefreshPaused
  });

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Select value={status} options={statusOptions} onChange={setStatus} className="filter-select" />
          <Input
            aria-label="Search parser gaps"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search parser gaps"
            prefix={<Search size={16} />}
            allowClear
            className="search-input"
          />
          <Button icon={<RefreshCw size={16} />} onClick={() => void refreshAll()} loading={loading || detailLoading}>
            Refresh
          </Button>
          <AutoRefreshControl
            enabled={autoRefreshEnabled}
            intervalSeconds={parserGapAutoRefreshSeconds}
            lastUpdatedAt={lastUpdatedAt}
            onEnabledChange={setAutoRefreshEnabled}
            paused={autoRefreshPaused}
            pausedReason="busy"
          />
          <Button icon={<GitBranch size={16} />} onClick={() => void runClusterRefresh()} loading={refreshingClusters}>
            Recluster
          </Button>
        </Space>
      </Card>

      {metrics ? (
        <Card size="small">
          <Space wrap>
            <Tag>{metrics.totals.total} runs</Tag>
            <Tag color="green">{metrics.totals.successful} successful</Tag>
            <Tag color="red">{metrics.totals.failed} failed</Tag>
            <Tag>{metrics.totals.createdLastDay} created today</Tag>
            {metrics.byStatus.map((item) => <Tag key={item.status} color={statusColor(item.status)}>{item.status}: {item.count}</Tag>)}
          </Space>
        </Card>
      ) : null}

      <div className="parser-gap-grid">
        <div>
          {gaps.length === 0 ? (
            <Empty description="No parser gaps match the current filter" />
          ) : (
            <List
              loading={loading}
              dataSource={gaps}
              pagination={{
                current: gapPage.current,
                pageSize: gapPage.pageSize,
                total: gapPage.total,
                showSizeChanger: true,
                pageSizeOptions: [10, 25, 50, 100],
                onChange: (page, pageSize) => {
                  setGapPage({ current: page, pageSize, total: gapPage.total });
                }
              }}
              renderItem={(gap) => (
                <List.Item>
                  <button
                    type="button"
                    className={`review-list-button${gap.id === selectedId ? " selected" : ""}`}
                    onClick={() => setSelectedId(gap.id)}
                  >
                    <Space direction="vertical" size={4} className="full-width">
                      <Space wrap>
                        <Tag color={statusColor(gap.status)}>{gap.status}</Tag>
                        <Tag color={severityColor(gap.severity)}>{gap.severity}</Tag>
                        <Tag>{gap.component}</Tag>
                      </Space>
                      <Text strong>{gap.summary}</Text>
                      <Text type="secondary">
                        {gap.acceptedCount} accepted across {gap.sourceDocumentCount} documents
                      </Text>
                    </Space>
                  </button>
                </List.Item>
              )}
            />
          )}
        </div>
        <GapDetailPanel
          detail={detail}
          loading={detailLoading}
          onCreatePatchRun={createPatchRun}
          onCancelPatchRun={cancelPatchRun}
          onApproveAutoMerge={approveAutoMerge}
          onRequestRollback={requestRollback}
          onUpdateStatus={updateGapStatus}
          patchBusy={patchBusy}
          statusBusy={statusBusy}
        />
      </div>
    </Space>
  );
}
