import { Alert, App, Button, Card, Input, List, Modal, Select, Space, Tag, Typography } from "antd";
import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { evidenceApi, EVIDENCE_API } from "./evidenceApi.js";

type Item = Awaited<ReturnType<typeof evidenceApi.items>>["items"][number];
export function RawEvidenceReview({ sourceDocumentId, onCreated }: { sourceDocumentId: string; onCreated: (id: string) => Promise<void> }) {
  const { message } = App.useApp();
  const [items, setItems] = useState<Item[]>([]);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Item>();
  const [mode, setMode] = useState<"coordinate" | "dismiss">("coordinate");
  const [kind, setKind] = useState<"parking" | "trailhead" | "access" | "hazard">();
  const [label, setLabel] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not interpret source evidence."); } finally { setBusy(false); } };
  const load = async () => setItems((await evidenceApi.items(sourceDocumentId, offset)).items);
  useEffect(() => { void run(load); }, [sourceDocumentId, offset]);
  return <Card title="Raw place, QR, and coordinate evidence" extra={<Button icon={<RefreshCw size={15} />} onClick={() => void run(load)}>Refresh</Button>}>
    <List dataSource={items} renderItem={(item) => <List.Item><Space direction="vertical" className="full-width"><Tag>{item.kind}</Tag>
      <details><summary>Inspect raw source observation</summary><pre className="json-evidence">{JSON.stringify(item.payload, null, 2)}</pre></details>
      {item.sourcePageId ? <a href={`${EVIDENCE_API}/source-pages/${item.sourcePageId}/image`} target="_blank" rel="noreferrer">View source page</a> : null}
      <Space wrap>{item.interpretations.map((interpretation) => <Button key={interpretation.subjectId} onClick={() => void run(() => onCreated(interpretation.subjectId))}>Open {interpretation.disposition} interpretation · revision {interpretation.revision}</Button>)}
        {item.coordinateInterpretation.eligible && !item.interpretations.length ? <Button onClick={() => { setSelected(item); setMode("coordinate"); setKind(undefined); setLabel(""); setReason(""); }}>Interpret coordinates</Button> : null}
        {!item.interpretations.length ? <Button onClick={() => { setSelected(item); setMode("dismiss"); setReason(""); }}>Record rejection for review</Button> : null}</Space>
      {item.interpretationsTruncated ? <Typography.Text type="warning">More linked interpretations exist; inspect this source's evidence review queue.</Typography.Text> : null}
      {item.coordinateInterpretation.issueCode ? <Typography.Text type="secondary">Coordinate interpretation: {item.coordinateInterpretation.issueCode.replaceAll("_", " ")}</Typography.Text> : null}
    </Space></List.Item>} />
    <Space><Button disabled={!offset} onClick={() => setOffset((value) => value - 50)}>Previous</Button><Typography.Text>Page {offset / 50 + 1}</Typography.Text><Button disabled={items.length < 50} onClick={() => setOffset((value) => value + 50)}>Next</Button></Space>
    <Modal open={Boolean(selected)} title={mode === "coordinate" ? "Interpret source coordinates" : "Record source evidence rejection"} onCancel={() => setSelected(undefined)} okText="Create review draft" confirmLoading={busy} okButtonProps={{ disabled: !reason.trim() || (mode === "coordinate" && (!kind || !label.trim())) }} onOk={() => void run(async () => {
      if (!selected) return;
      const body = { requestId: crypto.randomUUID(), reason };
      const subject = mode === "coordinate" ? await evidenceApi.interpretCoordinate(selected.id, { ...body, kind, label }) : await evidenceApi.dismissItem(selected.id, body);
      setSelected(undefined); await load(); await onCreated(subject.subjectId);
    })}>
      <Space direction="vertical" className="full-width"><Alert type="info" showIcon message="A separate human Final Stamp is required" description={mode === "coordinate" ? "Verify the printed axis order, datum, meaning, and uncertainty in the resulting draft. Parking and trailheads are distinct features." : "The raw source remains preserved. Review and stamp the rejection with its reason."} />
        {mode === "coordinate" ? <><Select className="full-width" aria-label="Meaning of the source coordinates" value={kind} onChange={setKind} placeholder="Choose the depicted meaning" options={["parking", "trailhead", "access", "hazard"].map((value) => ({ value, label: value }))} /><Input aria-label="Coordinate feature label" value={label} onChange={(event) => setLabel(event.target.value)} maxLength={4000} placeholder="Name this feature from its source context" /></> : null}
        <Input.TextArea aria-label="Interpretation reason" value={reason} onChange={(event) => setReason(event.target.value)} maxLength={4000} placeholder="Explain the source evidence and your interpretation" />
      </Space>
    </Modal>
  </Card>;
}
