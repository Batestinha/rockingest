import { Alert, App, Button, Card, Checkbox, Collapse, Descriptions, Drawer, Empty, Form, Input, List, Modal, Pagination, Radio, Select, Space, Table, Tabs, Tag, Typography } from "antd";
import { GitMerge, GitFork, Plus, RefreshCw, Search } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import type { FieldResolution } from "@topomare/rockingest-core";
import { displayEvidenceValue, evidenceApi, evidenceLabel, EVIDENCE_API, type ClusterDetail, type ClusterSummary } from "./evidenceApi.js";
import { SubjectStampPanel } from "./SubjectStampPanel.js";
import { SubjectPublicationPanel } from "./SubjectPublicationPanel.js";
import { ReconciliationMatchReview } from "./ReconciliationMatchReview.js";
import { CandidateIdentityEditor } from "./CandidateIdentityEditor.js";
import { EvidenceValueEditor } from "./EvidenceValueEditor.js";

const { Text, Title, Paragraph } = Typography;
const pretty = (value: unknown) => JSON.stringify(value, null, 2);

function FieldReview({ cluster, field, documents, onChanged }: {
  cluster: ClusterDetail; field: FieldResolution; documents: Array<{ id: string; originalFilename: string }>; onChanged: () => Promise<void>;
}) {
  const { message } = App.useApp();
  const [chosen, setChosen] = useState<string>();
  const [value, setValue] = useState<unknown>(field.value ?? null);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const sourceName = (id: string) => documents.find((document) => document.id === id)?.originalFilename ?? `Source ${id.slice(0, 8)}`;
  const save = async () => {
    const observation = field.alternatives.find((item) => item.id === chosen);
    if (!observation) return;
    setSaving(true);
    try {
      await evidenceApi.clusterMutation(cluster.subjectId, "override", { requestId: crypto.randomUUID(), expectedRevision: cluster.revision, reason,
        safetyAcknowledged: false, changes: [{ field: field.field, value, citationIds: observation.citationIds }] });
      await onChanged();
      void message.success("Field decision appended with source citations.");
    } catch (error) { void message.error(error instanceof Error ? error.message : "Could not save the field decision."); }
    finally { setSaving(false); }
  };
  return <Space direction="vertical" className="full-width">
    <Space wrap><Tag color={field.status === "resolved" ? "green" : "orange"}>{field.status}</Tag><Text>{field.basis.replaceAll("_", " ")}</Text></Space>
    <Paragraph><Text strong>Selected value: </Text>{displayEvidenceValue(field.value)}</Paragraph>
    <List size="small" dataSource={field.alternatives} renderItem={(observation) => {
      const member = cluster.members.find((candidate) => candidate.id === observation.candidateId);
      const sourceText = observation.citationIds.map((id) => cluster.citations.find((citation) => citation.id === id)?.citation.sourceText)
        .filter((text): text is string => typeof text === "string" && Boolean(text.trim()));
      return <List.Item>
      <Space direction="vertical" size={2} className="full-width">
        <Space wrap><Text strong>{displayEvidenceValue(observation.value)}</Text>{field.selectedObservationIds.includes(observation.id) ? <Tag color="green">Selected</Tag> : null}</Space>
        <Text type="secondary">{sourceName(observation.sourceDocumentId)} · {observation.confirmedDate ? `${observation.confirmedDate.value} (${observation.confirmedDate.precision})` : "Edition date unconfirmed"} · {observation.origin.replaceAll("_", " ")}</Text>
        {member?.sourcePageId ? <a href={`${EVIDENCE_API}/source-pages/${member.sourcePageId}/image`} target="_blank" rel="noreferrer">Open source page for {member.name}</a> : null}
        {sourceText.map((text, index) => <Paragraph key={index} ellipsis={{ rows: 3, expandable: true, symbol: "Show full citation" }}>{text}</Paragraph>)}
        <details><summary>Citation references</summary><Text copyable>{observation.citationIds.join(" · ")}</Text></details>
      </Space>
    </List.Item>;
    }} />
    <Collapse items={[{ key: "override", label: "Record a human field decision", children: <Space direction="vertical" className="full-width">
      <Select className="full-width" aria-label={`Evidence supporting ${field.field}`} value={chosen} placeholder="Choose supporting source evidence"
        options={field.alternatives.map((observation) => ({ value: observation.id, label: `${displayEvidenceValue(observation.value)} · ${sourceName(observation.sourceDocumentId)}` }))}
        onChange={(id) => { setChosen(id); setValue(field.alternatives.find((item) => item.id === id)?.value ?? null); }} />
      {chosen ? <Form layout="vertical"><Form.Item label="Chosen source value">
        <EvidenceValueEditor key={chosen} label={`Chosen value for ${field.field}`} value={value} onChange={setValue} />
      </Form.Item></Form> : null}
      <Text type="secondary">Check this value against the selected source. Any correction keeps that source's citations and your reason.</Text>
      <Input.TextArea aria-label="Field decision reason" value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Why this source supports the chosen value" maxLength={4000} />
      <Button type="primary" disabled={!chosen || !reason.trim()} loading={saving} onClick={() => void save()}>Save field decision</Button>
    </Space> }]} />
  </Space>;
}

