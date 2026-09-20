import { Alert, App, Button, Collapse, Input, List, Space, Tabs, Tag, Typography } from "antd";
import { History, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { evidenceApi, type ReviewSubjectDto } from "./evidenceApi.js";
import { evidenceDraftDependencies, validateEvidenceDraft } from "./evidenceDraft.js";
import { GuidebookEvidenceEditor } from "./GuidebookEvidenceEditor.js";
import { TopoMapEditor } from "./TopoMapEditor.js";
import { SubjectStampPanel } from "./SubjectStampPanel.js";
import { SubjectPublicationPanel } from "./SubjectPublicationPanel.js";
import { VisualAssetStampBindings } from "./VisualAssetStampBindings.js";
import { useUnsavedNavigationGuard } from "./workflowNavigation.js";

export function EvidenceReviewPanel({ subject, onReload, onOpenSubject, onDirtyChange, canSubmit }: {
  subject: Awaited<ReturnType<typeof evidenceApi.subject>>; onReload: () => Promise<void>; onOpenSubject: (id: string) => Promise<void>; onDirtyChange: (dirty: boolean) => void; canSubmit: boolean;
}) {
  const { message } = App.useApp();
  const [draft, setDraft] = useState(subject.payload);
  const [dependencies, setDependencies] = useState(subject.dependencies);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState<Record<string, unknown>>();
  const errors = validateEvidenceDraft(subject.subjectKind, draft);
  const dirty = JSON.stringify(draft) !== JSON.stringify(subject.payload) || JSON.stringify(dependencies) !== JSON.stringify(subject.dependencies);
  useUnsavedNavigationGuard(dirty || Boolean(reason.trim()));
  useEffect(() => { onDirtyChange(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => { if (!dirty) return; const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; }; window.addEventListener("beforeunload", beforeUnload); return () => window.removeEventListener("beforeunload", beforeUnload); }, [dirty]);
  const update = (next: Record<string, unknown>, nextDependencies?: ReviewSubjectDto["dependencies"]) => { setDraft(next); if (nextDependencies) setDependencies(nextDependencies); };
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not update evidence."); } finally { setBusy(false); } };
  const save = () => run(async () => {
    await evidenceApi.revise(subject.subjectId, { requestId: crypto.randomUUID(), expectedRevision: subject.revision, payload: draft,
      dependencies: evidenceDraftDependencies(draft, dependencies, subject.payload), sourceDocumentIds: subject.sourceDocumentIds, citationIds: subject.citationIds, reason });
    await onReload(); void message.success("Evidence revision saved. Review the current revision before applying a Final Stamp.");
  });
  return <Space direction="vertical" className="full-width" size="large">
    <Space wrap><Tag>{subject.subjectKind.replaceAll("_", " ")}</Tag><Typography.Text>Revision {subject.revision}</Typography.Text><Typography.Text copyable>{subject.subjectId}</Typography.Text></Space>
    {subject.stale ? <Alert type="warning" showIcon message="This evidence needs a fresh review" description={subject.staleReasons.join(" · ")} /> : null}
    <Tabs items={[
      { key: "interpretation", label: "Interpretation", children: <Space direction="vertical" className="full-width" size="large">
        {["legend", "place_observation"].includes(subject.subjectKind) ? <VisualAssetStampBindings subject={subject} value={draft} dependencies={dependencies} onChange={setDependencies} onOpenSubject={onOpenSubject} /> : null}
        {["topo_mapping", "access_map"].includes(subject.subjectKind) ? <TopoMapEditor subject={subject} value={draft} onChange={update} onReload={onReload} onOpenSubject={onOpenSubject} /> : <GuidebookEvidenceEditor subject={subject} value={draft} onChange={update} />}
        {errors.length ? <Alert type="warning" showIcon message="Complete these fields before saving" description={<List size="small" dataSource={errors} renderItem={(error) => <List.Item>{error}</List.Item>} />} /> : null}
        <Input.TextArea aria-label="Evidence revision reason" value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Explain the corrections or source review supporting this revision" rows={2} maxLength={4000} />
        <Space wrap><Button type="primary" icon={<Save size={16} />} loading={busy} disabled={!reason.trim() || errors.length > 0} onClick={() => void save()}>Save evidence revision</Button>
          {dirty ? <Button onClick={() => { setDraft(subject.payload); setDependencies(subject.dependencies); }}>Discard unsaved edits</Button> : null}</Space>
      </Space> },
      { key: "sources", label: `Source citations (${subject.citations.length})`, children: <List dataSource={subject.citations} renderItem={(citation) => <List.Item><Space direction="vertical" className="full-width"><Typography.Text copyable>{citation.id}</Typography.Text>{citation.citation.sourceText ? <Typography.Paragraph className="source-text">{String(citation.citation.sourceText)}</Typography.Paragraph> : null}<pre className="json-evidence">{JSON.stringify(citation.citation.sourceLocator ?? citation.citation, null, 2)}</pre></Space></List.Item>} /> },
      { key: "stamp", label: "Final Stamp", children: dirty ? <Alert type="warning" showIcon message="Save or discard the current edits before reviewing a Final Stamp." /> : <SubjectStampPanel subject={subject} onChanged={onReload} /> },
      ...(canSubmit ? [{ key: "publication", label: "Catalog submission", children: dirty ? <Alert type="warning" showIcon message="Save or discard edits before submitting this evidence." /> : <SubjectPublicationPanel subject={subject} /> }] : []),
      { key: "history", label: "History", children: <Space direction="vertical" className="full-width"><Button icon={<History size={16} />} loading={busy} onClick={() => void run(async () => setHistory(await evidenceApi.history(subject.subjectId)))}>Load revision and stamp history</Button>{history ? <pre className="json-evidence">{JSON.stringify(history, null, 2)}</pre> : null}<Collapse items={[{ key: "bindings", label: "Current evidence bindings", children: <pre className="json-evidence">{JSON.stringify({ dependencies: subject.dependencies, dependencySha256: subject.dependencySha256, sourceDocumentIds: subject.sourceDocumentIds }, null, 2)}</pre> }]} /></Space> }
    ]} />
  </Space>;
}
