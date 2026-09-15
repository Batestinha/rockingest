import { Alert, App, Button, Checkbox, Descriptions, Form, Input, InputNumber, List, Radio, Select, Space, Table, Tag, Typography } from "antd";
import { Plus, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { z } from "zod";
import type { FeatureCollection, Geometry } from "geojson";
import { AccessMapPayloadSchema, GeoreferenceJobCreateSchema, SourceAssetReviewPayloadSchema } from "@topomare/rockingest-core";
import { EvidenceImageEditor, type ImagePoint } from "./EvidenceImageEditor.js";
import { MapReferencePicker } from "./MapReferencePicker.js";
import { evidenceApi, EVIDENCE_API, type ReviewSubjectDto } from "./evidenceApi.js";

type AccessMap = z.infer<typeof AccessMapPayloadSchema>;
type Anchor = z.infer<typeof GeoreferenceJobCreateSchema>["anchors"][number];
export function GeoreferenceEditor({ subject, payload, asset, onChange, onReload, onOpenSubject }: {
  subject: ReviewSubjectDto; payload: AccessMap; asset: z.infer<typeof SourceAssetReviewPayloadSchema>; onChange: (payload: AccessMap) => void; onReload: () => Promise<void>; onOpenSubject: (id: string) => Promise<void>;
}) {
  const { message } = App.useApp();
  const [anchors, setAnchors] = useState<Anchor[]>((payload.georeferencing?.anchors ?? []).map(({ projectedCoordinates, reviewerUserId, ...anchor }) => anchor));
  const [pixel, setPixel] = useState<ImagePoint>();
  const [coordinate, setCoordinate] = useState<ImagePoint>();
  const [role, setRole] = useState<"fit" | "check">("fit");
  const [reference, setReference] = useState("");
  const [uncertainty, setUncertainty] = useState<number | null>(null);
  const [precision, setPrecision] = useState<number | null>(payload.georeferencing?.sourcePrecisionMeters ?? null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [jobs, setJobs] = useState<Awaited<ReturnType<typeof evidenceApi.georeferenceJobs>>["jobs"]>([]);
  const [geographicFeatures, setGeographicFeatures] = useState<FeatureCollection<Geometry>>();
  const [featureIds, setFeatureIds] = useState<string[]>([]);
  const [derived, setDerived] = useState<ReviewSubjectDto[]>([]);
  const load = async () => setJobs((await evidenceApi.georeferenceJobs(subject.subjectId)).jobs);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not update map alignment."); } finally { setBusy(false); } };
  useEffect(() => { void run(load); }, [subject.subjectId, subject.revision]);
  const saved = JSON.stringify(payload) === JSON.stringify(subject.payload);
  const geo = payload.georeferencing;
  useEffect(() => {
    setGeographicFeatures(undefined); if (!geo) return;
    let active = true;
    void evidenceApi.artifact(geo.computationArtifactId).then((artifact) => {
      const data = artifact.payload as Record<string, unknown>;
      const features = Array.isArray(data.geographicFeatures) ? data.geographicFeatures as Array<{ featureId: string; geometry: Geometry }> : [];
      if (active) setGeographicFeatures({ type: "FeatureCollection", features: features.map((feature) => ({ type: "Feature", id: feature.featureId, properties: { featureId: feature.featureId }, geometry: feature.geometry })) });
    }).catch((error) => { if (active) void message.error(error instanceof Error ? error.message : "Could not load computed geography."); });
    return () => { active = false; };
  }, [geo?.computationArtifactId]);
  const acceptable = Boolean(geo && geo.independentCheckErrorsMeters.length && geo.independentCheckErrorsMeters.every((check) => check.error <= 10) && geo.uncertaintyMeters <= 10 && geo.issues.length === 0);
  const stamped = Boolean(saved && !subject.stale && subject.stamp?.decision === "approve" && subject.stamp.revision === subject.revision && subject.stamp.dependencySha256 === subject.dependencySha256 && payload.state === "georeference_accepted");
  const add = () => {
    if (!pixel || !coordinate || uncertainty === null || !reference.trim()) return;
    setAnchors((current) => [...current, { id: crypto.randomUUID(), pixel: [pixel[0] * asset.width, pixel[1] * asset.height], coordinates: coordinate, crs: "EPSG:4326", role, reference: reference.trim(), uncertaintyMeters: uncertainty }]);
    setPixel(undefined); setCoordinate(undefined); setReference(""); setUncertainty(null);
  };
  return <Space direction="vertical" className="full-width" size="large">
    <Alert type="info" showIcon message="Use independent landmarks" description="Choose at least three non-collinear fitting anchors and a separate check point. Every independent check and the conservative total uncertainty must be at most 10 metres. Geography is valid only inside the accepted anchor extent." />
    {geo ? <>
      <Descriptions size="small" column={2} items={[
        { key: "state", label: "Alignment", children: <Tag color={acceptable ? "green" : "orange"}>{payload.state.replaceAll("_", " ")}</Tag> },
        { key: "uncertainty", label: "Conservative uncertainty", children: `${geo.uncertaintyMeters.toFixed(2)} m` },
        { key: "precision", label: "Source precision", children: `${geo.sourcePrecisionMeters.toFixed(2)} m` },
        { key: "tolerance", label: "Acceptance limit", children: "10 m for every check and total uncertainty" }
      ]} />
      <Table rowKey="anchorId" size="small" pagination={false} dataSource={[...geo.fitResidualsMeters.map((check) => ({ ...check, role: "Fit residual" })), ...geo.independentCheckErrorsMeters.map((check) => ({ ...check, role: "Independent check" }))]} columns={[
        { title: "Anchor", dataIndex: "anchorId" }, { title: "Role", dataIndex: "role" }, { title: "Error (m)", render: (_, row) => <Tag color={row.role === "Independent check" && row.error > 10 ? "red" : "default"}>{row.error.toFixed(3)}</Tag> }
      ]} />
      {geo.issues.length ? <Alert type="warning" showIcon message="Alignment is not acceptable" description={geo.issues.join(" · ")} /> : null}
      <Checkbox checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}>I checked every reference, independent check, and the valid geographic extent.</Checkbox>
      <Space wrap><Button disabled={!acceptable || !confirmed} onClick={() => onChange({ ...payload, state: "georeference_accepted", georeferencing: { ...geo, state: "georeference_accepted" } })}>Accept measured alignment for review</Button>
        <Button onClick={() => { const { georeferencing, ...imageOnly } = payload; onChange({ ...imageOnly, state: "image_only" }); }}>Keep map image-only</Button></Space>
    </> : <Tag>Image-only map</Tag>}
    <div className="evidence-editor-layout">
      <EvidenceImageEditor imageUrl={`${EVIDENCE_API}/evidence/assets/${asset.assetId}/image`} width={asset.width} height={asset.height} overlays={geo ? [{ id: "validity-extent", label: "Valid geographic extent", closed: true, paths: [[...geo.validityExtent, geo.validityExtent[0]!].map(([x, y]) => [x / asset.width, y / asset.height] as ImagePoint)] }] : []} onPick={setPixel}
        markers={[...anchors.map((anchor, index) => ({ id: anchor.id, point: [anchor.pixel[0] / asset.width, anchor.pixel[1] / asset.height] as ImagePoint, label: `${index + 1} ${anchor.role}` })), ...(pixel ? [{ id: "new", point: pixel, label: "New anchor" }] : [])]} />
      <MapReferencePicker value={coordinate} onChange={setCoordinate} markers={anchors.map((anchor) => ({ id: anchor.id, coordinates: anchor.coordinates, role: anchor.role }))} geographicFeatures={geographicFeatures} />
    </div>
    {geo ? <Typography.Text type="secondary">The left image shows the valid source extent. Green geometry on the reference map shows the computed geographic placement; it requires a separate accepted alignment and human Final Stamp.</Typography.Text> : null}
    <Form layout="vertical">
      <Space wrap align="start">
        <Form.Item label="Source image point"><Typography.Text>{pixel ? `${(pixel[0] * asset.width).toFixed(1)}, ${(pixel[1] * asset.height).toFixed(1)} px` : "Select on the source image"}</Typography.Text></Form.Item>
        <Form.Item label="Reference point"><Typography.Text>{coordinate ? `${coordinate[0].toFixed(7)}, ${coordinate[1].toFixed(7)}` : "Select on the reference map"}</Typography.Text></Form.Item>
        <Form.Item label="Anchor role"><Radio.Group value={role} onChange={(event) => setRole(event.target.value)} options={[{ value: "fit", label: "Fit transform" }, { value: "check", label: "Independent check" }]} /></Form.Item>
        <Form.Item label="Reference uncertainty (metres)"><InputNumber min={0} value={uncertainty} onChange={setUncertainty} /></Form.Item>
      </Space>
      <Form.Item label="Reference evidence" required><Input.TextArea value={reference} onChange={(event) => setReference(event.target.value)} rows={2} maxLength={4000} placeholder="Identify the landmark, reference source, and how its uncertainty was established" /></Form.Item>
      <Button icon={<Plus size={16} />} disabled={!pixel || !coordinate || uncertainty === null || !reference.trim() || anchors.length >= 64} onClick={add}>Add anchor</Button>
    </Form>
    <List dataSource={anchors} renderItem={(anchor, index) => <List.Item actions={[<Button key="remove" aria-label={`Remove draft anchor ${index + 1}`} icon={<Trash2 size={15} />} onClick={() => setAnchors((current) => current.filter((item) => item.id !== anchor.id))} />]}>
      <List.Item.Meta title={<Space><Tag>{index + 1} · {anchor.role}</Tag><Typography.Text>{anchor.coordinates.map((value) => value.toFixed(7)).join(", ")} · ±{anchor.uncertaintyMeters} m</Typography.Text></Space>} description={anchor.reference} />
    </List.Item>} />
    <Space wrap><Typography.Text>Precision of the source drawing (metres)</Typography.Text><InputNumber min={0} value={precision} onChange={setPrecision} />
      <Button type="primary" disabled={!saved || precision === null || anchors.filter((anchor) => anchor.role === "fit").length < 3 || !anchors.some((anchor) => anchor.role === "check")} loading={busy} onClick={() => void run(async () => {
        await evidenceApi.georeference(subject.subjectId, { requestId: crypto.randomUUID(), expectedRevision: subject.revision, assetId: asset.assetId, anchors, sourcePrecisionMeters: precision }); await load(); void message.success("Alignment queued. Its measurements will be available for review when computation finishes.");
      })}>Compute alignment</Button></Space>
    {!saved ? <Typography.Text type="warning">Save this evidence revision before requesting a computation.</Typography.Text> : null}
    <Space direction="vertical" className="full-width">
      <Typography.Title level={5}>Prepare geographic features for separate review</Typography.Title>
      <Select mode="multiple" maxCount={250} className="full-width" aria-label="Accepted map features to interpret geographically" value={featureIds} onChange={setFeatureIds} options={payload.features.filter((feature) => feature.disposition === "accepted").map((feature) => ({ value: feature.id, label: `${feature.label || "Unlabelled"} · ${feature.kind.replaceAll("_", " ")}` }))} placeholder="Select the accepted map features to interpret" />
      <Button loading={busy} disabled={!stamped || !featureIds.length} onClick={() => void run(async () => {
        const result = await evidenceApi.geographicFeatures(subject.subjectId, { requestId: crypto.randomUUID(), expectedRevision: subject.revision, mapStampId: subject.stamp!.id, featureIds });
        setDerived(result.subjects); if (result.issues.length) void message.warning(result.issues.map((issue) => issue.message).join(" · "));
        if (result.subjects.length) void message.success(`${result.subjects.length} unresolved geographic drafts created for human review.`);
      })}>Create geographic review drafts</Button>
      {!stamped ? <Typography.Text type="secondary">Save and apply a current Final Stamp to the accepted alignment first.</Typography.Text> : null}
      <List dataSource={derived} renderItem={(item) => <List.Item extra={<Button onClick={() => void run(() => onOpenSubject(item.subjectId))}>Review geographic feature</Button>}>{String(item.payload.label)} · {String(item.payload.kind)}</List.Item>} />
    </Space>
    <List header={<Space><Typography.Text strong>Computation history</Typography.Text><Button icon={<RefreshCw size={15} />} loading={busy} onClick={() => void run(load)}>Refresh</Button></Space>} dataSource={jobs} renderItem={(job) => <List.Item extra={job.state === "succeeded" ? <Button disabled={job.expectedRevision !== subject.revision || !saved} loading={busy} onClick={() => void run(async () => { await evidenceApi.importGeoreference(subject.subjectId, job.id, subject.revision); await onReload(); })}>Load measured result</Button> : undefined}>
      <List.Item.Meta title={<Space><Tag>{job.state}</Tag><Typography.Text>Revision {job.expectedRevision}</Typography.Text></Space>} description={job.errorCode ?? job.createdAt} />
    </List.Item>} />
  </Space>;
}
