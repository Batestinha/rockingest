import { Alert, App, Button, Card, Checkbox, Collapse, Input, List, Modal, Radio, Select, Space, Tag, Typography } from "antd";
import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { evidenceApi, EVIDENCE_API } from "./evidenceApi.js";
import { CandidateIdentityEditor } from "./CandidateIdentityEditor.js";

export function ReconciliationMatchReview({ onChanged, onCluster, sourceDocumentId }: { onChanged: () => Promise<void>; onCluster: (id: string) => Promise<void>; sourceDocumentId?: string }) {
  const { message } = App.useApp();
  const [rows, setRows] = useState<Awaited<ReturnType<typeof evidenceApi.matches>>["matches"]>([]);
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<Awaited<ReturnType<typeof evidenceApi.matchDetail>>>();
  const [decision, setDecision] = useState<"same" | "distinct">();
  const [reason, setReason] = useState("");
  const [citations, setCitations] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [action, setAction] = useState<string>();
  const run = async (operation: () => Promise<void>) => { setBusy(true); try { await operation(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not review this source match."); } finally { setBusy(false); } };
  const load = async () => setRows((await evidenceApi.matches(offset, sourceDocumentId)).matches);
  useEffect(() => { void run(load); }, [offset, sourceDocumentId]);
  const inspect = async (id: string) => { setDetail(await evidenceApi.matchDetail(id)); setDecision(undefined); setCitations([]); setReason(""); setConfirmed(false); setAction(undefined); };
  return <Card title="Source identity decisions" extra={<Button icon={<RefreshCw size={15} />} onClick={() => void run(load)}>Refresh</Button>}>
    <List dataSource={rows} renderItem={(row) => <List.Item extra={<Button onClick={() => void run(() => inspect(row.matchId))}>Review identity</Button>}><List.Item.Meta title={<Space wrap><Tag color={row.status === "needs_match_review" ? "orange" : "default"}>{row.status.replaceAll("_", " ")}</Tag>{row.basis.replaceAll("_", " ")}</Space>} description={`${row.leftCandidateId} ↔ ${row.rightCandidateId}`} /></List.Item>} />
    <Space><Button disabled={!offset} onClick={() => setOffset((value) => value - 50)}>Previous</Button><Typography.Text>Page {offset / 50 + 1}</Typography.Text><Button disabled={rows.length < 50} onClick={() => setOffset((value) => value + 50)}>Next</Button></Space>
    <Modal open={Boolean(detail)} width={1100} title="Review the exact source identity evidence" footer={null} onCancel={() => setDetail(undefined)}>
      {detail ? <Space direction="vertical" className="full-width" size="large">
        {detail.stale ? <Alert type="warning" showIcon message="This match is stale" description="The source extraction or identity context changed. Compare the current source evidence before recording a new decision." /> : null}
        {action ? <Alert type="info" showIcon message={`Identity decision recorded; ${action.replaceAll("_", " ")} is still required`} description="Use the cluster controls to record this change explicitly, preserving its existing history." /> : null}
        <div className="evidence-editor-layout">{detail.candidates.map((candidate) => <Card key={candidate.id} title={candidate.name}>
          <Space direction="vertical" className="full-width"><Typography.Text>{candidate.entityType} · {candidate.identity.hierarchy.map((part) => part.name).join(" › ")}</Typography.Text><Typography.Text>Source label: {candidate.identity.sourceLabel ?? "Unknown"}</Typography.Text>
            <Typography.Text>Adjacent names: {candidate.identity.previousName ?? "Unknown"} / {candidate.identity.nextName ?? "Unknown"}</Typography.Text>
            {candidate.sourcePageId ? <a href={`${EVIDENCE_API}/source-pages/${candidate.sourcePageId}/image`} target="_blank" rel="noreferrer"><img className="evidence-source-preview" alt={`Source page for ${candidate.name}`} src={`${EVIDENCE_API}/source-pages/${candidate.sourcePageId}/image`} /></a> : null}
            <Collapse items={[{ key: "raw", label: "Source candidate and context", children: <pre className="json-evidence">{JSON.stringify(candidate, null, 2)}</pre> }, { key: "identity", label: "Correct source identity context", children: <CandidateIdentityEditor candidateId={candidate.id} onChanged={async () => { await inspect(detail.matchId); await onChanged(); }} /> }]} />
          </Space>
        </Card>)}</div>
        <List dataSource={detail.clusters} renderItem={(cluster) => <List.Item extra={<Button onClick={() => void run(async () => { await onCluster(cluster.clusterId); setDetail(undefined); })}>Open cluster</Button>}><Typography.Text>Cluster {cluster.clusterId} · revision {cluster.revision}{cluster.protectedHistory ? " · Sealed or submitted history" : ""}</Typography.Text></List.Item>} />
        <details><summary>Exact match evidence and citations</summary><pre className="json-evidence">{JSON.stringify({ detail: detail.detail, citations: detail.citations }, null, 2)}</pre></details>
        <Radio.Group aria-label="Identity decision" value={decision} onChange={(event) => setDecision(event.target.value)} options={[{ value: "same", label: "Same real entity" }, { value: "distinct", label: "Different entities" }]} />
        <Select mode="multiple" maxCount={100} className="full-width" aria-label="Identity decision citations" value={citations} onChange={setCitations} options={detail.citations.map((citation) => ({ value: citation.id, label: String(citation.citation.sourceText ?? citation.id) }))} placeholder="Choose source citations supporting the identity decision" />
        <Input.TextArea aria-label="Identity decision reason" value={reason} onChange={(event) => setReason(event.target.value)} maxLength={4000} placeholder="Explain the source hierarchy, labels, adjacent names, and any competing match" />
        <Checkbox checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}>I checked both sources, competing identities, and existing cluster history.</Checkbox>
        <Button type="primary" loading={busy} disabled={detail.stale || !decision || !reason.trim() || !citations.length || !confirmed} onClick={() => void run(async () => {
          const result = await evidenceApi.reviewMatch(detail.matchId, { requestId: crypto.randomUUID(), expectedIdentitySha256: detail.currentIdentitySha256, decision, reason, citationIds: citations, clusters: detail.clusters.map((cluster) => ({ clusterId: cluster.clusterId, expectedRevision: cluster.revision })) });
          await load(); await onChanged(); if (result.requiredAction) { setAction(result.requiredAction); setConfirmed(false); } else { setDetail(undefined); void message.success("Source identity decision recorded."); }
        })}>Record identity decision</Button>
      </Space> : null}
    </Modal>
  </Card>;
}