function SplitCluster({ cluster, onClose, onChanged }: { cluster: ClusterDetail; onClose: () => void; onChanged: () => Promise<void> }) {
  const { message } = App.useApp();
  const [groupCount, setGroupCount] = useState(2);
  const [groups, setGroups] = useState<Record<string, number>>(Object.fromEntries(cluster.members.map((member, index) => [member.id, Math.min(index, 1)])));
  const [survivor, setSurvivor] = useState<number>();
  const [confirmed, setConfirmed] = useState(false);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [splitCitations, setSplitCitations] = useState(cluster.citationIds.length <= 100 ? cluster.citationIds : []);
  const partitions = Array.from({ length: groupCount }, (_, index) => cluster.members.filter((member) => groups[member.id] === index).map((member) => member.id));
  const save = async () => {
    setSaving(true);
    try {
      await evidenceApi.split(cluster.subjectId, { requestId: crypto.randomUUID(), expectedRevision: cluster.revision, groups: partitions,
        survivorGroupIndex: survivor, reason, citationIds: splitCitations, confirmSubmittedHistory: confirmed });
      await onChanged(); onClose(); void message.success("Split recorded. Each resulting cluster needs a new review.");
    } catch (error) { void message.error(error instanceof Error ? error.message : "Split failed."); }
    finally { setSaving(false); }
  };
  return <Modal title={`Split ${evidenceLabel(cluster)}`} open width={820} onCancel={onClose} okText="Record split" onOk={() => void save()} confirmLoading={saving}
    okButtonProps={{ disabled: survivor === undefined || partitions.some((group) => !group.length) || !reason.trim() || !splitCitations.length || (cluster.protectedHistory && !confirmed) }}>
    <Space direction="vertical" className="full-width" size="middle">
      <Alert type="info" showIcon message="Choose which group keeps this identity" description="The chosen group keeps the current cluster UUID. Other groups receive new identities. Previous stamps, submissions, and lineage remain recorded." />
      <Select aria-label="Number of resulting groups" value={groupCount} onChange={(count) => { setGroupCount(count); setSurvivor(undefined); setGroups((values) => Object.fromEntries(Object.entries(values).map(([id, group]) => [id, Math.min(group, count - 1)]))); }} options={Array.from({ length: Math.min(20, cluster.members.length) - 1 }, (_, index) => ({ value: index + 2, label: `${index + 2} groups` }))} />
      <List dataSource={cluster.members} renderItem={(member) => <List.Item extra={<Select<number> aria-label={`Group for ${member.name}`} value={groups[member.id] ?? 0} onChange={(group) => setGroups((values) => ({ ...values, [member.id]: group }))}
        options={partitions.map((_, index) => ({ value: index, label: `Group ${index + 1}` }))} />}><List.Item.Meta title={member.name} description={`${member.entityType} · source ${member.sourceDocumentId}`} /></List.Item>} />
      <Text strong>Group retaining {cluster.subjectId}</Text>
      <Radio.Group value={survivor} onChange={(event) => setSurvivor(Number(event.target.value))} options={partitions.map((group, index) => ({ value: index, label: `Group ${index + 1} (${group.length} source candidates)`, disabled: !group.length }))} />
      <Input.TextArea aria-label="Split reason" value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Explain why these source candidates describe different entities" maxLength={4000} />
      <Select mode="multiple" maxCount={100} className="full-width" aria-label="Citations supporting this split" value={splitCitations} onChange={setSplitCitations} options={cluster.citations.map((citation) => ({ value: citation.id, label: String(citation.citation.sourceText ?? citation.id) }))} placeholder="Select citations supporting this split" />
      {cluster.protectedHistory ? <Checkbox checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}>I reviewed the existing sealed or submitted history and selected the surviving identity.</Checkbox> : null}
    </Space>
  </Modal>;
}

