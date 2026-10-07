import { Alert, App, Button, Checkbox, Form, Input, InputNumber, List, Select, Space, Typography } from "antd";
import { Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { IdentityContextSchema, type IdentityContext } from "@topomare/rockingest-core";
import { evidenceApi, EVIDENCE_API } from "./evidenceApi.js";

export function CandidateIdentityEditor({ candidateId, onChanged }: { candidateId: string; onChanged: () => Promise<void> }) {
  const { message } = App.useApp();
  const [record, setRecord] = useState<Awaited<ReturnType<typeof evidenceApi.candidateIdentity>>>();
  const [identity, setIdentity] = useState<IdentityContext>();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const load = async () => { const result = await evidenceApi.candidateIdentity(candidateId); setRecord(result); setIdentity(result.candidate.identity); };
  useEffect(() => { void load().catch((error) => void message.error(error instanceof Error ? error.message : "Could not load candidate identity.")); }, [candidateId]);
  if (!record || !identity) return null;
  const text = (key: "section" | "subsection" | "sourceLabel" | "previousName" | "nextName" | "routeType" | "topic" | "safetyText", label: string) => <Form.Item label={label} key={key}><Input value={identity[key] ?? ""} maxLength={4000} onChange={(event) => { const next = { ...identity }; delete next[key]; setIdentity({ ...next, ...(event.target.value ? { [key]: event.target.value } : {}) }); }} /></Form.Item>;
  const parsed = IdentityContextSchema.safeParse(identity);
  return <Space direction="vertical" className="full-width">
    <Typography.Title level={4}>{record.candidate.name} · source identity</Typography.Title>
    <Alert type="info" showIcon message="Describe the source context" description="Use the printed hierarchy, labels, order, and adjacent names. Grades do not establish identity. Changing this context invalidates affected match decisions and reviews." />
    {record.candidate.sourcePageId ? <a href={`${EVIDENCE_API}/source-pages/${record.candidate.sourcePageId}/image`} target="_blank" rel="noreferrer">Open source page</a> : null}
    <Form layout="vertical">
      <List header="Hierarchy in source order" dataSource={identity.hierarchy} renderItem={(part, index) => <List.Item extra={<Button aria-label={`Remove hierarchy level ${index + 1}`} icon={<Trash2 size={15} />} onClick={() => setIdentity({ ...identity, hierarchy: identity.hierarchy.filter((_, at) => at !== index) })} />}>
        <Space><Select aria-label={`Hierarchy kind ${index + 1}`} value={part.kind} options={["area", "crag", "sector", "wall", "boulder", "route"].map((value) => ({ value, label: value }))} onChange={(kind) => setIdentity({ ...identity, hierarchy: identity.hierarchy.map((value, at) => at === index ? { ...value, kind } : value) })} />
          <Input aria-label={`Hierarchy name ${index + 1}`} value={part.name} onChange={(event) => setIdentity({ ...identity, hierarchy: identity.hierarchy.map((value, at) => at === index ? { ...value, name: event.target.value } : value) })} maxLength={4000} /></Space>
      </List.Item>} />
      <Button icon={<Plus size={15} />} disabled={identity.hierarchy.length >= 12} onClick={() => setIdentity({ ...identity, hierarchy: [...identity.hierarchy, { kind: "sector", name: "" }] })}>Add hierarchy level</Button>
      <Form.Item><Checkbox checked={identity.hierarchyCertain} onChange={(event) => setIdentity({ ...identity, hierarchyCertain: event.target.checked })}>The source clearly establishes this hierarchy.</Checkbox></Form.Item>
      {text("section", "Source section")}{text("subsection", "Source subsection")}{text("sourceLabel", "Printed route or item label")}
      <Form.Item label="Position in source list"><InputNumber min={0} value={identity.listPosition ?? null} onChange={(value) => { const next = { ...identity }; delete next.listPosition; setIdentity({ ...next, ...(value === null ? {} : { listPosition: value }) }); }} /></Form.Item>
      {text("previousName", "Previous adjacent source name")}{text("nextName", "Next adjacent source name")}{text("routeType", "Source route type")}{text("topic", "Observation topic")}{text("safetyText", "Exact access or hazard wording")}
      <Form.Item label="Citations supporting this context"><Select mode="multiple" maxCount={100} value={identity.citationIds} options={record.candidate.citationIds.map((id) => ({ value: id, label: id }))} onChange={(citationIds) => setIdentity({ ...identity, citationIds })} /></Form.Item>
      <Form.Item label="Reason" required><Input.TextArea value={reason} onChange={(event) => setReason(event.target.value)} maxLength={4000} placeholder="Explain the source evidence supporting this identity context" /></Form.Item>
    </Form>
    <details><summary>Exact source citations</summary><pre className="json-evidence">{JSON.stringify(record.citations, null, 2)}</pre></details>
    {!parsed.success ? <Alert type="warning" message={parsed.error.issues.map((issue) => `${issue.path.join(".")}: ${issue.message}`).join(" · ")} /> : null}
    <Button type="primary" loading={busy} disabled={!parsed.success || !reason.trim()} onClick={() => { setBusy(true); void evidenceApi.updateIdentity(candidateId, { requestId: crypto.randomUUID(), expectedRevision: record.candidate.identityRevision, identity, reason }).then(async () => { await load(); await onChanged(); void message.success("Source identity context appended. Recompute affected source matches."); }).catch((error) => void message.error(error instanceof Error ? error.message : "Could not update identity context.")).finally(() => setBusy(false)); }}>Save source identity context</Button>
  </Space>;
}
