import { Alert, App, Button, Card, Collapse, Descriptions, Empty, Image, List, Pagination, Skeleton, Space, Steps, Tag, Typography } from "antd";
import { ArrowLeft, ArrowRight, RefreshCw } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { ingestApi, type DocumentPage, type SourceWorkflow, type WorkspaceAccess } from "./api.js";
import { EvidenceWorkspace } from "./EvidenceWorkspace.js";
import { ReconciliationWorkspace } from "./ReconciliationWorkspace.js";
import { SourceEditions } from "./SourceEditions.js";
import { evidenceApi, evidenceLabel, type SubjectSummary } from "./evidenceApi.js";
import { nextSourceStage, type SourceStage, type WorkspaceLocation } from "./workflowNavigation.js";

const { Text, Title, Paragraph } = Typography;
const readable = (value: string) => value.replaceAll("_", " ").replace(/^./u, (letter) => letter.toUpperCase());
const stages = ["intake", "codex", "evidence", "stamp", "submit"] as const;
const titles = ["Capture & extract", "Codex review", "Check evidence", "Final Stamp", "Catalog submission"];

function useSources(canOperate: boolean, sourceId?: string, offset = 0, documentId?: string) {
  const [sources, setSources] = useState<SourceWorkflow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>();
  const [revision, refresh] = useState(0);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    setLoading(true);
    const poll = async () => {
      let delay = 30000;
      try {
        const result = await ingestApi.workflowStatus(20, offset, sourceId, !canOperate, documentId);
        if (stopped) return;
        setSources(result.sources); setTotal(result.pagination.total); setError(undefined);
        delay = result.pollAfterMs;
      } catch (reason) {
        if (!stopped) setError(reason instanceof Error ? reason.message : "Source status could not be loaded.");
      } finally { if (!stopped) setLoading(false); }
      if (!stopped) timer = setTimeout(() => void poll(), delay);
    };
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [canOperate, sourceId, offset, revision, documentId]);
  return { sources, total, loading, error, revision, refresh: () => refresh((value) => value + 1) };
}

export function SourceQueue({ canOperate, onOpen }: { canOperate: boolean; onOpen: (source: SourceWorkflow) => void }) {
  const [page, setPage] = useState(1);
  const { sources, total, loading, error, refresh } = useSources(canOperate, undefined, (page - 1) * 20);
  return <Card title="Choose a source to continue" extra={<Button icon={<RefreshCw size={16} />} onClick={refresh}>Refresh</Button>}>
    {error ? <Alert type="error" showIcon message={error} /> : null}
    <List loading={loading} dataSource={sources} locale={{ emptyText: "Sources will appear here after capture." }} renderItem={(source) => <List.Item
      extra={<Button type="primary" icon={<ArrowRight size={16} />} onClick={() => onOpen(source)}>Continue</Button>}>
      <List.Item.Meta title={source.displayName} description={<Space wrap><Tag color={source.errorCode ? "red" : source.active ? "blue" : "default"}>{readable(source.currentActivity)}</Tag><Text>{source.counts.candidates} candidates · {source.counts.submissions} receipts</Text></Space>} />
    </List.Item>} />
    {total > 20 ? <Pagination current={page} pageSize={20} total={total} onChange={setPage} showSizeChanger={false} /> : null}
  </Card>;
}

function SourcePages({ documentId, runId, refreshKey }: { documentId: string; runId?: string; refreshKey: string }) {
  const [pages, setPages] = useState<DocumentPage[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [runError, setRunError] = useState<string>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let stopped = false;
    setLoading(true);
    void ingestApi.documentPages(documentId, (page - 1) * 20, runId, 20).then((result) => {
      if (stopped) return;
      setPages(result.pages); setTotal(result.pagination.total); setError(undefined);
      setRunError(result.ingestionRun?.errorMessage ?? undefined);
      if (page > 1 && result.pagination.total <= (page - 1) * 20) setPage(1);
    })
      .catch((reason) => { if (!stopped) setError(reason instanceof Error ? reason.message : "Source pages could not be loaded."); })
      .finally(() => { if (!stopped) setLoading(false); });
    return () => { stopped = true; };
  }, [documentId, runId, refreshKey, page]);
  return <Card title="Original page evidence" loading={loading && pages.length === 0}>
    {error ? <Alert type="error" message={error} /> : null}
    {runError ? <Alert type="error" showIcon message="Extraction failure" description={<Paragraph className="source-text">{runError}</Paragraph>} /> : null}
    <List dataSource={pages} locale={{ emptyText: "Pages appear as extraction progresses." }} renderItem={(page) => <List.Item>
      <Collapse className="full-width" items={[{ key: page.id, label: `Page ${page.pageNumber}`, children: <Space direction="vertical" className="full-width">
        {page.imageUrl ? <Image src={page.imageUrl} alt={`Source page ${page.pageNumber}`} /> : null}
        <Paragraph className="source-text">{page.textPreview || "No text extracted from this page."}</Paragraph>
      </Space> }]} />
    </List.Item>} />
    {total > 20 ? <Pagination current={page} pageSize={20} total={total} showSizeChanger={false} onChange={setPage} showTotal={(count) => `${count} source pages`} /> : null}
  </Card>;
}