export function ReconciliationWorkspace({ canOperate, canSubmit, sourceDocumentId, initialSubjectId, onSubjectChange }: {
  canOperate: boolean; canSubmit: boolean; sourceDocumentId?: string; initialSubjectId?: string; onSubjectChange?: (subjectId?: string) => void;
}) {
  const { message } = App.useApp();
  const [clusters, setClusters] = useState<ClusterSummary[]>([]);
  const [documents, setDocuments] = useState<Array<{ id: string; originalFilename: string }>>([]);
  const [documentOffset, setDocumentOffset] = useState(0);
  const [moreDocuments, setMoreDocuments] = useState(false);
  const [sourceIds, setSourceIds] = useState<string[]>(sourceDocumentId ? [sourceDocumentId] : []);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selected, setSelected] = useState<ClusterDetail>();
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [mergeOpen, setMergeOpen] = useState(false);
  const [splitOpen, setSplitOpen] = useState(false);
  const [mergeReason, setMergeReason] = useState("");
  const [mergeConfirmed, setMergeConfirmed] = useState(false);
  const [mergeDetails, setMergeDetails] = useState<ClusterDetail[]>([]);
  const [mergeCitations, setMergeCitations] = useState<string[]>([]);
  const [matches, setMatches] = useState<Array<Record<string, unknown>>>([]);
  const [createOpen, setCreateOpen] = useState(false);
  const [candidates, setCandidates] = useState<Awaited<ReturnType<typeof evidenceApi.candidates>>["candidates"]>([]);
  const [candidateOffset, setCandidateOffset] = useState(0);
  const [moreCandidates, setMoreCandidates] = useState(false);
  const [candidateIds, setCandidateIds] = useState<string[]>([]);
  const [createReason, setCreateReason] = useState("");
  const [identityConfirmed, setIdentityConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    setLoading(true);
    try { setClusters((await evidenceApi.clusters({ offset: (page - 1) * 50, ...(sourceDocumentId ? { sourceDocumentId } : {}) })).clusters); }
    catch (error) { void message.error(error instanceof Error ? error.message : "Could not load reconciliation."); }
    finally { setLoading(false); }
  }, [message, page, sourceDocumentId]);
  useEffect(() => { void load(); }, [load]);
  const loadDocuments = async (at = 0) => { const result = await evidenceApi.documents(at); setDocuments((current) => at ? [...current, ...result.documents] : result.documents); setDocumentOffset(at); setMoreDocuments(result.documents.length === 100); };
  const loadCandidates = async (at = 0) => { const result = await evidenceApi.candidates(at, sourceDocumentId); setCandidates((current) => at ? [...current, ...result.candidates] : result.candidates); setCandidateOffset(at); setMoreCandidates(at + result.candidates.length < result.pagination.total); };
  useEffect(() => { void loadDocuments().catch((error) => void message.error(error instanceof Error ? error.message : "Could not load source documents.")); }, []);
  const inspect = async (id: string) => {
    try { setSelected(await evidenceApi.cluster(id)); if (id !== initialSubjectId) onSubjectChange?.(id); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not load cluster."); }
  };
  useEffect(() => {
    if (!initialSubjectId) { setSelected(undefined); return; }
    let stopped = false;
    void evidenceApi.cluster(initialSubjectId).then((cluster) => {
      if (sourceDocumentId && !cluster.sourceDocumentIds.includes(sourceDocumentId)) throw new Error("This cluster does not belong to the selected source snapshot.");
      if (!stopped) setSelected(cluster);
    }).catch((error) => { if (!stopped) void message.error(error instanceof Error ? error.message : "Could not load cluster."); });
    return () => { stopped = true; };
  }, [initialSubjectId, sourceDocumentId, message]);
  const refreshDetail = async () => { if (selected) await inspect(selected.subjectId); await load(); };
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Reconciliation action failed."); } finally { setBusy(false); } };
  const merge = () => run(async () => {
    const result = await evidenceApi.merge({ requestId: crypto.randomUUID(), clusters: mergeDetails.map((item) => ({ clusterId: item.subjectId, expectedRevision: item.revision })),
      reason: mergeReason, citationIds: mergeCitations, confirmSubmittedHistory: mergeConfirmed });
    setMergeOpen(false); setSelectedIds([]); await load(); await inspect(result.cluster.subjectId);
  });
  const match = (applyUniqueMatches: boolean) => run(async () => {
    const result = await evidenceApi.match({ requestId: crypto.randomUUID(), sourceDocumentIds: sourceIds, applyUniqueMatches });
    setMatches(result.matches); await load();
  });
  return <Space direction="vertical" className="full-width" size="large">
    <div><Title level={2}>Reconcile source evidence</Title><Paragraph>Compare candidates across guidebooks, resolve conflicting fields, and review each identity before publication.</Paragraph></div>
    <Card title="Find source matches">
      <Space direction="vertical" className="full-width">
        <Select mode="multiple" aria-label="Sources to compare" className="full-width" value={sourceIds} onChange={setSourceIds} maxCount={20}
          options={documents.map((document) => ({ value: document.id, label: document.originalFilename }))} placeholder="Select at least two source documents" />
        {moreDocuments ? <Button loading={busy} onClick={() => void run(() => loadDocuments(documentOffset + 100))}>Load more source documents</Button> : null}
        <Space wrap><Button icon={<Search size={16} />} disabled={!canOperate || sourceIds.length < 2} loading={busy} onClick={() => void match(false)}>Compare sources</Button>
          <Button disabled={!canOperate || sourceIds.length < 2} loading={busy} onClick={() => void match(true)}>Create uniquely matched clusters</Button>
          <Button disabled={!canOperate || sourceIds.length === 0} loading={busy} onClick={() => void run(async () => { const result = await evidenceApi.backfill({ requestId: crypto.randomUUID(), limit: 50, sourceDocumentIds: sourceIds }); await load(); void message.success(`${result.clusters.length} eligible candidates from the selected sources prepared for review.`); })}>Prepare candidates from selected sources</Button></Space>
        {matches.length ? <Collapse items={[{ key: "matches", label: `${matches.length} match decisions`, children: <List size="small" dataSource={matches} renderItem={(item) => <List.Item><Space wrap><Tag color={item.status === "unique_match" ? "green" : "orange"}>{String(item.status)}</Tag><Text>{String(item.basis)}</Text><Text type="secondary">{String(item.leftCandidateId)} ↔ {String(item.rightCandidateId)}</Text></Space></List.Item>} /> }]} /> : null}
      </Space>
    </Card>
    <ReconciliationMatchReview {...(sourceDocumentId ? { sourceDocumentId } : {})} onChanged={refreshDetail} onCluster={inspect} />
    <Card title="Reconciliation clusters" extra={<Space><Button icon={<Plus size={16} />} onClick={() => void run(async () => { await loadCandidates(); setCreateOpen(true); })}>Create cluster</Button><Button icon={<GitMerge size={16} />} disabled={selectedIds.length < 2 || selectedIds.length > 20} onClick={() => void run(async () => {
      const details = await Promise.all(selectedIds.map((id) => evidenceApi.cluster(id)));
      setMergeDetails(details); const citations = [...new Set(details.flatMap((item) => item.citationIds))];
      setMergeCitations(citations.length <= 100 ? citations : []); setMergeConfirmed(false); setMergeOpen(true);
    })}>Merge selected</Button><Button icon={<RefreshCw size={16} />} onClick={() => void load()}>Refresh</Button></Space>}>
      <Table<ClusterSummary> rowKey="subjectId" loading={loading} dataSource={clusters} pagination={false}
        rowSelection={{ selectedRowKeys: selectedIds, onChange: (keys) => setSelectedIds(keys.map(String)), getCheckboxProps: (row) => ({ disabled: row.state !== "active" }) }}
        columns={[{ title: "Entity", key: "name", render: (_, row) => <Button type="link" onClick={() => void inspect(row.subjectId)}>{evidenceLabel(row)}</Button> },
          { title: "Type", dataIndex: "entityType" }, { title: "Sources", render: (_, row) => row.sourceDocumentIds.length },
          { title: "Review", render: (_, row) => <Space><Tag>{row.state}</Tag><Tag color={row.identityReviewRequired ? "orange" : "default"}>{row.identityReviewRequired ? "Identity review needed" : `Revision ${row.revision}`}</Tag></Space> }]} />
      <Pagination className="evidence-pagination" current={page} pageSize={50} total={(page - 1) * 50 + clusters.length + (clusters.length === 50 ? 1 : 0)} showSizeChanger={false} onChange={setPage} />
    </Card>
    <Drawer open={Boolean(selected)} width={1000} onClose={() => { setSelected(undefined); onSubjectChange?.(); }} title={selected ? evidenceLabel(selected) : "Cluster evidence"}>
      {selected ? <Space direction="vertical" className="full-width" size="large">
        <Space wrap><Tag>{selected.payload.entityType}</Tag><Text>{selected.payload.hierarchy.map((item) => item.name).join(" › ")}</Text><Text copyable>{selected.subjectId}</Text></Space>
        {selected.payload.identityReviewRequired ? <Alert type="warning" showIcon message="Identity needs an explicit review" /> : null}
        <Space><Button icon={<RefreshCw size={16} />} onClick={() => void run(async () => { await evidenceApi.clusterMutation(selected.subjectId, "refresh", { requestId: crypto.randomUUID(), expectedRevision: selected.revision, reason: "Recompute fields from current source editions, identity evidence, and policies" }); await refreshDetail(); })}>Refresh source decisions</Button>
          <Button icon={<GitFork size={16} />} disabled={selected.members.length < 2 || selected.payload.state !== "active"} onClick={() => setSplitOpen(true)}>Split cluster</Button></Space>
        <Tabs items={[
          { key: "identities", label: "Identity contexts", children: <Collapse items={selected.members.map((member) => ({ key: member.id, label: member.name, children: <CandidateIdentityEditor candidateId={member.id} onChanged={refreshDetail} /> }))} /> },
          { key: "fields", label: "Field decisions", children: <Collapse items={selected.payload.resolutions.map((field) => ({ key: field.field, label: <Space><Text strong>{field.field}</Text><Tag color={field.status === "unresolved" ? "orange" : "green"}>{field.status}</Tag></Space>, children: <FieldReview key={`${selected.revision}:${field.field}`} cluster={selected} field={field} documents={documents} onChanged={refreshDetail} /> }))} /> },
          { key: "sources", label: "Source candidates", children: <List dataSource={selected.members} renderItem={(member) => <List.Item><Space direction="vertical" className="full-width"><Text strong>{member.name}</Text><Text>Source {documents.find((document) => document.id === member.sourceDocumentId)?.originalFilename ?? member.sourceDocumentId}</Text>{member.sourcePageId ? <a href={`/api/workspace/v1/source-pages/${member.sourcePageId}/image`} target="_blank" rel="noreferrer">View source page</a> : null}<pre className="json-evidence">{pretty(member.payload)}</pre></Space></List.Item>} /> },
          { key: "history", label: "Lineage and citations", children: <Collapse items={[{ key: "citations", label: "Source citations", children: <pre className="json-evidence">{pretty(selected.citations)}</pre> }, { key: "lineage", label: "Merge and split history", children: <pre className="json-evidence">{pretty(selected.lineage)}</pre> }]} /> },
          { key: "stamp", label: "Final Stamp", children: <SubjectStampPanel key={`${selected.subjectId}:${selected.revision}`} subject={selected} onChanged={refreshDetail} /> },
          ...(canSubmit ? [{ key: "submission", label: "Catalog submission", children: <SubjectPublicationPanel key={`${selected.subjectId}:${selected.revision}:${selected.stamp?.id ?? "none"}`} subject={selected} /> }] : [])
        ]} />
      </Space> : <Empty />}
    </Drawer>
    {splitOpen && selected ? <SplitCluster cluster={selected} onClose={() => setSplitOpen(false)} onChanged={refreshDetail} /> : null}
    <Modal open={mergeOpen} title="Merge selected source identities" onCancel={() => setMergeOpen(false)} onOk={() => void merge()} confirmLoading={busy} okText="Record merge" okButtonProps={{ disabled: !mergeReason.trim() || !mergeConfirmed || !mergeCitations.length }}>
      <Space direction="vertical" className="full-width"><Alert showIcon type="info" message="The oldest selected cluster keeps its UUID" description="The merge appends lineage and invalidates affected reviews. Existing submissions remain in the history." />
        <List dataSource={mergeDetails} renderItem={(item) => <List.Item><Space direction="vertical"><Text strong>{evidenceLabel(item)} · revision {item.revision}</Text><Text code>{item.subjectId}</Text><Text>{item.members.length} source candidates{item.protectedHistory ? " · Has sealed or submitted history" : ""}</Text><Text>{item.payload.hierarchy.map((part) => part.name).join(" › ")}</Text></Space></List.Item>} />
        <Select mode="multiple" className="full-width" maxCount={100} aria-label="Citations supporting the merge" value={mergeCitations} onChange={setMergeCitations} placeholder="Choose citations supporting this identity decision"
          options={[...new Set(mergeDetails.flatMap((item) => item.citationIds))].map((id) => ({ value: id, label: id }))} />
        <Input.TextArea aria-label="Merge reason" value={mergeReason} onChange={(event) => setMergeReason(event.target.value)} placeholder="Source evidence showing these candidates describe the same entity" maxLength={4000} />
        <Checkbox checked={mergeConfirmed} onChange={(event) => setMergeConfirmed(event.target.checked)}>I reviewed these identities and any existing sealed or submitted history.</Checkbox></Space>
    </Modal>
    <Modal open={createOpen} title="Create a cluster from source candidates" onCancel={() => setCreateOpen(false)} confirmLoading={busy} okText="Create cluster"
      okButtonProps={{ disabled: !candidateIds.length || !createReason.trim() || !identityConfirmed }} onOk={() => void run(async () => { const result = await evidenceApi.createCluster({ requestId: crypto.randomUUID(), candidateIds, reason: createReason, confirmAmbiguousIdentity: identityConfirmed }); setCreateOpen(false); await load(); await inspect(result.subjectId); })}>
      <Space direction="vertical" className="full-width"><Select mode="multiple" className="full-width" aria-label="Source candidates" value={candidateIds} onChange={setCandidateIds} options={candidates.map((candidate) => ({ value: candidate.id, label: `${candidate.displayName ?? candidate.entityType} · ${candidate.sourceDocument.originalFilename}` }))} />
        {moreCandidates ? <Button loading={busy} onClick={() => void run(() => loadCandidates(candidateOffset + 200))}>Load more source candidates</Button> : null}
        <Input.TextArea aria-label="Cluster identity reason" value={createReason} onChange={(event) => setCreateReason(event.target.value)} placeholder="Explain the source identity evidence" maxLength={4000} />
        <Checkbox checked={identityConfirmed} onChange={(event) => setIdentityConfirmed(event.target.checked)}>I checked that the selected candidates describe one entity in the same hierarchy.</Checkbox></Space>
    </Modal>
  </Space>;
}
