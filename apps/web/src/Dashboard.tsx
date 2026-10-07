import { Alert, Badge, Button, Card, Empty, List, Skeleton, Space, Statistic, Tag, Typography } from "antd";
import { AlertTriangle, Bot, CheckCircle2, FileUp, Globe2, Send, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { ingestApi, type SourceWorkflow, type WorkspaceSummary } from "./api.js";

const { Text, Title } = Typography;
const PHASES = [
  ["capture", "Capture"],
  ["parse", "Parse"],
  ["codex", "Codex"],
  ["humanReview", "Final Stamp"],
  ["submission", "Submit"]
] as const;

function readable(value: string): string {
  return value.replaceAll("_", " ").replace(/^./u, (character) => character.toUpperCase());
}

function phaseColor(state: SourceWorkflow["phases"][keyof SourceWorkflow["phases"]]): string {
  if (state === "complete") return "green";
  if (state === "failed") return "red";
  if (state === "active") return "blue";
  if (state === "awaiting_action") return "gold";
  if (state === "rate_limited") return "orange";
  if (state === "paused") return "default";
  return "processing";
}

export function Dashboard({ onNavigate, onOpenSource }: { onNavigate: (view: "sources" | "review" | "operations") => void; onOpenSource: (source: SourceWorkflow) => void }) {
  const [summary, setSummary] = useState<WorkspaceSummary>();
  const [sources, setSources] = useState<SourceWorkflow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>();

  const load = useCallback(async (): Promise<number> => {
    try {
      const [summaryResult, workflowResult] = await Promise.all([ingestApi.summary(), ingestApi.workflowStatus()]);
      setSummary(summaryResult);
      setSources(workflowResult.sources);
      setError(undefined);
      return Math.min(summaryResult.pollAfterMs, workflowResult.pollAfterMs);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Workspace status is unavailable.");
      return 30000;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const poll = async () => {
      const delay = await load();
      if (!stopped) timer = window.setTimeout(() => void poll(), delay);
    };
    void poll();
    return () => {
      stopped = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [load]);

  if (loading && !summary) return <Skeleton active paragraph={{ rows: 10 }} />;

  const counts = summary?.summary;
  return (
    <Space direction="vertical" size="large" className="full-width page-stack">
      <div className="page-heading">
        <div>
          <Text className="eyebrow">WORKSPACE</Text>
          <Title level={2}>Ingestion dashboard</Title>
          <Text type="secondary">Immutable evidence from capture through RockDB receipt.</Text>
        </div>
        <Badge status={sources.some((source) => source.active) ? "processing" : "success"} text={sources.some((source) => source.active) ? "Work in progress · 5 s refresh" : "Idle · 30 s refresh"} />
      </div>
      {error ? <Alert type="error" showIcon message="Status refresh failed" description={error} /> : null}

      <div className="metric-grid">
        <Card hoverable onClick={() => onNavigate("sources")}><Statistic title="File sources" value={counts?.fileSources ?? 0} prefix={<FileUp size={18} />} /></Card>
        <Card hoverable onClick={() => onNavigate("sources")}><Statistic title="Monitored URLs" value={counts?.webSources ?? 0} prefix={<Globe2 size={18} />} /></Card>
        <Card><Statistic title="Active Codex jobs" value={counts?.activeCodexJobs ?? 0} prefix={<Bot size={18} />} /></Card>
        <Card hoverable onClick={() => onNavigate("review")}><Statistic title="Awaiting Final Stamp" value={counts?.awaitingFinalStamp ?? 0} prefix={<ShieldCheck size={18} />} /></Card>
        <Card><Statistic title="Submission receipts" value={counts?.submissions ?? 0} prefix={<Send size={18} />} /></Card>
        <Card className={(counts?.failures ?? 0) > 0 ? "metric-danger" : ""} hoverable onClick={() => onNavigate("operations")}><Statistic title="Failures" value={counts?.failures ?? 0} prefix={<AlertTriangle size={18} />} /></Card>
      </div>

      <Card title="Source workflows" extra={<Text type="secondary">Capture, extraction, AI review and human checks</Text>}>
        {sources.length ? (
          <List
            dataSource={sources}
            renderItem={(source) => (
              <List.Item className="workflow-row">
                <div className="workflow-main">
                  <Space wrap>
                    {source.sourceKind === "file" ? <FileUp size={17} /> : <Globe2 size={17} />}
                    <Text strong>{source.displayName}</Text>
                    {source.errorCode ? <Tag color="red">{readable(source.errorCode)}</Tag> : null}
                  </Space>
                  <div className="phase-track" aria-label={`Workflow phases for ${source.displayName}`}>
                    {PHASES.map(([key, label]) => (
                      <div className={`phase-cell phase-${source.phases[key]}`} key={key}>
                        {source.phases[key] === "complete" ? <CheckCircle2 size={14} /> : <span className="phase-dot" />}
                        <span>{label}</span>
                        <Tag color={phaseColor(source.phases[key])}>{readable(source.phases[key])}</Tag>
                      </div>
                    ))}
                  </div>
                  {source.evidenceReview ? <Space wrap size="small">
                    <Tag>{source.evidenceReview.checkedSubjects}/{source.evidenceReview.totalSubjects} evidence subjects checked</Tag>
                    {source.evidenceReview.pendingEvidenceImports > 0 ? <Tag color="orange">{source.evidenceReview.pendingEvidenceImports} extractions awaiting import</Tag> : null}
                    {source.evidenceReview.uninterpretedEvidenceItems > 0 ? <Tag color="orange">{source.evidenceReview.uninterpretedEvidenceItems} raw observations need interpretation</Tag> : null}
                    {source.evidenceReview.unclusteredCandidates > 0 ? <Tag color="orange">{source.evidenceReview.unclusteredCandidates} candidates need reconciliation</Tag> : null}
                    {source.evidenceReview.stale > 0 ? <Tag color="orange">{source.evidenceReview.stale} stale reviews</Tag> : null}
                    {source.evidenceReview.blocked > 0 ? <Tag color="orange">{source.evidenceReview.blocked} blocked reviews</Tag> : null}
                    {source.evidenceReview.pendingPublication > 0 ? <Tag>{source.evidenceReview.pendingPublication} reviewed subjects await submission</Tag> : null}
                    {source.evidenceReview.status !== "current" ? <Tag color="orange">Readiness {source.evidenceReview.status}; inspect evidence queues</Tag> : null}
                  </Space> : null}
                </div>
                <Space direction="vertical" size={2} className="workflow-action">
                  <Text>{readable(source.currentActivity)}</Text>
                  <Text type="secondary">Next: {readable(source.nextAction)}</Text>
                  <Button type="primary" onClick={() => onOpenSource(source)}>Continue workflow</Button>
                </Space>
              </List.Item>
            )}
          />
        ) : <Empty description="Add a file or monitored URL to begin" />}
      </Card>
    </Space>
  );
}
