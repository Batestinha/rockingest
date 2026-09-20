import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Collapse,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Image,
  Input,
  List,
  Progress,
  Space,
  Tabs,
  Tag,
  Typography,
  Upload
} from "antd";
import {
  Archive,
  CheckCircle2,
  FileText,
  Globe2,
  History,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  UploadCloud
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ACCEPTED_UPLOAD_TYPES,
  MAX_UPLOAD_BYTES,
  ingestApi,
  uploadDocument,
  cancelDocumentUpload,
  type DocumentPage,
  type SourceDocument,
  type WebSource
} from "./api.js";

const { Paragraph, Text, Title } = Typography;
const allowedExtensions = new Set(["pdf", "png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"]);

type UploadState = "queued" | "uploading" | "complete" | "failed" | "paused" | "cancelled";
interface QueuedUpload {
  id: string;
  file: File;
  status: UploadState;
  progress: number;
  note?: string;
  uploadId?: string;
}

function displayDate(value: unknown): string {
  if (typeof value !== "string" || !value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function value(item: Record<string, unknown>, key: string): string {
  const found = item[key];
  if (found === null || found === undefined || found === "") return "—";
  return typeof found === "object" ? JSON.stringify(found) : String(found);
}

function uploadValidation(file: File): string | null {
  if (file.size > MAX_UPLOAD_BYTES) return "File exceeds the 10 GB (10,000,000,000 bytes) limit.";
  if (!file.size) return "Source files must not be empty.";
  const extension = file.name.split(".").at(-1)?.toLowerCase() ?? "";
  const knownMime = ACCEPTED_UPLOAD_TYPES.includes(file.type as (typeof ACCEPTED_UPLOAD_TYPES)[number]);
  if (!knownMime && !allowedExtensions.has(extension)) return "Use PDF, PNG, JPEG, WebP, TIFF, or BMP.";
  return null;
}

function UploadQueue({ entries, pause, resume, cancel }: { entries: QueuedUpload[];
  pause: (entry: QueuedUpload) => void; resume: (entry: QueuedUpload) => void; cancel: (entry: QueuedUpload) => void }) {
  if (!entries.length) return null;
  return (
    <List
      size="small"
      className="upload-queue"
      dataSource={entries}
      renderItem={(entry) => (
        <List.Item>
          <div className="upload-row">
            <Space>
              <FileText size={16} />
              <Text strong>{entry.file.name}</Text>
              <Tag color={entry.status === "failed" ? "red" : entry.status === "complete" ? "green" : "blue"}>{entry.status}</Tag>
            </Space>
            <Progress percent={entry.progress} status={entry.status === "failed" ? "exception" : entry.status === "complete" ? "success" : "active"} size="small" />
            {entry.note ? <Text type={entry.status === "failed" ? "danger" : "secondary"}>{entry.note}</Text> : null}
            <Space>
              {entry.status === "uploading" ? <Button size="small" icon={<Pause size={14} />} onClick={() => pause(entry)}>Pause</Button> : null}
              {["failed", "paused"].includes(entry.status) ? <Button size="small" icon={<Play size={14} />} onClick={() => resume(entry)}>Resume</Button> : null}
              {!["complete", "cancelled"].includes(entry.status) ? <Button size="small" onClick={() => cancel(entry)}>Cancel transfer</Button> : null}
            </Space>
          </div>
        </List.Item>
      )}
    />
  );
}

function FileSources({ onOpenSource }: { onOpenSource: (id: string) => void }) {
  const { message, modal } = AntApp.useApp();
  const [documents, setDocuments] = useState<SourceDocument[]>([]);
  const [uploads, setUploads] = useState<QueuedUpload[]>([]);
  const [pages, setPages] = useState<DocumentPage[]>([]);
  const [selected, setSelected] = useState<SourceDocument>();
  const [loading, setLoading] = useState(true);
  const [pagesLoading, setPagesLoading] = useState(false);
  const uploadActive = useRef(false);
  const activeUpload = useRef<{ id: string; controller: AbortController } | undefined>(undefined);

  const loadDocuments = useCallback(async () => {
    try {
      const result = await ingestApi.documents();
      setDocuments(result.documents);
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "File sources could not be loaded.");
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => { void loadDocuments(); }, [loadDocuments]);
  useEffect(() => {
    const timer = window.setInterval(() => void loadDocuments(), 30000);
    return () => window.clearInterval(timer);
  }, [loadDocuments]);

  useEffect(() => {
    const next = uploads.find((entry) => entry.status === "queued");
    if (!next || uploadActive.current) return;
    uploadActive.current = true;
    const controller = new AbortController();
    activeUpload.current = { id: next.id, controller };
    setUploads((current) => current.map((entry) => entry.id === next.id ? { ...entry, status: "uploading" } : entry));
    void uploadDocument(next.file, (progress) => {
      setUploads((current) => current.map((entry) => entry.id === next.id ? { ...entry, progress } : entry));
    }, { signal: controller.signal, onPhase: (phase, session) => {
      setUploads((current) => current.map((entry) => entry.id === next.id ? {
        ...entry, note: phase, ...(session ? { uploadId: session.uploadId } : {})
      } : entry));
    } }).then((result) => {
      setUploads((current) => current.map((entry) => entry.id === next.id ? {
        ...entry,
        status: "complete",
        progress: 100,
        note: result.reusedExisting ? "Identical immutable source reused; no duplicate was created." : "Captured and queued for deterministic parsing."
      } : entry));
    }).catch((reason: unknown) => {
      setUploads((current) => current.map((entry) => entry.id === next.id ? {
        ...entry,
        status: entry.status === "cancelled" ? "cancelled" : controller.signal.aborted ? "paused" : "failed",
        note: controller.signal.aborted ? "Transfer paused. Resume with the same source file." : reason instanceof Error ? reason.message : "Upload failed. Resume to retry."
      } : entry));
    }).finally(() => {
      uploadActive.current = false;
      if (activeUpload.current?.id === next.id) activeUpload.current = undefined;
      void loadDocuments();
    });
  }, [loadDocuments, uploads]);

  const pauseUpload = (entry: QueuedUpload) => {
    if (activeUpload.current?.id === entry.id) activeUpload.current.controller.abort();
  };
  const resumeUpload = (entry: QueuedUpload) => {
    setUploads((current) => current.map((item) => item.id === entry.id ? { ...item, status: "queued", note: "Resuming source transfer…" } : item));
  };
  const cancelUpload = async (entry: QueuedUpload) => {
    pauseUpload(entry);
    setUploads((current) => current.map((item) => item.id === entry.id ? { ...item, status: "paused", note: "Cancelling transfer…" } : item));
    try {
      await cancelDocumentUpload(entry.file, entry.uploadId);
      setUploads((current) => current.map((item) => item.id === entry.id ? { ...item, status: "cancelled", note: "Transfer cancelled." } : item));
    } catch (reason) { void message.error(reason instanceof Error ? reason.message : "Could not cancel the transfer."); }
  };

  const queueFile = (file: File) => {
    const error = uploadValidation(file);
    if (error) {
      void message.error(`${file.name}: ${error}`);
      return Upload.LIST_IGNORE;
    }
    const id = "uid" in file && typeof file.uid === "string" ? file.uid : `${file.name}-${file.size}-${file.lastModified}`;
    setUploads((current) => current.some((entry) => entry.id === id) ? current : [...current, { id, file, status: "queued", progress: 0 }]);
    return Upload.LIST_IGNORE;
  };

  const inspect = async (document: SourceDocument) => {
    setSelected(document);
    setPages([]);
    setPagesLoading(true);
    try {
      const result = await ingestApi.documentPages(document.id);
      setPages(result.pages);
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Evidence pages could not be loaded.");
    } finally {
      setPagesLoading(false);
    }
  };

  const reingest = (document: SourceDocument) => modal.confirm({
    title: `Re-ingest ${document.originalFilename}?`,
    content: "A new run will be appended. The source original and prior evidence remain immutable.",
    okText: "Queue new run",
    icon: <RotateCcw size={19} />,
    onOk: async () => {
      try {
        await ingestApi.reingestDocument(document.id);
        await loadDocuments();
        void message.success("A new ingestion run was queued.");
      } catch (reason) {
        void message.error(reason instanceof Error ? reason.message : "Could not queue a new ingestion run.");
        throw reason;
      }
    }
  });

  return (
    <Space direction="vertical" size="large" className="full-width">
      <Alert type="info" showIcon message="Upload and resume guidebooks" description="Sources are checked before capture. If a transfer stops, resume it here or select the same file after reopening this page. Unfinished transfers expire after 24 hours without progress." />
      <Upload.Dragger
        accept=".pdf,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp"
        multiple
        showUploadList={false}
        beforeUpload={queueFile}
      >
        <p><UploadCloud size={34} /></p>
        <p className="ant-upload-text">Choose or drop source files</p>
        <p className="ant-upload-hint">PDF, PNG, JPEG, WebP, TIFF, or BMP · up to 10 GB each · resumable transfer</p>
      </Upload.Dragger>
      <UploadQueue entries={uploads} pause={pauseUpload} resume={resumeUpload} cancel={(entry) => void cancelUpload(entry)} />
      <Card title={`Immutable file sources (${documents.length})`} loading={loading} extra={<Button icon={<RefreshCw size={15} />} onClick={() => void loadDocuments()}>Refresh</Button>}>
        {documents.length ? (
          <List
            dataSource={documents.filter((document) => document.sourceKind === "file_upload")}
            renderItem={(document) => {
              const activeRun = document.ingestionRuns?.find((run) => run.status === "queued" || run.status === "processing");
              return (
              <List.Item actions={[
                <Button key="workflow" type="primary" onClick={() => onOpenSource(document.id)}>Open workflow</Button>,
                <Button key="evidence" icon={<Archive size={15} />} onClick={() => void inspect(document)}>Evidence</Button>,
                <Button key="reingest" icon={<RotateCcw size={15} />} disabled={document.originalAvailable === false || Boolean(activeRun)} onClick={() => reingest(document)}>Re-ingest</Button>
              ]}>
                <List.Item.Meta
                  avatar={<FileText size={22} />}
                  title={<Space wrap><Text strong>{document.originalFilename}</Text><Tag>{document.status}</Tag>{activeRun ? <Tag color="blue">Run {activeRun.status}</Tag> : null}</Space>}
                  description={<Space direction="vertical" size={0}><Space wrap split="·"><Text type="secondary">{document.mediaType}</Text><Text type="secondary">{document.pageCount ?? 0} pages</Text><Text type="secondary">{document.candidateCount ?? 0} candidates</Text><Text code>{document.sha256.slice(0, 16)}…</Text></Space>{activeRun ? <Text type="secondary">A new run is already {activeRun.status}; prior evidence remains available.</Text> : null}</Space>}
                />
              </List.Item>
              );
            }}
          />
        ) : <Empty description="No uploaded file sources" />}
      </Card>
      <Drawer width={760} open={Boolean(selected)} onClose={() => setSelected(undefined)} title={selected?.originalFilename ?? "Source evidence"}>
        <Alert type="success" showIcon message="Immutable rendered evidence" description="These pages belong to a specific ingestion run and cannot be overwritten." />
        {pagesLoading ? <Progress percent={70} status="active" showInfo={false} /> : pages.length ? (
          <List
            dataSource={pages}
            renderItem={(page) => (
              <List.Item className="evidence-page">
                <Space direction="vertical" className="full-width">
                  <Text strong>Page {page.pageNumber}</Text>
                  {page.imageUrl ? <Image src={page.imageUrl} alt={`Immutable rendered page ${page.pageNumber}`} /> : null}
                  <Collapse size="small" items={[{ key: "text", label: "Extracted text and artifact", children: <><Paragraph className="source-text">{page.textPreview || "No extracted text."}</Paragraph><pre className="json-evidence">{JSON.stringify(page.artifact, null, 2)}</pre></> }]} />
                </Space>
              </List.Item>
            )}
          />
        ) : <Empty description="No rendered pages for the selected run" />}
      </Drawer>
    </Space>
  );
}

function WebHistory({ source, onClose, onChanged }: { source: WebSource | undefined; onClose: () => void; onChanged: () => Promise<void> }) {
  const { message } = AntApp.useApp();
  const [checks, setChecks] = useState<Record<string, unknown>[]>([]);
  const [snapshots, setSnapshots] = useState<Record<string, unknown>[]>([]);
  const [changes, setChanges] = useState<Record<string, unknown>[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    if (!source) return;
    setLoading(true);
    try {
      const [checkPage, snapshotPage, changePage] = await Promise.all([
        ingestApi.webSourceChecks(source.id), ingestApi.webSourceSnapshots(source.id), ingestApi.webSourceChanges(source.id)
      ]);
      setChecks(checkPage.checks);
      setSnapshots(snapshotPage.snapshots);
      setChanges(changePage.changes);
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Capture history could not be loaded.");
    } finally {
      setLoading(false);
    }
  }, [message, source]);

  useEffect(() => { void load(); }, [load]);

  const review = async (item: Record<string, unknown>, decision: "approved" | "rejected" | "needs_context") => {
    if (!source || typeof item.id !== "string") return;
    try {
      await ingestApi.reviewWebChange(source.id, item.id, { decision });
      void message.success(`Change marked ${decision.replaceAll("_", " ")}.`);
      await Promise.all([load(), onChanged()]);
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Change review failed.");
    }
  };

  const simpleList = (items: Record<string, unknown>[], dateKey: string, fields: string[]) => items.length ? (
    <List dataSource={items} loading={loading} renderItem={(item) => (
      <List.Item>
        <Descriptions size="small" column={1} className="full-width">
          <Descriptions.Item label="When">{displayDate(item[dateKey])}</Descriptions.Item>
          {fields.map((field) => <Descriptions.Item key={field} label={field.replaceAll(/([A-Z])/gu, " $1")}>{value(item, field)}</Descriptions.Item>)}
        </Descriptions>
      </List.Item>
    )} />
  ) : <Empty description="No immutable records yet" />;

  return (
    <Drawer width={760} open={Boolean(source)} onClose={onClose} title={<Space><History size={18} />{source?.displayName} capture history</Space>}>
      <Tabs items={[
        { key: "checks", label: `Checks (${checks.length})`, children: simpleList(checks, "requestedAt", ["status", "triggerKind", "attemptCount", "errorMessage", "snapshotId"]) },
        { key: "snapshots", label: `Snapshots (${snapshots.length})`, children: simpleList(snapshots, "capturedAt", ["status", "pageCount", "changeCount", "manifestSha256", "archiveSha256"]) },
        { key: "changes", label: `Changes (${changes.length})`, children: changes.length ? <List loading={loading} dataSource={changes} renderItem={(item) => (
          <List.Item actions={item.reviewStatus === "pending" ? [
            <Button key="approve" type="primary" size="small" onClick={() => void review(item, "approved")}>Approve</Button>,
            <Button key="context" size="small" onClick={() => void review(item, "needs_context")}>Needs context</Button>,
            <Button key="reject" danger size="small" onClick={() => void review(item, "rejected")}>Reject</Button>
          ] : []}>
            <List.Item.Meta title={<Space wrap><Text>{value(item, "currentTitle")}</Text><Tag>{value(item, "changeType")}</Tag><Tag color={item.safetySensitive === true ? "red" : "default"}>{value(item, "riskClass")} risk</Tag></Space>} description={<Space direction="vertical"><Text>{value(item, "normalizedUrl")}</Text><Text type="secondary">Review: {value(item, "reviewStatus")} · {displayDate(item.createdAt)}</Text></Space>} />
          </List.Item>
        )} /> : <Empty description="No detected changes" /> }
      ]} />
    </Drawer>
  );
}

function WebSources({ onOpenSource }: { onOpenSource: (id: string) => void }) {
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<{ displayName?: string; startUrl: string; sourceRights: string }>();
  const [sources, setSources] = useState<WebSource[]>([]);
  const [selected, setSelected] = useState<WebSource>();
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);

  const load = useCallback(async () => {
    try {
      const result = await ingestApi.webSources();
      setSources(result.webSources.filter((source) => source.monitoringStatus !== "archived"));
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Web sources could not be loaded.");
    } finally {
      setLoading(false);
    }
  }, [message]);
  useEffect(() => { void load(); }, [load]);

  const create = async (input: { displayName?: string; startUrl: string; sourceRights: string }) => {
    setCreating(true);
    try {
      await ingestApi.createWebSource(input);
      form.resetFields();
      void message.success("URL saved and its first capture check queued.");
      await load();
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Web source could not be created.");
    } finally {
      setCreating(false);
    }
  };

  const update = async (source: WebSource, monitoringStatus: "active" | "paused") => {
    try {
      await ingestApi.updateWebSource(source.id, { monitoringStatus });
      void message.success(`Monitoring ${monitoringStatus === "active" ? "resumed" : "paused"}.`);
      await load();
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Monitoring state could not be changed.");
    }
  };

  const check = async (source: WebSource) => {
    try {
      await ingestApi.checkWebSource(source.id);
      void message.success("A manual capture check was queued.");
      await load();
    } catch (reason) {
      void message.error(reason instanceof Error ? reason.message : "Capture check could not be queued.");
    }
  };

  return (
    <Space direction="vertical" size="large" className="full-width">
      <Alert type="info" showIcon message="Daily immutable web snapshots" description="New sources check immediately, then every 1,440 minutes. Sitemap discovery is bounded to 100 pages. Originals, manifests, page versions, and captured assets are append-only." />
      <Card title="Add monitored URL">
        <Form form={form} layout="vertical" initialValues={{ sourceRights: "unknown" }} onFinish={(input) => void create(input)}>
          <div className="web-source-form">
            <Form.Item name="startUrl" label="Start URL" rules={[{ required: true }, { type: "url" }]}><Input prefix={<Globe2 size={15} />} placeholder="https://example.org/guide" /></Form.Item>
            <Form.Item name="displayName" label="Display name"><Input placeholder="Optional label" /></Form.Item>
            <Form.Item name="sourceRights" label="Source rights" rules={[{ required: true }]}><Input placeholder="unknown" /></Form.Item>
            <Form.Item label=" "><Button htmlType="submit" type="primary" loading={creating} icon={<Globe2 size={16} />}>Add and check now</Button></Form.Item>
          </div>
        </Form>
      </Card>
      <Card title={`Monitored URLs (${sources.length})`} loading={loading} extra={<Button icon={<RefreshCw size={15} />} onClick={() => void load()}>Refresh</Button>}>
        {sources.length ? <List dataSource={sources} renderItem={(source) => (
          <List.Item actions={[
            <Button key="workflow" type="primary" onClick={() => onOpenSource(source.id)}>Open workflow</Button>,
            <Button key="history" icon={<History size={15} />} onClick={() => setSelected(source)}>History</Button>,
            <Button key="check" icon={<RefreshCw size={15} />} disabled={source.latestCheckStatus === "queued" || source.latestCheckStatus === "processing"} onClick={() => void check(source)}>Check now</Button>,
            source.monitoringStatus === "active"
              ? <Button key="pause" icon={<Pause size={15} />} onClick={() => void update(source, "paused")}>Pause</Button>
              : <Button key="resume" type="primary" icon={<Play size={15} />} onClick={() => void update(source, "active")}>Resume</Button>
          ]}>
            <List.Item.Meta
              avatar={<Globe2 size={22} />}
              title={<Space wrap><Text strong>{source.displayName}</Text><Tag color={source.monitoringStatus === "active" ? "green" : "default"}>{source.monitoringStatus}</Tag>{source.latestCheckStatus ? <Tag color={source.latestCheckStatus === "failed" ? "red" : "blue"}>{source.latestCheckStatus}</Tag> : null}</Space>}
              description={<Space direction="vertical" size={1}><Text ellipsis>{source.normalizedUrl}</Text><Text type="secondary">Next check {displayDate(source.nextCheckAt)} · {source.snapshotCount ?? 0} snapshots · {source.changeCount ?? 0} changes</Text></Space>}
            />
          </List.Item>
        )} /> : <Empty description="No monitored URLs" />}
      </Card>
      <WebHistory source={selected} onClose={() => setSelected(undefined)} onChanged={load} />
    </Space>
  );
}

export function Sources({ onOpenSource }: { onOpenSource: (id: string) => void }) {
  return (
    <Space direction="vertical" size="large" className="full-width page-stack">
      <div className="page-heading">
        <div><Text className="eyebrow">CAPTURE</Text><Title level={2}>Sources</Title><Text type="secondary">Add files and URLs without mutating prior evidence.</Text></div>
        <CheckCircle2 size={28} />
      </div>
      <Tabs size="large" items={[
        { key: "files", label: "Files", children: <FileSources onOpenSource={onOpenSource} /> },
        { key: "web", label: "Monitored URLs", children: <WebSources onOpenSource={onOpenSource} /> }
      ]} />
    </Space>
  );
}
