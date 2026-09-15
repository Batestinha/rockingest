import { Alert, App, Button, Select, Space, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { AccessMapPayloadSchema, SourceAssetReviewPayloadSchema, TopoMappingPayloadSchema } from "@topomare/rockingest-core";
import type { z } from "zod";
import { EvidenceImageEditor, type ImageOverlay } from "./EvidenceImageEditor.js";
import { evidenceApi, evidenceLabel, EVIDENCE_API, type ReviewSubjectDto, type SubjectSummary } from "./evidenceApi.js";

type Raster = z.infer<typeof SourceAssetReviewPayloadSchema>;
export function EvidenceSourceComparison({ subject, asset, overlays }: { subject: ReviewSubjectDto; asset: Raster; overlays: ImageOverlay[] }) {
  const { message } = App.useApp();
  const [choices, setChoices] = useState<SubjectSummary[]>([]);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [selected, setSelected] = useState<{ subject: ReviewSubjectDto; asset: Raster; overlays: ImageOverlay[] }>();
  const [busy, setBusy] = useState(false);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not load source comparison."); } finally { setBusy(false); } };
  const load = async (at = 0) => {
    const result = await evidenceApi.subjects({ kind: subject.subjectKind, limit: 50, offset: at });
    const next = result.subjects.filter((item) => item.subjectId !== subject.subjectId);
    setChoices((current) => at ? [...current, ...next] : next); setOffset(at); setMore(result.subjects.length === 50);
  };
  useEffect(() => { void run(() => load()); }, [subject.subjectKind, subject.subjectId]);
  return <Space direction="vertical" className="full-width" size="middle">
    <Typography.Paragraph>Each source retains its own image, geometry, labels, and reviewed route associations. Compare the source interpretations before changing this draft.</Typography.Paragraph>
    <Select showSearch optionFilterProp="label" className="full-width" aria-label="Evidence source to compare" value={selected?.subject.subjectId} loading={busy} options={choices.map((item) => ({ value: item.subjectId, label: `${evidenceLabel(item)} · ${item.sourceDocumentIds.map((id) => id.slice(0, 8)).join(", ")} · revision ${item.revision}` }))} placeholder="Select another source topo or access map" onChange={(id) => void run(async () => {
      if (!id) return;
      const other = await evidenceApi.subject(id);
      const payload = subject.subjectKind === "topo_mapping" ? TopoMappingPayloadSchema.parse(other.payload) : AccessMapPayloadSchema.parse(other.payload);
      if (!payload.assetSubjectId) throw new Error("The compared source has no reviewed image asset yet.");
      const raster = SourceAssetReviewPayloadSchema.parse((await evidenceApi.subject(payload.assetSubjectId)).payload);
      const otherOverlays: ImageOverlay[] = payload.features.map((feature) => "polylines" in feature
        ? { id: feature.id, label: feature.displayLabel, paths: feature.polylines, anchor: feature.labelAnchor, observedLabelBox: feature.observedLabelBox, rejected: feature.disposition === "rejected" }
        : { id: feature.id, label: feature.label, paths: feature.imageGeometry.type === "Point" ? [] : feature.imageGeometry.type === "LineString" ? [feature.imageGeometry.coordinates] : feature.imageGeometry.coordinates,
          point: feature.imageGeometry.type === "Point" ? feature.imageGeometry.coordinates : undefined, arrows: feature.arrows, closed: feature.imageGeometry.type === "Polygon", dashed: feature.style === "dashed" || feature.style === "dotted", rejected: feature.disposition === "rejected" });
      setSelected({ subject: other, asset: raster, overlays: otherOverlays });
    })} />
    {more ? <Button loading={busy} onClick={() => void run(() => load(offset + 50))}>Load more source mappings</Button> : null}
    {selected ? <><Space><Tag>Compared revision {selected.subject.revision}</Tag><Tag>{selected.subject.stamp?.decision === "approve" && !selected.subject.stale ? "Stamped source interpretation" : "Needs source review"}</Tag></Space>
      {selected.subject.stale ? <Alert type="warning" showIcon message="The compared interpretation is stale" description={selected.subject.staleReasons.join(" · ")} /> : null}
      <div className="evidence-editor-layout"><div><Typography.Text strong>Current draft</Typography.Text><EvidenceImageEditor imageUrl={`${EVIDENCE_API}/evidence/assets/${asset.assetId}/image`} width={asset.width} height={asset.height} overlays={overlays} /></div>
        <div><Typography.Text strong>Compared source revision</Typography.Text><EvidenceImageEditor key={selected.subject.subjectId} imageUrl={`${EVIDENCE_API}/evidence/assets/${selected.asset.assetId}/image`} width={selected.asset.width} height={selected.asset.height} overlays={selected.overlays} /></div></div>
    </> : null}
  </Space>;
}