function SourceSubjects({ documentId, onOpen }: { documentId: string; onOpen: (subject: SubjectSummary) => void }) {
  const [subjects, setSubjects] = useState<SubjectSummary[]>([]);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    let stopped = false; setLoading(true);
    void evidenceApi.subjects({ sourceDocumentId: documentId, offset, limit: 20 })
      .then((result) => { if (!stopped) { setSubjects(result.subjects); setError(undefined); } })
      .catch((reason) => { if (!stopped) setError(reason instanceof Error ? reason.message : "Evidence subjects could not be loaded."); })
      .finally(() => { if (!stopped) setLoading(false); });
    return () => { stopped = true; };
  }, [documentId, offset]);
  return <Card title="Evidence and reconciled facts">
    <Paragraph>These source subjects have their own Final Stamp and Catalog submission. Open a subject to inspect its review state, complete its stamp, or view its receipt.</Paragraph>
    {error ? <Alert type="error" message={error} /> : null}
    <List loading={loading} dataSource={subjects} renderItem={(subject) => <List.Item extra={<Button onClick={() => onOpen(subject)}>Open review</Button>}>
      <List.Item.Meta title={evidenceLabel(subject)} description={`${readable(subject.subjectKind)} · revision ${subject.revision}`} />
    </List.Item>} />
    <Space><Button disabled={offset === 0} onClick={() => setOffset((value) => Math.max(0, value - 20))}>Previous evidence</Button><Text>Page {offset / 20 + 1}</Text><Button disabled={subjects.length < 20} onClick={() => setOffset((value) => value + 20)}>Next evidence</Button></Space>
  </Card>;
}

