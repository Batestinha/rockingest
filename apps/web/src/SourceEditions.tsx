import { Alert, App, Button, Card, Checkbox, Collapse, Form, Input, List, Modal, Select, Space, Tabs, Tag, Typography } from "antd";
import { ArrowDown, ArrowUp, BookOpen, Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { evidenceApi, displayEvidenceValue } from "./evidenceApi.js";

const { Text, Paragraph } = Typography;
export function SourceEditions({ canConfigure, sourceDocumentId }: { canConfigure: boolean; sourceDocumentId?: string }) {
  const { message } = App.useApp();
  const [documents, setDocuments] = useState<Awaited<ReturnType<typeof evidenceApi.documents>>["documents"]>([]);
  const [works, setWorks] = useState<Awaited<ReturnType<typeof evidenceApi.sourceWorks>>["sourceWorks"]>([]);
  const [documentOffset, setDocumentOffset] = useState(0);
  const [moreDocuments, setMoreDocuments] = useState(false);
  const [workOffset, setWorkOffset] = useState(0);
  const [moreWorks, setMoreWorks] = useState(false);
  const [policyOffset, setPolicyOffset] = useState(0);
  const [morePolicies, setMorePolicies] = useState(false);
  const [documentId, setDocumentId] = useState<string | undefined>(sourceDocumentId);
  const [source, setSource] = useState<Awaited<ReturnType<typeof evidenceApi.editions>>>();
  const [workId, setWorkId] = useState<string>();
  const [editionLabel, setEditionLabel] = useState("");
  const [precision, setPrecision] = useState<"unknown" | "year" | "month" | "day">("unknown");
  const [date, setDate] = useState("");
  const [relationshipSource, setRelationshipSource] = useState<string>();
  const [relationshipKind, setRelationshipKind] = useState("new_edition_of");
  const [reason, setReason] = useState("");
  const [citations, setCitations] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [workOpen, setWorkOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [publisher, setPublisher] = useState("");
  const [authors, setAuthors] = useState("");
  const [citationOpen, setCitationOpen] = useState(false);
  const [pageNumber, setPageNumber] = useState("");
  const [sourceText, setSourceText] = useState("");
  const [policies, setPolicies] = useState<Array<Record<string, unknown>>>([]);
  const [policyId, setPolicyId] = useState<string>();
  const [priorityWorks, setPriorityWorks] = useState<string[]>([]);
  const [locationPath, setLocationPath] = useState("");
  const [entityType, setEntityType] = useState("");
  const [field, setField] = useState("");
  const [policyReason, setPolicyReason] = useState("");
  const [policyActive, setPolicyActive] = useState(true);
  const [busy, setBusy] = useState(false);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Source update failed."); } finally { setBusy(false); } };
  const loadDocuments = async (at = 0) => { const result = await evidenceApi.documents(at); setDocuments((current) => at ? [...current, ...result.documents] : result.documents); setDocumentOffset(at); setMoreDocuments(result.documents.length === 100); };
  const loadWorks = async (at = 0) => { const result = await evidenceApi.sourceWorks(at); setWorks((current) => at ? [...current, ...result.sourceWorks] : result.sourceWorks); setWorkOffset(at); setMoreWorks(result.sourceWorks.length === 100); };
  const loadPolicies = async (at = 0) => { const result = await evidenceApi.policies(at); setPolicies((current) => at ? [...current, ...result.policies] : result.policies); setPolicyOffset(at); setMorePolicies(result.policies.length === 100); };
  const loadSource = async () => { if (documentId) setSource(await evidenceApi.editions(documentId)); };
  useEffect(() => { void run(async () => { await Promise.all([loadDocuments(), loadWorks()]); if (canConfigure) await loadPolicies(); }); }, []);
  useEffect(() => { setSource(undefined); setConfirmed(false); setCitations([]); if (documentId) void run(loadSource); }, [documentId]);
  const latest = source?.assertions[0];
  const currentPolicy = policies.filter((item) => item.policyId === policyId).sort((a, b) => Number(b.version) - Number(a.version))[0];
  const choosePolicy = (id?: string) => {
    setPolicyId(id);
    const current = policies.filter((item) => item.policyId === id).sort((a, b) => Number(b.version) - Number(a.version))[0];
    setPriorityWorks((current?.sourceWorkIds as string[] | undefined) ?? []);
    setLocationPath(((current?.locationPath as string[] | undefined) ?? []).join(" / "));
    setEntityType(String(current?.entityType ?? "")); setField(String(current?.field ?? ""));
    setPolicyActive(current?.active !== false); setPolicyReason("");
  };
  const reorder = (index: number, direction: number) => setPriorityWorks((current) => {
    const next = [...current]; const other = index + direction;
    if (other >= 0 && other < next.length) [next[index], next[other]] = [next[other]!, next[index]!];
    return next;
  });
  return <Tabs items={[
    { key: "editions", label: "Works and editions", children: <Space direction="vertical" className="full-width" size="large">
      <Alert type="info" showIcon message="Confirm editions from the guidebook" description="File timestamps and repeated parser runs do not establish a newer edition or an independent source. Keep the date unknown when the source does not support it." />
      {!sourceDocumentId ? <Select className="full-width" showSearch optionFilterProp="label" aria-label="Source document" value={documentId} onChange={setDocumentId} placeholder="Select a source document" options={documents.map((document) => ({ value: document.id, label: document.originalFilename }))} /> : null}
      {moreDocuments ? <Button loading={busy} onClick={() => void run(() => loadDocuments(documentOffset + 100))}>Load more source documents</Button> : null}
      {source ? <Card title="Human edition assertion" extra={<Tag>Current revision {String(latest?.revision ?? 0)}</Tag>}><Space direction="vertical" className="full-width" size="middle">
        <Space.Compact className="full-width"><Select className="full-width" showSearch optionFilterProp="label" aria-label="Source work" value={workId} onChange={setWorkId} placeholder="The publication this file belongs to" options={works.map((work) => ({ value: work.id, label: `${work.title}${work.publisher ? ` · ${work.publisher}` : ""}` }))} /><Button icon={<Plus size={16} />} onClick={() => setWorkOpen(true)}>New work</Button></Space.Compact>
        {moreWorks ? <Button loading={busy} onClick={() => void run(() => loadWorks(workOffset + 100))}>Load more source works</Button> : null}
        <Input aria-label="Edition label" value={editionLabel} onChange={(event) => setEditionLabel(event.target.value)} placeholder="Edition label printed in the guidebook" maxLength={4000} />
        <Space wrap><Select aria-label="Edition date precision" value={precision} onChange={setPrecision} options={[{ value: "unknown", label: "Date unknown" }, { value: "year", label: "Year" }, { value: "month", label: "Month" }, { value: "day", label: "Day" }]} />
          {precision !== "unknown" ? <Input aria-label="Confirmed edition date" value={date} onChange={(event) => setDate(event.target.value)} placeholder={precision === "year" ? "YYYY" : precision === "month" ? "YYYY-MM" : "YYYY-MM-DD"} /> : null}</Space>
        <Space.Compact className="full-width"><Select className="full-width" allowClear aria-label="Related source edition" value={relationshipSource} onChange={setRelationshipSource} placeholder="Related source document, if known" options={documents.filter((document) => document.id !== documentId).map((document) => ({ value: document.id, label: document.originalFilename }))} /><Select aria-label="Edition relationship" value={relationshipKind} onChange={setRelationshipKind} options={[{ value: "new_edition_of", label: "New edition of" }, { value: "reprint_of", label: "Reprint of" }, { value: "translation_of", label: "Translation of" }, { value: "same_edition_as", label: "Same edition as" }]} /></Space.Compact>
        <Select className="full-width" mode="multiple" maxCount={100} aria-label="Edition citations" value={citations} onChange={setCitations} placeholder="Select source citations supporting this edition" options={source.citations.map((item) => ({ value: item.id, label: String(item.citation.sourceText ?? item.id) }))} />
        <Button onClick={() => setCitationOpen(true)}>Cite the edition page</Button>
        <Input.TextArea aria-label="Edition assertion reason" value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Why these source citations support this edition and date precision" maxLength={4000} />
        <Checkbox checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}>I verified the edition from the cited source.</Checkbox>
        <Button type="primary" icon={<BookOpen size={16} />} disabled={!workId || !editionLabel.trim() || !reason.trim() || !citations.length || !confirmed || (precision !== "unknown" && !date)} loading={busy}
          onClick={() => void run(async () => { await evidenceApi.confirmEdition(documentId!, { requestId: crypto.randomUUID(), expectedRevision: Number(latest?.revision ?? 0), sourceWorkId: workId, editionLabel,
            date: precision === "unknown" ? null : { precision, value: date }, ...(relationshipSource ? { relationship: { sourceDocumentId: relationshipSource, kind: relationshipKind } } : {}), reason, citationIds: citations }); setConfirmed(false); await loadSource(); void message.success("Edition assertion appended; affected evidence needs review again."); })}>Confirm edition</Button>
        <Collapse items={[{ key: "observations", label: "Source bibliography observations", children: <List dataSource={source.observations} renderItem={(item) => <List.Item><pre className="json-evidence">{JSON.stringify(item, null, 2)}</pre></List.Item>} /> },
          { key: "assertions", label: "Edition assertion history", children: <List dataSource={source.assertions} renderItem={(item) => <List.Item><Space direction="vertical"><Text strong>{String(item.edition_label)} · {String(item.date_value ?? "Date unknown")}</Text><Text>{String(item.reason)}</Text><Text type="secondary">Revision {String(item.revision)} · {String(item.created_at)}</Text></Space></List.Item>} /> }]} />
      </Space></Card> : null}
      <Modal open={workOpen} title="Record a source work" onCancel={() => setWorkOpen(false)} confirmLoading={busy} okButtonProps={{ disabled: !title.trim() }} onOk={() => void run(async () => { const result = await evidenceApi.createWork({ requestId: crypto.randomUUID(), title, ...(publisher ? { publisher } : {}), authors: authors.split(";").map((value) => value.trim()).filter(Boolean) }); await loadWorks(); setWorkId(String(result.id)); setWorkOpen(false); })}>
        <Form layout="vertical"><Form.Item label="Title" required><Input value={title} onChange={(event) => setTitle(event.target.value)} /></Form.Item><Form.Item label="Publisher"><Input value={publisher} onChange={(event) => setPublisher(event.target.value)} /></Form.Item><Form.Item label="Authors (separated by semicolons)"><Input value={authors} onChange={(event) => setAuthors(event.target.value)} /></Form.Item></Form>
      </Modal>
      <Modal open={citationOpen} title="Cite source evidence" onCancel={() => setCitationOpen(false)} confirmLoading={busy} okButtonProps={{ disabled: !pageNumber.trim() || !sourceText.trim() }} onOk={() => void run(async () => {
        const result = await evidenceApi.citation(documentId!, { requestId: crypto.randomUUID(), citation: { sourceText, sourceLocator: { page: pageNumber } } }); await loadSource(); setCitations((current) => [...current, result.citationId]); setCitationOpen(false);
      })}><Space direction="vertical" className="full-width"><Input aria-label="Source page or locator" value={pageNumber} onChange={(event) => setPageNumber(event.target.value)} placeholder="Printed page number or identifiable source section" /><Input.TextArea aria-label="Edition source excerpt" rows={4} value={sourceText} onChange={(event) => setSourceText(event.target.value)} placeholder="The source text supporting this edition assertion" maxLength={16000} /></Space></Modal>
    </Space> },
    ...(canConfigure ? [{ key: "policies", label: "Source priorities", children: <Space direction="vertical" className="full-width" size="middle">
      <Alert type="info" showIcon message="Priorities resolve eligible field conflicts" description="Comparable confirmed edition dates take precedence. The uniquely most specific matching policy applies when dates cannot resolve a conflict. Every policy change is retained." />
      <Select className="full-width" allowClear aria-label="Priority policy" value={policyId} onChange={choosePolicy} placeholder="Create a new policy" options={[...new Set(policies.map((item) => String(item.policyId)))].map((id) => ({ value: id, label: id }))} />
      {morePolicies ? <Button loading={busy} onClick={() => void run(() => loadPolicies(policyOffset + 100))}>Load more source policies</Button> : null}
      <Input aria-label="Priority location scope" value={locationPath} onChange={(event) => setLocationPath(event.target.value)} placeholder="Location path separated by /; blank applies across locations" />
      <Space><Input aria-label="Priority entity type" value={entityType} onChange={(event) => setEntityType(event.target.value)} placeholder="Entity type, or blank for all" /><Input aria-label="Priority field" value={field} onChange={(event) => setField(event.target.value)} placeholder="Field, or blank for all" /></Space>
      <Select mode="multiple" className="full-width" aria-label="Prioritized source works" value={priorityWorks} onChange={setPriorityWorks} options={works.map((work) => ({ value: work.id, label: work.title }))} placeholder="Choose source works in preference order" />
      {moreWorks ? <Button loading={busy} onClick={() => void run(() => loadWorks(workOffset + 100))}>Load more source works</Button> : null}
      <List dataSource={priorityWorks} renderItem={(id, index) => <List.Item actions={[<Button key="up" aria-label="Raise priority" disabled={!index} icon={<ArrowUp size={14} />} onClick={() => reorder(index, -1)} />, <Button key="down" aria-label="Lower priority" disabled={index === priorityWorks.length - 1} icon={<ArrowDown size={14} />} onClick={() => reorder(index, 1)} />]}>{index + 1}. {works.find((work) => work.id === id)?.title ?? id}</List.Item>} />
      <Checkbox checked={policyActive} onChange={(event) => setPolicyActive(event.target.checked)}>Policy active</Checkbox><Input.TextArea aria-label="Priority policy reason" value={policyReason} onChange={(event) => setPolicyReason(event.target.value)} placeholder="Reason for this priority order and scope" />
      <Button type="primary" loading={busy} disabled={!priorityWorks.length || !policyReason.trim()} onClick={() => void run(async () => { const id = policyId ?? crypto.randomUUID(); await evidenceApi.policy({ requestId: crypto.randomUUID(), policyId: id, expectedVersion: Number(currentPolicy?.version ?? 0), active: policyActive, locationPath: locationPath.split("/").map((value) => value.trim()).filter(Boolean), entityType: entityType || null, field: field || null, sourceWorkIds: priorityWorks, reason: policyReason }); setPolicies((await evidenceApi.policies()).policies); setPolicyId(id); void message.success("Priority policy version recorded."); })}>Record policy version</Button>
      <Collapse items={[{ key: "history", label: "Policy history", children: <List dataSource={policies} renderItem={(item) => <List.Item><Space direction="vertical"><Text>{String(item.policyId)} · version {String(item.version)}</Text><Text>{displayEvidenceValue(item.locationPath)} · {String(item.entityType ?? "All types")} · {String(item.field ?? "All fields")}</Text><Text>{String(item.reason)}</Text></Space></List.Item>} /> }]} />
    </Space> }] : [])
  ]} />;
}
