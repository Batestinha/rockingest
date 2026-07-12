import { Alert, Button, Card, Empty, List, Select, Space, Tag, Typography, message } from "antd";
import { GitBranch, RefreshCw } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  fetchParserGap,
  fetchParserGaps,
  refreshParserGaps,
  type ParserGapDetail,
  type ParserGapEvidenceItem,
  type ParserGapListItem
} from "../api/client";

const { Text } = Typography;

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
      return "green";
    case "rejected":
    case "ignored":
    case "failed":
      return "red";
    case "patching":
    case "pr_opened":
      return "purple";
    default:
      return "default";
  }
}

function JsonBlock(props: { value: unknown }): JSX.Element | null {
  if (props.value === undefined || props.value === null) {
    return null;
  }
  return <pre className="review-json-block">{JSON.stringify(props.value, null, 2)}</pre>;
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

function GapDetailPanel(props: { detail: ParserGapDetail | null; loading: boolean }): JSX.Element {
  const { detail, loading } = props;
  if (!detail) {
    return <Empty description="No parser gap selected" />;
  }

  const { gap, evidence, patchRuns } = detail;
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
                    <Tag>{run.branchName}</Tag>
                    {run.commitSha ? <Tag>{run.commitSha.slice(0, 8)}</Tag> : null}
                    {run.prUrl ? <a href={run.prUrl}>PR</a> : null}
                  </Space>
                  {run.errorMessage ? <Text type="danger">{run.errorMessage}</Text> : null}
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

export function ParserGapQueue(): JSX.Element {
  const [status, setStatus] = useState("eligible");
  const [gaps, setGaps] = useState<ParserGapListItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ParserGapDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [refreshingClusters, setRefreshingClusters] = useState(false);

  const refreshList = useCallback(async () => {
    setLoading(true);
    try {
      const items = await fetchParserGaps({ status });
      setGaps(items);
      setSelectedId((current) => current && items.some((item) => item.id === current) ? current : items[0]?.id ?? null);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load parser gaps");
    } finally {
      setLoading(false);
    }
  }, [status]);

  const refreshDetail = useCallback(async () => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    setDetailLoading(true);
    try {
      setDetail(await fetchParserGap(selectedId));
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load parser gap");
    } finally {
      setDetailLoading(false);
    }
  }, [selectedId]);

  const refreshAll = useCallback(async () => {
    await refreshList();
    await refreshDetail();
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

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  useEffect(() => {
    void refreshDetail();
  }, [refreshDetail]);

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Select value={status} options={statusOptions} onChange={setStatus} className="filter-select" />
          <Button icon={<RefreshCw size={16} />} onClick={() => void refreshAll()} loading={loading || detailLoading}>
            Refresh
          </Button>
          <Button icon={<GitBranch size={16} />} onClick={() => void runClusterRefresh()} loading={refreshingClusters}>
            Recluster
          </Button>
        </Space>
      </Card>

      <div className="parser-gap-grid">
        <div>
          {gaps.length === 0 ? (
            <Empty description="No parser gaps match the current filter" />
          ) : (
            <List
              loading={loading}
              dataSource={gaps}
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
        <GapDetailPanel detail={detail} loading={detailLoading} />
      </div>
    </Space>
  );
}
