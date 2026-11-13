import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Descriptions,
  Empty,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Select,
  Skeleton,
  Space,
  Statistic,
  Switch,
  Tabs,
  Tag,
  Typography
} from "antd";
import {
  Activity,
  Bot,
  Check,
  CirclePause,
  FlaskConical,
  GitPullRequest,
  History,
  Play,
  RefreshCw,
  RotateCcw,
  Settings,
  ShieldAlert,
  Square,
  X
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ingestApi,
  type Campaign,
  type CodexAuthStatus,
  type CodexRuntime,
  type ParserGap,
  type PatchRun,
  type RuntimeReview,
  type SourceDocument
} from "./api.js";

const { Paragraph, Text, Title } = Typography;

function displayDate(value: unknown): string {
  if (typeof value !== "string" || !value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function asText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function recordId(item: Record<string, unknown>): string | undefined {
  return typeof item.id === "string" ? item.id : undefined;
}

function JsonDetails({ value }: { value: unknown }) {
  return <pre className="json-evidence">{JSON.stringify(value, null, 2)}</pre>;
}

function CodexAccountControl({ status, reload }: { status: CodexAuthStatus | undefined; reload: () => Promise<void> }) {
  const { message, modal } = AntApp.useApp();
  const session = status?.session;
  const active = session && ["queued", "running", "awaiting_user"].includes(session.status);
  const start = () => modal.confirm({
    title: "Sign in with a different ChatGPT account?",
    content: "RockIngest will start a device login. Completing it replaces the current Codex account and resumes authentication-degraded jobs.",
    okText: "Start account login",
    onOk: async () => {
      try { await ingestApi.startCodexLogin(); await reload(); }
      catch (reason) { void message.error(reason instanceof Error ? reason.message : "Could not start Codex login."); throw reason; }
    }
  });
  const cancel = async () => {
    if (!session) return;
    try { await ingestApi.cancelCodexLogin(session.id); await reload(); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Could not cancel Codex login."); }
  };
  return <Card size="small" title="ChatGPT account">
    <Space direction="vertical" size="middle" className="full-width">
      <Descriptions size="small" column={{ xs: 1, md: 2 }}>
        <Descriptions.Item label="Installed account">{status?.installed?.accountFingerprint ? <Text code>{status.installed.accountFingerprint}</Text> : "Existing host credential"}</Descriptions.Item>
        <Descriptions.Item label="Login state">{session?.status ?? "No UI login yet"}</Descriptions.Item>
      </Descriptions>
      {session?.status === "awaiting_user" && session.verificationUri && session.userCode ? <Alert
        type="info"
        showIcon
        message="Finish signing in"
        description={<Space direction="vertical">
          <a href={session.verificationUri} target="_blank" rel="noreferrer">Open ChatGPT device login</a>
          <Text>Enter code <Text code copyable>{session.userCode}</Text></Text>
          <Text type="secondary">Expires {displayDate(session.expiresAt)}</Text>
        </Space>}
      /> : null}
      {session && ["failed", "expired"].includes(session.status) ? <Alert type="error" showIcon message="Account login did not complete" description={session.errorCode ?? session.status} /> : null}
      {session?.status === "succeeded" ? <Alert type="success" showIcon message="ChatGPT account changed" description={session.accountFingerprint ? `Account ${session.accountFingerprint}` : undefined} /> : null}
      <Space>
        <Button type="primary" icon={<Bot size={16} />} disabled={!status?.canStart} onClick={start}>Change ChatGPT account</Button>
        {active ? <Button danger onClick={() => void cancel()}>Cancel login</Button> : null}
      </Space>
    </Space>
  </Card>;
}

function RuntimeOverview({ runtime, account, canConfigure, reloadAccount }: { runtime: CodexRuntime | undefined; account: CodexAuthStatus | undefined; canConfigure: boolean; reloadAccount: () => Promise<void> }) {
  const authReady = runtime?.auth.status === "ready";
  return (
    <Space direction="vertical" size="large" className="full-width">
      <Alert
        type={authReady ? "success" : "warning"}
        showIcon
        icon={authReady ? <Check size={18} /> : <ShieldAlert size={18} />}
        message={authReady ? "Codex subscription authentication is ready" : "Codex is degraded; deterministic ingestion and human review remain available"}
        description={authReady
          ? runtime?.auth.errorCode ?? "The fixed ChatGPT subscription cache passed validation."
          : `${runtime?.auth.errorCode ?? "No readiness result has been recorded yet."} Use Change ChatGPT account below to restore Codex.`}
      />
      <div className="metric-grid compact">
        <Card><Statistic title="Sequential backlog" value={runtime?.backlog ?? 0} prefix={<Bot size={18} />} /></Card>
        <Card><Statistic title="Host pressure pause" value={runtime?.hostPressurePaused ? "Active" : "Clear"} prefix={<CirclePause size={18} />} /></Card>
        <Card><Statistic title="Current workload" value={runtime?.currentWorkload?.workload ?? "Idle"} prefix={<Activity size={18} />} /></Card>
        <Card><Statistic title="Last successful run" value={displayDate(runtime?.lastSuccessfulRunAt)} /></Card>
      </div>
      {runtime?.rateLimitWaitUntil ? <Alert type="warning" showIcon message={`Rate-limit wait until ${displayDate(runtime.rateLimitWaitUntil)}`} /> : null}
      <Descriptions bordered size="small" column={{ xs: 1, md: 2 }}>
        <Descriptions.Item label="Readiness checked">{displayDate(runtime?.auth.lastCheckedAt)}</Descriptions.Item>
        <Descriptions.Item label="Oldest backlog item">{displayDate(runtime?.oldestBacklogAt)}</Descriptions.Item>
        <Descriptions.Item label="Current job">{runtime?.currentWorkload?.jobId ?? "—"}</Descriptions.Item>
        <Descriptions.Item label="Execution model">One bounded heavy job globally</Descriptions.Item>
      </Descriptions>
      {canConfigure ? <CodexAccountControl status={account} reload={reloadAccount} /> : null}
    </Space>
  );
}

function RuntimeReviews({ reviews, reload }: { reviews: RuntimeReview[]; reload: () => Promise<void> }) {
  const { message } = AntApp.useApp();
  const [selected, setSelected] = useState<Awaited<ReturnType<typeof ingestApi.runtimeReview>>>();
  const [loading, setLoading] = useState(false);

  const inspect = async (id: string) => {
    setLoading(true);
    try { setSelected(await ingestApi.runtimeReview(id)); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Review detail failed to load."); }
    finally { setLoading(false); }
  };
  const decide = async (finding: Record<string, unknown>, decision: "accept" | "reject") => {
    if (!selected) return;
    const id = recordId(finding);
    if (!id) return;
    try {
      await ingestApi.decideRuntimeFinding(selected.review.id, id, decision);
      await Promise.all([inspect(selected.review.id), reload()]);
      void message.success(`Finding ${decision}ed.`);
    } catch (reason) { void message.error(reason instanceof Error ? reason.message : "Finding decision failed."); }
  };
  const feedback = async (item: Record<string, unknown>, status: "useful" | "ignored" | "implemented") => {
    const id = recordId(item);
    if (!id || !selected) return;
    try {
      await ingestApi.updateDeterministicFeedback(id, status);
      await Promise.all([inspect(selected.review.id), reload()]);
    } catch (reason) { void message.error(reason instanceof Error ? reason.message : "Feedback update failed."); }
  };

  return (
    <div className="operations-split">
      <Card title={`Runtime reviews (${reviews.length})`}>
        {reviews.length ? <List dataSource={reviews} renderItem={(review) => (
          <List.Item>
            <button type="button" className={`proposal-row${selected?.review.id === review.id ? " selected" : ""}`} onClick={() => void inspect(review.id)}>
              <Space direction="vertical" size={3} className="full-width">
                <Space wrap><Text strong>{review.sourceDocument.originalFilename}</Text><Tag>{review.status}</Tag></Space>
                <Text type="secondary">{review.pendingFindingCount ?? 0} pending findings · {review.pendingFeedbackCount ?? 0} pending feedback</Text>
                <Text type="secondary">{displayDate(review.createdAt)}</Text>
              </Space>
            </button>
          </List.Item>
        )} /> : <Empty description="No runtime reviews" />}
      </Card>
      <Card title="Review evidence" loading={loading}>
        {!selected ? <Empty description="Select a runtime review" /> : (
          <Space direction="vertical" size="large" className="full-width">
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="Document">{selected.review.sourceDocument.originalFilename}</Descriptions.Item>
              <Descriptions.Item label="Deterministic parser">{selected.review.deterministicParserVersion ?? "—"}</Descriptions.Item>
              <Descriptions.Item label="Codex model">{selected.review.model ?? "—"}</Descriptions.Item>
            </Descriptions>
            <Card size="small" title={`Findings (${selected.findings.length})`}>
              <List dataSource={selected.findings} locale={{ emptyText: "No findings" }} renderItem={(item) => (
                <List.Item actions={item.status === "pending" ? [
                  <Button key="accept" type="primary" size="small" onClick={() => void decide(item, "accept")}>Accept evidence</Button>,
                  <Button key="reject" danger size="small" onClick={() => void decide(item, "reject")}>Reject</Button>
                ] : []}>
                  <List.Item.Meta title={<Space wrap><Text>{asText(item.findingType)}</Text><Tag color={item.severity === "high" ? "red" : "gold"}>{asText(item.severity)}</Tag><Tag>{asText(item.status)}</Tag></Space>} description={<><Paragraph>{asText(item.reason)}</Paragraph><Text type="secondary">{asText(item.evidenceText)}</Text></>} />
                </List.Item>
              )} />
            </Card>
            <Card size="small" title={`Deterministic feedback (${selected.feedback.length})`}>
              <List dataSource={selected.feedback} locale={{ emptyText: "No feedback" }} renderItem={(item) => (
                <List.Item actions={item.status === "pending" ? [
                  <Button key="useful" size="small" onClick={() => void feedback(item, "useful")}>Useful</Button>,
                  <Button key="implemented" type="primary" size="small" onClick={() => void feedback(item, "implemented")}>Implemented</Button>,
                  <Button key="ignore" size="small" danger onClick={() => void feedback(item, "ignored")}>Ignore</Button>
                ] : []}>
                  <List.Item.Meta title={<Space><Text>{asText(item.component)}</Text><Tag>{asText(item.status)}</Tag></Space>} description={`${asText(item.problem)} — ${asText(item.suggestedRule)}`} />
                </List.Item>
              )} />
            </Card>
            <Card size="small" title="Candidate and Codex evidence"><JsonDetails value={{ pageExtraction: selected.pageExtraction, codexActions: selected.codexActions }} /></Card>
          </Space>
        )}
      </Card>
    </div>
  );
}

function ParserGaps({ gaps, reload }: { gaps: ParserGap[]; reload: () => Promise<void> }) {
  const { message, modal } = AntApp.useApp();
  const act = async (action: () => Promise<unknown>, success: string) => {
    try { await action(); void message.success(success); await reload(); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Parser gap action failed."); }
  };
  return gaps.length ? <List dataSource={gaps} renderItem={(gap) => (
    <List.Item actions={[
      <Select
        key="status"
        aria-label={`Status for ${gap.summary}`}
        size="small"
        value={gap.status}
        style={{ width: 130 }}
        options={["collecting", "eligible", "merged", "rejected", "superseded"].map((status) => ({ value: status, label: status }))}
        onChange={(status) => void act(
          () => ingestApi.setParserGapStatus(gap.id, status as "collecting" | "eligible" | "merged" | "rejected" | "superseded"),
          "Parser gap status updated."
        )}
      />,
      <Button key="patch" type="primary" size="small" icon={<GitPullRequest size={14} />} disabled={gap.status !== "eligible"} onClick={() => modal.confirm({
        title: "Queue a bounded parser patch run?",
        content: "The run uses the reviewed evidence cluster, generated tests, verification gates, and the sequential Codex parser-patch controller.",
        okText: "Queue patch run",
        onOk: () => act(() => ingestApi.createPatchRun(gap.id), "Patch run queued.")
      })}>Create patch run</Button>
    ]}>
      <List.Item.Meta
        avatar={<FlaskConical size={22} />}
        title={<Space wrap><Text strong>{gap.summary}</Text><Tag>{gap.status}</Tag><Tag color={gap.severity === "high" ? "red" : gap.severity === "medium" ? "gold" : "green"}>{gap.severity}</Tag></Space>}
        description={<Space wrap><Text>{gap.component}</Text><Text type="secondary">{gap.acceptedCount} accepted · {gap.rejectedCount} rejected · {gap.sourceDocumentCount} sources · parser {gap.parserVersion}</Text></Space>}
      />
    </List.Item>
  )} /> : <Empty description="No parser gap clusters" />;
}

function Campaigns({ campaigns, documents, reload }: { campaigns: Campaign[]; documents: SourceDocument[]; reload: () => Promise<void> }) {
  const { message, modal } = AntApp.useApp();
  const [form] = Form.useForm<{ name: string; sourceDocumentIds: string[]; maxIterations: number }>();
  const [creating, setCreating] = useState(false);
  const create = async (input: { name: string; sourceDocumentIds: string[]; maxIterations: number }) => {
    setCreating(true);
    try { await ingestApi.createCampaign(input); form.resetFields(); await reload(); void message.success("Training campaign created in draft state."); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Campaign creation failed."); }
    finally { setCreating(false); }
  };
  const action = async (campaign: Campaign, name: "start" | "pause" | "abort" | "run-iteration" | "evaluate") => {
    try { await ingestApi.campaignAction(campaign.id, name); await reload(); void message.success(`Campaign action ${name.replaceAll("-", " ")} completed.`); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Campaign action failed."); }
  };
  return (
    <Space direction="vertical" size="large" className="full-width">
      <Card size="small" title="Create evidence-bound training campaign">
        <Form form={form} layout="vertical" initialValues={{ maxIterations: 5 }} onFinish={(input) => void create(input)}>
          <div className="campaign-form">
            <Form.Item name="name" label="Name" rules={[{ required: true }]}><Input /></Form.Item>
            <Form.Item name="sourceDocumentIds" label="Immutable source documents" rules={[{ required: true }]}><Select mode="multiple" optionFilterProp="label" options={documents.map((document) => ({ value: document.id, label: document.originalFilename }))} /></Form.Item>
            <Form.Item name="maxIterations" label="Maximum iterations" rules={[{ required: true }]}><InputNumber min={1} max={100} /></Form.Item>
            <Form.Item label=" "><Button type="primary" htmlType="submit" loading={creating}>Create campaign</Button></Form.Item>
          </div>
        </Form>
      </Card>
      {campaigns.length ? <List dataSource={campaigns} renderItem={(campaign) => (
        <List.Item actions={[
          <Button key="start" size="small" icon={<Play size={14} />} disabled={["passed", "cancelled"].includes(campaign.status)} onClick={() => void action(campaign, "start")}>Start</Button>,
          <Button key="iteration" size="small" icon={<RefreshCw size={14} />} disabled={campaign.status !== "running"} onClick={() => void action(campaign, "run-iteration")}>Run iteration</Button>,
          <Button key="evaluate" size="small" icon={<Check size={14} />} onClick={() => void action(campaign, "evaluate")}>Evaluate</Button>,
          <Button key="pause" size="small" icon={<CirclePause size={14} />} disabled={!campaign.autoRunEnabled} onClick={() => void action(campaign, "pause")}>Pause</Button>,
          <Button key="abort" size="small" danger icon={<Square size={14} />} disabled={campaign.status === "cancelled"} onClick={() => modal.confirm({ title: `Abort ${campaign.name}?`, content: "Existing iterations and evidence remain immutable.", okButtonProps: { danger: true }, onOk: () => action(campaign, "abort") })}>Abort</Button>
        ]}>
          <List.Item.Meta title={<Space wrap><Text strong>{campaign.name}</Text><Tag>{campaign.status}</Tag>{campaign.autoRunEnabled ? <Tag color="blue">autonomous</Tag> : null}</Space>} description={`${campaign.documentCount ?? 0} documents · up to ${campaign.maxIterations} iterations · next ${displayDate(campaign.nextActionAt)}`} />
        </List.Item>
      )} /> : <Empty description="No training campaigns" />}
    </Space>
  );
}

function PatchRuns({ runs, reload }: { runs: PatchRun[]; reload: () => Promise<void> }) {
  const { message, modal } = AntApp.useApp();
  const [detail, setDetail] = useState<PatchRun>();
  const view = async (run: PatchRun) => {
    try { setDetail((await ingestApi.patchRun(run.id)).run); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Could not load release evidence."); }
  };
  const action = (run: PatchRun, name: "rollback" | "cancel") => modal.confirm({
    title: `${name === "rollback" ? "Roll back" : "Cancel"} ${run.branchName}?`,
    content: name === "rollback" ? "The local release controller will verify and deploy a revert. Existing release receipts are retained."
      : "Stop this run and retain its reports and evidence.",
    okButtonProps: { danger: true },
    onOk: async () => {
      try { await ingestApi.patchRunAction(run.id, name); await reload(); void message.success(name === "rollback" ? "Rollback queued." : "Patch run cancelled."); }
      catch (reason) { void message.error(reason instanceof Error ? reason.message : "Patch run action failed."); throw reason; }
    }
  });
  const checks = Array.isArray(detail?.localReleaseReport?.checks)
    ? detail.localReleaseReport.checks.filter((check): check is { name: string; ok: boolean } =>
      typeof check === "object" && check !== null && typeof check.name === "string" && typeof check.ok === "boolean") : [];
  const diff = typeof detail?.localReleaseReport?.diff === "string" ? detail.localReleaseReport.diff : undefined;
  return <>
    {runs.length ? <List dataSource={runs} renderItem={(run) => (
      <List.Item actions={[
        <Button key="evidence" size="small" onClick={() => void view(run)}>Details</Button>,
        <Button key="rollback" size="small" icon={<RotateCcw size={14} />}
          disabled={run.status !== "merged" || run.localRollbacks.some(rollback => ["queued", "running", "succeeded"].includes(rollback.status))}
          onClick={() => action(run, "rollback")}>Rollback</Button>,
        <Button key="cancel" danger size="small" icon={<X size={14} />} disabled={['merged', 'failed', 'cancelled', 'rolled_back', 'promotion_committing'].includes(run.status)} onClick={() => action(run, "cancel")}>Cancel</Button>
      ]}>
        <List.Item.Meta title={<Space wrap><Text strong>{run.branchName}</Text><Tag>{run.status}</Tag><Tag color={run.riskLevel === "high" ? "red" : run.riskLevel === "medium" ? "gold" : "green"}>{run.riskLevel} risk</Tag></Space>}
          description={<Space direction="vertical" size={1}><Text>{run.triggerReason ?? "No trigger note"}</Text>
            <Text type="secondary">{run.errorMessage ?? (typeof run.localEligibility?.reason === "string" ? run.localEligibility.reason : null) ?? displayDate(run.updatedAt)}</Text>
          </Space>} />
      </List.Item>
    )} /> : <Empty description="No parser patch runs" />}
    <Modal title="Parser change and local release" open={Boolean(detail)} onCancel={() => setDetail(undefined)} footer={null} width={960}>
      {detail ? <Space direction="vertical" size="large" className="full-width">
        <Descriptions column={1} size="small" items={[
          { key: "status", label: "Status", children: detail.status },
          { key: "release", label: "Local release", children: detail.localReleaseId ?? "Pending verification" },
          { key: "commit", label: "Commit", children: typeof detail.commitSha === "string" ? <Text code>{detail.commitSha}</Text> : "Pending" },
          { key: "eligibility", label: "Eligibility", children: typeof detail.localEligibility?.reason === "string" ? detail.localEligibility.reason : "Local checks have not completed." }
        ]} />
        <div><Title level={5}>Verification</Title>{checks.length ? <Space wrap>{checks.map(check =>
          <Tag key={check.name} color={check.ok ? "green" : "red"}>{check.name}: {check.ok ? "passed" : "failed"}</Tag>
        )}</Space> : <Text type="secondary">Verification results will appear here.</Text>}</div>
        <div className="full-width"><Title level={5}>Changes</Title>{diff ?
          <pre style={{ maxHeight: 480, overflow: "auto", whiteSpace: "pre-wrap", fontSize: 12 }}>{diff}</pre>
          : <Text type="secondary">No retained diff is available yet.</Text>}</div>
        <div className="full-width"><Title level={5}>Rollback history</Title>{detail.localRollbacks.length ?
          <List size="small" dataSource={detail.localRollbacks} renderItem={rollback => <List.Item>
            <List.Item.Meta title={<Space><Tag>{rollback.status}</Tag><Text>{displayDate(rollback.requestedAt)}</Text></Space>}
              description={typeof rollback.report.reason === "string" ? rollback.report.reason : "Waiting for the local release controller."} />
          </List.Item>} /> : <Text type="secondary">No rollback requests.</Text>}</div>
      </Space> : null}
    </Modal>
  </>;
}

function SettingEditor({ setting, onSave }: { setting: { key: string; value: unknown; description: string }; onSave: (value: unknown) => Promise<void> }) {
  const [value, setValue] = useState(setting.value);
  useEffect(() => setValue(setting.value), [setting.value]);
  const editor = typeof value === "boolean"
    ? <Switch checked={value} onChange={setValue} />
    : typeof value === "number"
    ? <InputNumber value={value} onChange={(next) => setValue(next ?? 0)} />
    : <Input value={typeof value === "string" ? value : JSON.stringify(value)} onChange={(event) => setValue(event.target.value)} />;
  return <List.Item actions={[<Button key="save" type="primary" size="small" onClick={() => void onSave(value)}>Save</Button>]}><List.Item.Meta title={setting.key} description={setting.description} />{editor}</List.Item>;
}

export function Operations({ canConfigure, area }: { canConfigure: boolean; area?: "runs" | "parsers" }) {
  const { message } = AntApp.useApp();
  const [runtime, setRuntime] = useState<CodexRuntime>();
  const [codexAuth, setCodexAuth] = useState<CodexAuthStatus>();
  const [reviews, setReviews] = useState<RuntimeReview[]>([]);
  const [gaps, setGaps] = useState<ParserGap[]>([]);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [runs, setRuns] = useState<PatchRun[]>([]);
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [settings, setSettings] = useState<Array<{ key: string; value: unknown; description: string }>>([]);
  const [audit, setAudit] = useState<Array<{ id: string; action: string; resourceType: string; resourceId: string; topomareUserId: string; occurredAt: string }>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>();

  const load = useCallback(async () => {
    const requests = [ingestApi.runtimeReviews(), ingestApi.parserGaps(), ingestApi.campaigns(), ingestApi.patchRuns(), ingestApi.documents(), ingestApi.audit()] as const;
    const [reviewResult, gapResult, campaignResult, runResult, documentResult, auditResult] = await Promise.allSettled(requests);
    if (reviewResult.status === "fulfilled") setReviews(reviewResult.value.reviews);
    if (gapResult.status === "fulfilled") setGaps(gapResult.value.gaps);
    if (campaignResult.status === "fulfilled") setCampaigns(campaignResult.value.campaigns);
    if (runResult.status === "fulfilled") setRuns(runResult.value.runs);
    if (documentResult.status === "fulfilled") setDocuments(documentResult.value.documents);
    if (auditResult.status === "fulfilled") setAudit(auditResult.value.events);
    const failures = [reviewResult, gapResult, campaignResult, runResult, documentResult, auditResult].filter((result) => result.status === "rejected");
    setError(failures.length ? `${failures.length} operations data source${failures.length === 1 ? "" : "s"} failed to refresh.` : undefined);
    if (canConfigure) try {
      const result = await ingestApi.settings();
      setSettings(result.settings.map((setting) => ({ key: setting.key, value: setting.value, description: setting.description })));
    } catch { setError("Operations settings failed to refresh."); }
    setLoading(false);
  }, [canConfigure]);

  const loadRuntime = useCallback(async () => {
    try { const next = await ingestApi.codexRuntime(); setRuntime(next); return next.backlog > 0 || next.currentWorkload ? 5000 : 30000; }
    catch { return 30000; }
  }, []);
  const loadCodexAuth = useCallback(async () => {
    if (!canConfigure) return;
    try { setCodexAuth(await ingestApi.codexAuth()); }
    catch { setError("Codex account status failed to refresh."); }
  }, [canConfigure]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const poll = async () => { const delay = await loadRuntime(); if (!stopped) timer = window.setTimeout(() => void poll(), delay); };
    void poll();
    return () => { stopped = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [loadRuntime]);
  useEffect(() => {
    if (!canConfigure) return;
    let stopped = false;
    let timer: number | undefined;
    const poll = async () => {
      await loadCodexAuth();
      if (!stopped) timer = window.setTimeout(() => void poll(), 2000);
    };
    void poll();
    return () => { stopped = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [canConfigure, loadCodexAuth]);

  const saveSetting = async (key: string, nextValue: unknown) => {
    try { await ingestApi.updateSetting(key, nextValue); await load(); void message.success(`${key} updated.`); }
    catch (reason) { void message.error(reason instanceof Error ? reason.message : "Setting update failed."); }
  };

  const tabs = useMemo(() => [
    { key: "overview", label: "Codex runtime", children: <RuntimeOverview runtime={runtime} account={codexAuth} canConfigure={canConfigure} reloadAccount={loadCodexAuth} /> },
    { key: "reviews", label: `Runtime reviews (${reviews.length})`, children: <RuntimeReviews reviews={reviews} reload={load} /> },
    { key: "gaps", label: `Parser gaps (${gaps.length})`, children: <ParserGaps gaps={gaps} reload={load} /> },
    { key: "campaigns", label: `Campaigns (${campaigns.length})`, children: <Campaigns campaigns={campaigns} documents={documents} reload={load} /> },
    { key: "patches", label: `Patch runs (${runs.length})`, children: <PatchRuns runs={runs} reload={load} /> },
    ...(canConfigure ? [{ key: "settings", label: "Settings", children: settings.length ? <List dataSource={settings} renderItem={(setting) => <SettingEditor key={setting.key} setting={setting} onSave={(next) => saveSetting(setting.key, next)} />} /> : <Empty description="No allowlisted settings" /> }] : []),
    { key: "audit", label: `Audit (${audit.length})`, children: audit.length ? <List dataSource={audit} renderItem={(event) => <List.Item><List.Item.Meta avatar={<History size={18} />} title={<Space wrap><Text strong>{event.action}</Text><Tag>{event.resourceType}</Tag></Space>} description={<Space direction="vertical" size={1}><Text>{event.resourceId}</Text><Text type="secondary">Platform user {event.topomareUserId} · {displayDate(event.occurredAt)}</Text></Space>} /></List.Item>} /> : <Empty description="No workspace audit events" /> }
  ], [audit, campaigns, canConfigure, codexAuth, documents, gaps, load, loadCodexAuth, reviews, runs, runtime, settings]);

  return (
    <Space direction="vertical" size="large" className="full-width page-stack">
      <div className="page-heading"><div><Text className="eyebrow">CONTROL PLANE</Text><Title level={2}>{area === "parsers" ? "Parsers" : area === "runs" ? "Runs" : "Operations"}</Title><Text type="secondary">Inspect evidence, queues, parser improvement, safety gates, and actor-bound audit history.</Text></div><Button icon={<RefreshCw size={16} />} onClick={() => void load()}>Refresh</Button></div>
      {error ? <Alert type="warning" showIcon message="Partial refresh" description={error} /> : null}
      {loading ? <Skeleton active paragraph={{ rows: 10 }} /> : <Tabs size="large" destroyInactiveTabPane items={tabs.filter(tab => !area || (area === "parsers" ? ["gaps","patches","campaigns"].includes(tab.key) : !["gaps","patches","campaigns"].includes(tab.key)))} />}
    </Space>
  );
}