export function SourceJourney({ sourceId, stage, subjectId, itemId, documentId: selectedDocumentId, access, navigate, renderReview }: {
  sourceId: string; stage: SourceStage; subjectId?: string; itemId?: string; documentId?: string; access: WorkspaceAccess;
  navigate: (location: WorkspaceLocation, options?: { replace?: boolean }) => void;
  renderReview: (documentId: string, stage: "stamp" | "submit") => ReactNode;
}) {
  const { message } = App.useApp();
  const { sources, loading, error, refresh, revision } = useSources(access.operate, sourceId, 0, selectedDocumentId);
  const [busy, setBusy] = useState(false);
  const source = sources[0];
  useEffect(() => {
    if (!selectedDocumentId && source?.documentId) navigate({ view: "source", sourceId, stage, documentId: source.documentId,
      ...(subjectId ? { subjectId } : {}), ...(itemId ? { itemId } : {}) }, { replace: true });
  }, [selectedDocumentId, source?.documentId, sourceId, stage, subjectId, itemId, navigate]);
  const go = (next: SourceStage) => navigate({ view: "source", sourceId, stage: next, ...(source?.documentId ? { documentId: source.documentId } : {}) });
  const canReview = access.review;
  if (loading && !source) return <Skeleton active />;
  if (!source) return <Space direction="vertical"><Alert type={error ? "error" : "info"} message={error ?? "This source or snapshot is unavailable, or its monitor was archived."} /><Button onClick={refresh}>Retry</Button><Button onClick={() => navigate({ view: access.operate ? "dashboard" : "review" })}>All sources</Button></Space>;
  const documentId = source.documentId;
  const nextStage = nextSourceStage(source.nextAction, source);
  const evidenceStage = ["evidence", "reconcile", "editions"].includes(stage);
  const currentStep = stages.indexOf(evidenceStage ? "evidence" : stage as typeof stages[number]);
  const states = [source.phases.parse, source.phases.codex,
    source.evidenceReview?.complete ? "complete" : "awaiting_action", source.phases.humanReview, source.phases.submission];
  const retry = async () => {
    setBusy(true);
    try {
      if (source.nextAction === "resume_monitoring") await ingestApi.updateWebSource(sourceId, { monitoringStatus: "active" });
      else if (source.nextAction === "retry_capture") await ingestApi.checkWebSource(sourceId);
      else if (documentId) await ingestApi.reingestDocument(documentId);
      refresh(); void message.success("Source work queued. Progress updates automatically.");
    } catch (reason) { void message.error(reason instanceof Error ? reason.message : "Could not queue this source."); }
    finally { setBusy(false); }
  };
  const retryAction = ["resume_monitoring", "retry_capture", "reingest"].includes(source.nextAction);
  const nextLabel = source.nextAction === "map_and_submit" ? "Choose Catalog destination and submit" : source.nextAction === "inspect_receipt" ? "View submission receipts" : source.nextAction === "reingest" ? "Retry extraction" : source.nextAction === "wait" ? "Refresh progress" : readable(source.nextAction);
  return <Space direction="vertical" size="large" className="full-width source-journey">
    <Button type="link" icon={<ArrowLeft size={16} />} onClick={() => navigate({ view: access.operate ? "dashboard" : "review" })}>All sources</Button>
    <div className="page-heading"><div><Text className="eyebrow">SOURCE WORKFLOW</Text><Title level={2}>{source.displayName}</Title><Text type="secondary">{source.sourceKind === "file" ? "Immutable file" : source.sourceUrl}</Text></div><Button icon={<RefreshCw size={16} />} onClick={refresh}>Refresh</Button></div>
    {error ? <Alert type="error" showIcon message="Status refresh failed" description={error} /> : null}
    {source.latestDocumentId && source.latestDocumentId !== source.documentId ? <Alert type="info" showIcon message="A newer capture is available" description="This review stays with its original snapshot, including unsaved edits and Catalog choices."
      action={<Button onClick={() => navigate({ view: "source", sourceId, stage, documentId: source.latestDocumentId! })}>Open latest snapshot</Button>} /> : null}
    <Steps current={currentStep} onChange={(index) => go(stages[index]!)} items={titles.map((title, index) => ({ title,
      disabled: index >= 2 && !canReview,
      description: readable(states[index] ?? "not_started"),
      status: states[index] === "failed" ? "error" : states[index] === "complete" ? "finish" : index === currentStep ? "process" : "wait"
    }))} />
    <Card size="small"><Space wrap className="source-next-action">
      <Space direction="vertical" size={0}><Text strong>{readable(source.currentActivity)}</Text><Text type="secondary">{source.counts.pages} pages · {source.counts.candidates} candidates · {source.counts.awaitingFinalStamp} awaiting review · {source.counts.submissions} receipts</Text></Space>
      <Button type="primary" loading={busy} disabled={Boolean(error) || (retryAction ? !access.operate : ["evidence", "reconcile", "stamp", "submit"].includes(nextStage) && !canReview)}
        onClick={() => { if (retryAction) void retry(); else if (source.nextAction === "wait") refresh(); else go(nextStage); }}>{nextLabel}</Button>
    </Space></Card>
    {stage === "intake" ? <>
      <Card title="Capture and extraction"><Space direction="vertical" className="full-width">
        <Paragraph>The original is retained. Extraction produces cited candidates and page evidence for Codex and human review.</Paragraph>
        <Descriptions column={2}><Descriptions.Item label="Capture">{readable(source.phases.capture)}</Descriptions.Item><Descriptions.Item label="Extraction">{readable(source.phases.parse)}</Descriptions.Item></Descriptions>
        {source.phases.parse === "failed" ? <Alert type="error" showIcon message="Extraction failed" description="The failure appears with the page evidence below. Retry extraction after resolving it. A failed run cannot advance this source to review." /> : null}
        {source.phases.parse === "complete" && source.counts.candidates === 0 ? <Alert type="warning" showIcon message="No candidates were extracted" description="Inspect the source evidence and parser findings before retrying or creating a parser improvement campaign." /> : null}
        {source.phases.parse === "complete" ? <Button onClick={() => go("codex")}>Continue to Codex review</Button> : null}
        {access.operate ? <Button onClick={() => navigate({ view: "operations", sourceId })}>Open Operations</Button> : null}
      </Space></Card>
      {documentId && access.operate ? <SourcePages key={`${documentId}:${source.runId ?? "latest"}`} documentId={documentId} {...(source.runId ? { runId: source.runId } : {})} refreshKey={`${revision}:${source.counts.pages}:${source.phases.parse}:${source.timestamps.lastActivityAt}`} /> : null}
    </> : null}
    {stage === "codex" ? <Card title="Codex review is required"><Space direction="vertical" className="full-width">
      <Alert showIcon type={source.phases.codex === "complete" ? "success" : source.phases.codex === "failed" ? "error" : "info"} message={readable(source.phases.codex)} description="Codex checks extracted candidates against their citations and proposes decisions. A human then records the Final Stamp. Candidates without a Codex proposal cannot be stamped or submitted." />
      <Text>{source.counts.codexQueued} queued · {source.counts.codexRunning} running</Text>
      {source.phases.parse !== "complete" ? <Button onClick={() => go("intake")}>Check extraction progress</Button> : null}
      {canReview && source.counts.awaitingFinalStamp > 0 ? <Button type="primary" onClick={() => go("stamp")}>Review available proposals</Button> : null}
      {access.operate ? <Button onClick={() => navigate({ view: "operations", sourceId })}>Inspect Codex readiness and queues</Button> : <Text>Ask an operator to resolve a failed or unavailable Codex runtime.</Text>}
    </Space></Card> : null}
    {evidenceStage && canReview && documentId ? <>
      <Alert type="info" showIcon message="Review what this source contains" description="Use photos and pages to verify extracted facts. Reconciliation and edition tools apply when identities conflict or publication details need confirmation." />
      <Space wrap><Button type={stage === "evidence" ? "primary" : "default"} onClick={() => go("evidence")}>Source evidence</Button>
        <Button type={stage === "reconcile" ? "primary" : "default"} onClick={() => go("reconcile")}>Reconcile candidates{source.evidenceReview?.unclusteredCandidates ? ` (${source.evidenceReview.unclusteredCandidates})` : ""}</Button>
        <Button type={stage === "editions" ? "primary" : "default"} onClick={() => go("editions")}>Edition details</Button><Button onClick={() => go("stamp")}>Continue to Final Stamp</Button></Space>
      {stage === "evidence" ? <EvidenceWorkspace key={`${documentId}:${subjectId ?? ""}`} sourceDocumentId={documentId} {...(subjectId ? { initialSubjectId: subjectId } : {})} canOperate={access.operate} canSubmit={access.submit} /> : stage === "reconcile" ? <ReconciliationWorkspace key={`${documentId}:${subjectId ?? ""}`} sourceDocumentId={documentId} {...(subjectId ? { initialSubjectId: subjectId } : {})} canOperate={access.operate} canSubmit={access.submit} /> : <SourceEditions key={documentId} sourceDocumentId={documentId} canConfigure={access.configure} />}
    </> : null}
    {(stage === "stamp" || stage === "submit") && canReview && documentId ? <>
      {stage === "submit" && !access.submit ? <Alert type="info" showIcon message="A submit grant is needed to send proposals. You can inspect reviewed facts and existing receipts." /> : null}
      {source.evidenceReview && source.evidenceReview.totalSubjects > 0 ? <>
        <Alert type="info" showIcon message={`${source.evidenceReview.pending + source.evidenceReview.stale + source.evidenceReview.blocked} evidence subjects need review · ${source.evidenceReview.pendingPublication} await submission`} />
        <SourceSubjects key={documentId} documentId={documentId} onOpen={(subject) => navigate({ view: "source", sourceId, documentId, stage: subject.subjectKind === "reconciliation" ? "reconcile" : "evidence", subjectId: subject.subjectId })} />
      </> : null}
      {renderReview(documentId, stage)}
    </> : null}
    {currentStep >= 2 && (!canReview || !documentId) ? <Empty description={!canReview ? "A review grant is required for this step." : "Capture a source snapshot before reviewing it."} /> : null}
  </Space>;
}
