import { Alert, App, Button, Checkbox, Collapse, Input, List, Select, Space, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { z } from "zod";
import { AccessMapPayloadSchema, SourceAssetReviewPayloadSchema, TopoMappingPayloadSchema } from "@topomare/rockingest-core";
import { EvidenceImageEditor, type ImagePoint, type ImageOverlay } from "./EvidenceImageEditor.js";
import { ReviewedTargetSelect } from "./ReviewedTargetSelect.js";
import { evidenceApi, EVIDENCE_API, type ReviewSubjectDto } from "./evidenceApi.js";
import { GeoreferenceEditor } from "./GeoreferenceEditor.js";
import { EvidenceSourceComparison } from "./EvidenceSourceComparison.js";

type Topo = z.infer<typeof TopoMappingPayloadSchema>;
type AccessMap = z.infer<typeof AccessMapPayloadSchema>;
type Raster = z.infer<typeof SourceAssetReviewPayloadSchema>;
export function TopoMapEditor({ subject, value, onChange, onReload, onOpenSubject }: {
  subject: ReviewSubjectDto; value: Record<string, unknown>; onChange: (payload: Record<string, unknown>, dependencies?: ReviewSubjectDto["dependencies"]) => void; onReload: () => Promise<void>; onOpenSubject: (id: string) => Promise<void>;
}) {
  const { message } = App.useApp();
  const isTopo = subject.subjectKind === "topo_mapping";
  // Saved payloads are validated on load; the parent validates each draft.
  // Keep temporary edits visible so errors can be corrected in place.
  const topo = isTopo ? value as Topo : undefined;
  const accessMap = !isTopo ? value as AccessMap : undefined;
  const payload = (topo ?? accessMap)!;
  const [asset, setAsset] = useState<Raster>();
  const [selectedId, setSelectedId] = useState<string>(payload.features[0]?.id ?? "");
  const [extendPath, setExtendPath] = useState(false);
  const [assetError, setAssetError] = useState<string>();
  const [loading, setLoading] = useState(false);
  const [matchEvidence, setMatchEvidence] = useState<Record<string, unknown>>();
  useEffect(() => {
    let active = true;
    setMatchEvidence(undefined);
    if (topo?.matchHypothesisArtifactId) void evidenceApi.artifact(topo.matchHypothesisArtifactId).then((result) => { if (active) setMatchEvidence(result); }).catch((error) => { if (active) void message.error(error instanceof Error ? error.message : "Could not load source matching evidence."); });
    return () => { active = false; };
  }, [topo?.matchHypothesisArtifactId]);
  useEffect(() => {
    let active = true;
    setAsset(undefined); setAssetError(undefined);
    if (!payload.assetSubjectId) { setAssetError("Choose and review a source raster before mapping this evidence."); return; }
    void evidenceApi.subject(payload.assetSubjectId).then((result) => {
      if (!active) return;
      setAsset(SourceAssetReviewPayloadSchema.parse(result.payload));
      if (!result.stamp || result.stamp.id !== payload.assetStampId || result.stale) setAssetError("The source raster changed or its Asset Stamp is stale. Select and review its current revision before saving a mapping.");
    }).catch((error) => { if (active) setAssetError(error instanceof Error ? error.message : "Source asset is unavailable."); });
    return () => { active = false; };
  }, [payload.assetSubjectId, payload.assetStampId]);
  const update = (next: Topo | AccessMap) => {
    const targets = next.features.flatMap((feature) => feature.target ? [feature.target] : []);
    const dependencies = subject.dependencies.filter((dependency) => !payload.features.some((feature) => feature.target?.clusterId === dependency.subjectId));
    for (const target of targets) if (!dependencies.some((dependency) => dependency.subjectId === target.clusterId)) dependencies.push({ subjectId: target.clusterId, revision: target.clusterRevision, stampId: target.clusterStampId });
    onChange(next, dependencies);
  };
  const updateFeature = (id: string, changes: Record<string, unknown>) => update({ ...payload, features: payload.features.map((feature) => feature.id === id ? { ...feature, ...changes } : feature) } as Topo | AccessMap);
  const selected = payload.features.find((feature) => feature.id === selectedId);
  const overlays: ImageOverlay[] = topo ? topo.features.map((feature) => ({ id: feature.id, label: feature.displayLabel, paths: feature.polylines, anchor: feature.labelAnchor, observedLabelBox: feature.observedLabelBox, rejected: feature.disposition === "rejected" })) : accessMap!.features.map((feature) => ({
    id: feature.id, label: feature.label, paths: feature.imageGeometry.type === "Point" ? [] : feature.imageGeometry.type === "LineString" ? [feature.imageGeometry.coordinates] : feature.imageGeometry.coordinates,
    point: feature.imageGeometry.type === "Point" ? feature.imageGeometry.coordinates : undefined, closed: feature.imageGeometry.type === "Polygon", rejected: feature.disposition === "rejected", dashed: feature.style === "dashed" || feature.style === "dotted", arrows: feature.arrows
  }));
  const geometry = (id: string, paths: ImagePoint[][], point?: ImagePoint) => {
    if (topo) updateFeature(id, { polylines: paths });
    else {
      const original = accessMap!.features.find((feature) => feature.id === id)!;
      updateFeature(id, { imageGeometry: original.imageGeometry.type === "Point" ? { type: "Point", coordinates: point } : original.imageGeometry.type === "Polygon" ? { type: "Polygon", coordinates: paths } : { type: "LineString", coordinates: paths[0] } });
    }
  };
  const draw = (kind: "line" | "polygon" | "point", points: ImagePoint[]) => {
    if (topo && extendPath && selectedId) {
      const feature = topo.features.find((item) => item.id === selectedId);
      if (feature && feature.polylines.length < 8) { updateFeature(selectedId, { polylines: [...feature.polylines, points] }); return; }
      void message.warning("A route feature can contain at most eight separate lines."); return;
    }
    if (payload.features.length >= 250) { void message.warning("This source supports at most 250 reviewed features."); return; }
    if (subject.citationIds.length > 100) { void message.warning("Choose a smaller, explicit citation set before adding a manual feature."); return; }
    const id = crypto.randomUUID();
    if (topo) update({ ...topo, features: [...topo.features, { id, polylines: [points], displayLabel: "", sourceAlternatives: [], citationIds: subject.citationIds, componentConfidences: {}, disposition: "unresolved" }] });
    else update({ ...accessMap!, features: [...accessMap!.features, { id, kind: kind === "point" ? "parking" : kind === "polygon" ? "depicted_boundary" : "approach", imageGeometry: kind === "point" ? { type: "Point", coordinates: points[0]! } : kind === "polygon" ? { type: "Polygon", coordinates: [points] } : { type: "LineString", coordinates: points }, label: "", alternatives: [], style: "unknown", arrows: [], connections: [], meaningConfirmed: false, disposition: "unresolved", citationIds: subject.citationIds }] });
    setSelectedId(id);
  };
  const rebindAsset = async () => {
    setLoading(true);
    try {
      if (!payload.assetSubjectId) throw new Error("This draft has no source asset binding.");
      const current = await evidenceApi.subject(payload.assetSubjectId);
      if (!current.stamp || current.stamp.decision !== "approve" || current.stale || current.stamp.revision !== current.revision) throw new Error("The source asset needs a current Asset Stamp first.");
      const dependencies = subject.dependencies.map((dependency) => dependency.subjectId === current.subjectId ? { subjectId: current.subjectId, revision: current.revision, stampId: current.stamp!.id } : dependency);
      const next = { ...payload, assetStampId: current.stamp.id };
      // The raster change invalidates all geographic computations.
      if (accessMap) { Object.assign(next, { state: "image_only" }); delete (next as Partial<AccessMap>).georeferencing; }
      onChange(next, dependencies); setAssetError(undefined);
    } catch (error) { void message.error(error instanceof Error ? error.message : "Could not rebind the source asset."); }
    finally { setLoading(false); }
  };
  return <Space direction="vertical" className="full-width" size="large">
    {assetError ? <Alert type="warning" showIcon message={assetError} action={<Button loading={loading} onClick={() => void rebindAsset()}>Use current Asset Stamp</Button>} /> : null}
    <div className="evidence-editor-layout">
      <div>{asset ? <EvidenceImageEditor imageUrl={`${EVIDENCE_API}/evidence/assets/${asset.assetId}/image`} width={asset.width} height={asset.height} overlays={overlays} selectedId={selectedId} onSelect={setSelectedId} onGeometry={geometry} onDraw={draw}
        onAnchor={topo ? (id, point) => updateFeature(id, { labelAnchor: point }) : undefined} onLabelBox={topo ? (id, box) => updateFeature(id, { observedLabelBox: box }) : undefined}
        onArrow={accessMap ? (id, point) => { const feature = accessMap.features.find((item) => item.id === id)!; if (feature.arrows.length < 100) updateFeature(id, { arrows: [...feature.arrows, point] }); else void message.warning("A map feature supports at most 100 source arrow positions."); } : undefined}
        allowPoint={!isTopo} allowPolygon={!isTopo} /> : <Typography.Text>Loading source raster…</Typography.Text>}</div>
      <Space direction="vertical" className="full-width" size="middle">
        <Select<string> className="full-width" aria-label="Source feature" value={selectedId || null} onChange={setSelectedId} options={payload.features.map((feature, index) => ({ value: feature.id, label: `${index + 1}. ${"displayLabel" in feature ? feature.displayLabel : feature.label} · ${feature.disposition}` }))} placeholder="Draw or select a source feature" />
        {selected ? <>
          <Input aria-label="Observed feature label" value={"displayLabel" in selected ? selected.displayLabel : selected.label} onChange={(event) => updateFeature(selected.id, { [isTopo ? "displayLabel" : "label"]: event.target.value })} placeholder="Source-local label" maxLength={4000} />
          <Space wrap>{("sourceAlternatives" in selected ? selected.sourceAlternatives : selected.alternatives).map((alternative, index) => <Tag key={index}>{alternative}</Tag>)}</Space>
          {topo ? <Checkbox checked={extendPath} onChange={(event) => setExtendPath(event.target.checked)}>Draw an additional line for this same logical route</Checkbox> : null}
          {!isTopo && "kind" in selected ? <><Select className="full-width" aria-label="Map feature kind" value={selected.kind} onChange={(kind) => updateFeature(selected.id, { kind })} options={["parking", "trailhead", "approach", "road", "sector", "depicted_boundary", "access", "hazard"].map((kind) => ({ value: kind, label: kind.replaceAll("_", " ") }))} />
            <Select className="full-width" aria-label="Map line style" value={selected.style} onChange={(style) => updateFeature(selected.id, { style })} options={["solid", "dashed", "dotted", "unknown"].map((style) => ({ value: style, label: style }))} />
            <Select mode="multiple" className="full-width" aria-label="Connected depicted features" value={selected.connections} onChange={(connections) => updateFeature(selected.id, { connections })} options={accessMap!.features.filter((feature) => feature.id !== selected.id).map((feature) => ({ value: feature.id, label: feature.label || feature.id }))} />
            <Space wrap>{selected.arrows.map((_, index) => <Tag key={index} closable onClose={() => updateFeature(selected.id, { arrows: selected.arrows.filter((_, at) => at !== index) })}>Source arrow {index + 1}</Tag>)}</Space>
            <Checkbox checked={selected.meaningConfirmed} onChange={(event) => updateFeature(selected.id, { meaningConfirmed: event.target.checked })}>I verified what this symbol or line means in this source.</Checkbox>
          </> : null}
          {matchEvidence ? <Collapse items={[{ key: "source-match", label: "Proposed source-local route matches", children: <><Typography.Paragraph>Choose a current reviewed route explicitly after checking these proposals and their source identity evidence.</Typography.Paragraph><pre className="json-evidence">{JSON.stringify((matchEvidence.payload as { matches?: Array<{ featureId: string }> })?.matches?.filter((match) => match.featureId === selected.id) ?? [], null, 2)}</pre></> }]} /> : null}
          <ReviewedTargetSelect value={selected.target} routeOnly={isTopo} placeOnly={!isTopo} onChange={(target) => {
            const { target: previous, ...withoutTarget } = selected;
            update({ ...payload, features: payload.features.map((feature) => feature.id === selected.id ? { ...withoutTarget, ...(target ? { target } : {}), disposition: isTopo ? target ? "mapped" : "unresolved" : selected.disposition } : feature) } as Topo | AccessMap);
          }} />
          <Select className="full-width" aria-label="Feature disposition" value={selected.disposition} onChange={(disposition) => {
            const { target, ...rest } = selected;
            update({ ...payload, features: payload.features.map((feature) => feature.id === selected.id ? { ...rest, ...(target && (disposition === "mapped" || !isTopo) ? { target } : {}), disposition } : feature) } as Topo | AccessMap);
          }} options={(isTopo ? [{ value: "unresolved", label: "Unresolved" }, { value: "mapped", label: "Mapped to reviewed route", disabled: !selected.target }, { value: "rejected", label: "Rejected as a route feature" }] : [{ value: "unresolved", label: "Unresolved" }, { value: "accepted", label: "Accepted interpretation" }, { value: "rejected", label: "Rejected interpretation" }])} />
          <Typography.Text type="secondary">Rejected features remain in the source inventory. Every accepted mapping keeps its source citations and exact target revision.</Typography.Text>
        </> : null}
      </Space>
    </div>
    {accessMap && asset ? <Collapse items={[{ key: "alignment", label: "Geographic alignment and independent checks", children: <GeoreferenceEditor subject={subject} payload={accessMap} asset={asset} onChange={(next) => update(next)} onReload={onReload} onOpenSubject={onOpenSubject} /> }]} /> : null}
    {asset ? <Collapse items={[{ key: "source-comparison", label: "Compare source interpretations", children: <EvidenceSourceComparison subject={subject} asset={asset} overlays={overlays} /> }]} /> : null}
    <List<Topo["features"][number] | AccessMap["features"][number]> size="small" dataSource={payload.features} renderItem={(feature, index) => <List.Item><Space wrap><Button type="link" onClick={() => setSelectedId(feature.id)}>Feature {index + 1}</Button><Typography.Text>{"displayLabel" in feature ? feature.displayLabel : feature.label}</Typography.Text><Tag color={feature.disposition === "unresolved" ? "orange" : "default"}>{feature.disposition}</Tag><Typography.Text type="secondary">{feature.citationIds.length} citations</Typography.Text></Space></List.Item>} />
  </Space>;
}
