import { Alert, App, Button, Card, Collapse, Drawer, Empty, Input, List, Modal, Select, Space, Table, Tabs, Tag, Typography } from "antd";
import { FileImage, Plus, RefreshCw, Scissors } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { evidenceApi, EVIDENCE_API, evidenceLabel, type ReviewSubjectDto, type SourceAsset, type SubjectSummary } from "./evidenceApi.js";
import { EvidenceReviewPanel } from "./EvidenceReviewPanel.js";
import { SourceCropEditor } from "./SourceCropEditor.js";
import { SourceAssetReviewCreate } from "./SourceAssetReviewCreate.js";
import { ManualInterpretationCreate } from "./ManualInterpretationCreate.js";
import { RawEvidenceReview } from "./RawEvidenceReview.js";

const kinds = [{ value: "topo_asset", label: "Source images" }, { value: "topo_mapping", label: "Extracted photo evidence" }, { value: "access_map", label: "Access maps" }, { value: "geographic_feature", label: "Geographic features" }, { value: "legend", label: "Source legends" }, { value: "place_observation", label: "Place observations" }];
export function EvidenceWorkspace({ canOperate, canSubmit, sourceDocumentId: fixedSourceDocumentId, initialSubjectId }: { canOperate: boolean; canSubmit: boolean; sourceDocumentId?: string; initialSubjectId?: string }) {
  const { message, modal } = App.useApp();
  const [documents, setDocuments] = useState<Awaited<ReturnType<typeof evidenceApi.documents>>["documents"]>([]);
  const [documentOffset, setDocumentOffset] = useState(0);
  const [moreDocuments, setMoreDocuments] = useState(false);
  const [unsaved, setUnsaved] = useState(false);
  const [sourceDocumentId, setSourceDocumentId] = useState<string | undefined>(fixedSourceDocumentId);
  const [kind, setKind] = useState("topo_asset");
  const [subjects, setSubjects] = useState<SubjectSummary[]>([]);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Awaited<ReturnType<typeof evidenceApi.subject>>>();
  const [assets, setAssets] = useState<SourceAsset[]>([]);
  const [assetsOffset, setAssetsOffset] = useState(0);
  const [moreAssets, setMoreAssets] = useState(false);
  const [artifacts, setArtifacts] = useState<Awaited<ReturnType<typeof evidenceApi.artifacts>>["artifacts"]>([]);
  const [artifactsOffset, setArtifactsOffset] = useState(0);
  const [moreArtifacts, setMoreArtifacts] = useState(false);
  const [artifactDetail, setArtifactDetail] = useState<Record<string, unknown>>();
  const [items, setItems] = useState<Awaited<ReturnType<typeof evidenceApi.items>>>();
  const [cropOpen, setCropOpen] = useState(false);
  const [assetId, setAssetId] = useState<string>();
  const [manualOpen, setManualOpen] = useState(false);
  const [importId, setImportId] = useState<string>();
  const [imageSubjects, setImageSubjects] = useState<SubjectSummary[]>([]);
  const [imageOffset, setImageOffset] = useState(0);
  const [moreImages, setMoreImages] = useState(false);
  const [chosenAsset, setChosenAsset] = useState<ReviewSubjectDto>();
  const [mappingOpen, setMappingOpen] = useState(false);
  const [mappingReason, setMappingReason] = useState("");
  const [busy, setBusy] = useState(false);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not load source evidence."); } finally { setBusy(false); } };
  const load = useCallback(async () => { setSubjects((await evidenceApi.subjects({ kind, offset, ...(sourceDocumentId ? { sourceDocumentId } : {}) })).subjects); }, [kind, offset, sourceDocumentId]);
  useEffect(() => { void run(load); }, [load]);
  const loadDocuments = async (at = 0) => { const result = await evidenceApi.documents(at); setDocuments((current) => at ? [...current, ...result.documents] : result.documents); setDocumentOffset(at); setMoreDocuments(result.documents.length === 100); };
  useEffect(() => { void run(loadDocuments); }, []);
  const loadAssets = async (nextOffset = 0) => { if (sourceDocumentId) { const result = await evidenceApi.assets(sourceDocumentId, nextOffset); setAssets((current) => nextOffset ? [...current, ...result.assets] : result.assets); setAssetsOffset(nextOffset); setMoreAssets(result.assets.length === 50); } };
  const loadArtifacts = async (nextOffset = 0) => { if (sourceDocumentId) { const result = await evidenceApi.artifacts(sourceDocumentId, nextOffset); setArtifacts((current) => nextOffset ? [...current, ...result.artifacts] : result.artifacts); setArtifactsOffset(nextOffset); setMoreArtifacts(result.artifacts.length === 50); } };
  useEffect(() => { setAssets([]); setArtifacts([]); setItems(undefined); setChosenAsset(undefined); if (sourceDocumentId) void run(async () => { await Promise.all([loadAssets(), loadArtifacts()]); setItems(await evidenceApi.items(sourceDocumentId)); }); }, [sourceDocumentId]);
  const loadSubject = async (id: string) => { setSelected(await evidenceApi.subject(id)); setUnsaved(false); };
  useEffect(() => {
    if (!initialSubjectId) return;
    let stopped = false;
    void run(async () => {
      const subject = await evidenceApi.subject(initialSubjectId);
      if (fixedSourceDocumentId && !subject.sourceDocumentIds.includes(fixedSourceDocumentId)) throw new Error("This evidence does not belong to the selected source snapshot.");
      if (!stopped) { setKind(subject.subjectKind); setSelected(subject); }
    });
    return () => { stopped = true; };
  }, [initialSubjectId, fixedSourceDocumentId]);
  const leaveDraft = async () => !unsaved || await new Promise<boolean>((resolve) => modal.confirm({ title: "Discard unsaved evidence edits?", content: "Save the current revision to retain these edits, or discard them to leave this draft.", okText: "Discard edits", cancelText: "Keep editing", onOk: () => resolve(true), onCancel: () => resolve(false) }));
  const inspect = async (id: string) => { if (await leaveDraft()) await loadSubject(id); };
  const changed = async () => { if (selected) await loadSubject(selected.subjectId); await load(); };
  const created = async (id: string) => { setAssetId(undefined); setManualOpen(false); setMappingOpen(false); setImportId(undefined); await load(); await inspect(id); };
  const chooseAsset = async (id: string) => {
    const asset = await evidenceApi.subject(id);
    if (asset.subjectKind !== "topo_asset" || asset.stale || !asset.stamp || asset.stamp.decision !== "approve" || asset.stamp.revision !== asset.revision) throw new Error("This source image needs a current human Asset Stamp.");
    setChosenAsset(asset);
  };
  const loadImages = async (at = 0) => { const result = await evidenceApi.subjects({ kind: "topo_asset", limit: 50, offset: at, ...(sourceDocumentId ? { sourceDocumentId } : {}) }); setImageSubjects((current) => at ? [...current, ...result.subjects] : result.subjects); setImageOffset(at); setMoreImages(result.subjects.length === 50); };
  const imagePicker = <Space direction="vertical" className="full-width"><Select className="full-width" aria-label="Stamped source image" value={chosenAsset?.subjectId} options={imageSubjects.map((item) => ({ value: item.subjectId, label: `${evidenceLabel(item)} · revision ${item.revision} · ${item.subjectId.slice(0, 8)}` }))} onChange={(id) => { if (id) void run(() => chooseAsset(id)); }} placeholder="Select the exact source image with an Asset Stamp" />{moreImages ? <Button loading={busy} onClick={() => void run(() => loadImages(imageOffset + 50))}>Load more stamped source images</Button> : null}</Space>;
  const openMapping = () => run(async () => { await loadImages(); setChosenAsset(undefined); setMappingOpen(true); });
  const openImport = (id: string, needsAsset: boolean) => run(async () => {
    setChosenAsset(undefined); setImportId(id);
    if (needsAsset || ["guidebook_observations_v1", "legend_hypotheses_v1"].includes(artifacts.find((artifact) => artifact.id === id)?.artifactType ?? "")) await loadImages(); else { setImageSubjects([]); setMoreImages(false); }
  });
  const importArtifact = () => run(async () => {
    if (!importId) return;
    const result = await evidenceApi.importArtifact(importId, { requestId: crypto.randomUUID(), ...(chosenAsset ? { assetSubjectId: chosenAsset.subjectId, assetStampId: chosenAsset.stamp!.id } : {}) });
    setImportId(undefined); await load(); if (sourceDocumentId) setItems(await evidenceApi.items(sourceDocumentId));
    if (result.subject) await inspect(result.subject.subjectId); else if (result.subjects[0]) await inspect(result.subjects[0].subjectId);
    if (result.issues.length) void message.warning(result.issues.join(" · ")); else void message.success("Source evidence prepared for human interpretation.");
  });
  const selectedArtifact = artifacts.find((artifact) => artifact.id === importId);
  const importNeedsAsset = selectedArtifact && ["topo_hypothesis_v1", "topo_match_hypothesis_v1", "access_map_hypothesis_v1"].includes(selectedArtifact.artifactType);
  const importUsesVisualAssets = selectedArtifact && ["guidebook_observations_v1", "legend_hypotheses_v1"].includes(selectedArtifact.artifactType);
  return <Space direction="vertical" className="full-width" size="large">
    <div><Typography.Title level={2}>Source evidence</Typography.Title><Typography.Paragraph>Check extracted facts against the original pages and photos. Review access, legend, and geographic evidence when the source contains it.</Typography.Paragraph></div>
    {!fixedSourceDocumentId ? <Select allowClear showSearch optionFilterProp="label" className="full-width" aria-label="Filter evidence by source document" value={sourceDocumentId} onChange={(id) => { setSourceDocumentId(id); setOffset(0); }} options={documents.map((document) => ({ value: document.id, label: document.originalFilename }))} placeholder="All source documents" /> : null}
    {!fixedSourceDocumentId && moreDocuments ? <Button loading={busy} onClick={() => void run(() => loadDocuments(documentOffset + 100))}>Load more source documents</Button> : null}
    <Tabs items={[
      { key: "review", label: "Evidence review", children: <Card extra={<Space wrap>{kind === "access_map" ? <Button disabled={!sourceDocumentId} icon={<Plus size={16} />} onClick={() => void openMapping()}>Interpret source access map</Button> : null}<Button disabled={!sourceDocumentId} icon={<Plus size={16} />} onClick={() => setManualOpen(true)}>Record source interpretation</Button><Button icon={<RefreshCw size={16} />} onClick={() => void run(load)}>Refresh</Button></Space>}>
        <Select aria-label="Evidence review kind" value={kind} onChange={(value) => { setKind(value); setOffset(0); }} options={kinds} />
        <Table<SubjectSummary> rowKey="subjectId" loading={busy} dataSource={subjects} pagination={false} columns={[
          { title: "Evidence", render: (_, subject) => <Button type="link" onClick={() => void run(() => inspect(subject.subjectId))}>{evidenceLabel(subject)}</Button> },
          { title: "Revision", dataIndex: "revision" }, { title: "Sources", render: (_, subject) => subject.sourceDocumentIds.length }, { title: "Created", dataIndex: "createdAt" }
        ]} />
        <Space className="evidence-pagination"><Button disabled={!offset} onClick={() => setOffset((current) => Math.max(0, current - 50))}>Previous</Button><Typography.Text>Page {offset / 50 + 1}</Typography.Text><Button disabled={subjects.length < 50} onClick={() => setOffset((current) => current + 50)}>Next</Button></Space>
      </Card> },
      { key: "sources", label: "Source images and extraction", children: sourceDocumentId ? <Space direction="vertical" className="full-width" size="large">
        <Card title="Immutable source rasters" extra={<Space><Button icon={<Scissors size={16} />} onClick={() => setCropOpen(true)}>Crop source page</Button><Button icon={<RefreshCw size={16} />} onClick={() => void run(() => loadAssets())}>Refresh</Button></Space>}>
          <List dataSource={assets} renderItem={(asset) => <List.Item extra={<Button icon={<FileImage size={16} />} onClick={() => setAssetId(asset.id)}>Review source image</Button>}><List.Item.Meta title={`${asset.assetType.replaceAll("_", " ")} · ${asset.width} × ${asset.height}`} description={<Typography.Text copyable>{asset.sha256}</Typography.Text>} /></List.Item>} />
          {moreAssets ? <Button onClick={() => void run(() => loadAssets(assetsOffset + 50))}>Load more images</Button> : null}
        </Card>
        <Card title="Proposed extraction evidence"><List dataSource={artifacts} renderItem={(artifact) => <List.Item actions={[<Button key="inspect" onClick={() => void run(async () => setArtifactDetail(await evidenceApi.artifact(artifact.id)))}>Inspect source evidence</Button>, <Button key="import" disabled={!canOperate || artifact.artifactType === "affine_georeference_v1"} onClick={() => void openImport(artifact.id, ["topo_hypothesis_v1", "topo_match_hypothesis_v1", "access_map_hypothesis_v1"].includes(artifact.artifactType))}>Prepare review</Button>]}>
          <List.Item.Meta title={artifact.artifactType.replaceAll("_", " ")} description={<Space><Typography.Text>{artifact.extractorName} · {artifact.extractorVersion}</Typography.Text>{artifact.sourcePageId ? <a href={`${EVIDENCE_API}/source-pages/${artifact.sourcePageId}/image`} target="_blank" rel="noreferrer">View source page</a> : null}</Space>} />
        </List.Item>} />{moreArtifacts ? <Button onClick={() => void run(() => loadArtifacts(artifactsOffset + 50))}>Load more extraction evidence</Button> : null}</Card>
        <RawEvidenceReview key={`${sourceDocumentId}:${items?.items.length ?? 0}`} sourceDocumentId={sourceDocumentId} onCreated={created} />
      </Space> : <Empty description="Select a source document to review its images and extraction evidence" /> }
    ]} />
    <Drawer open={Boolean(selected)} width={1400} onClose={() => void leaveDraft().then((leave) => { if (leave) { setSelected(undefined); setUnsaved(false); } })} title={selected ? evidenceLabel(selected) : "Evidence review"}>
      {selected ? <EvidenceReviewPanel key={`${selected.subjectId}:${selected.revision}:${selected.stamp?.id ?? "none"}`} subject={selected} onReload={changed} onOpenSubject={inspect} onDirtyChange={setUnsaved} canSubmit={canSubmit} /> : null}
    </Drawer>
    <Modal open={cropOpen} width={1100} footer={null} onCancel={() => setCropOpen(false)} title="Crop source evidence">{sourceDocumentId ? <SourceCropEditor sourceDocumentId={sourceDocumentId} onCreated={async (id) => { await loadAssets(); setCropOpen(false); setAssetId(id); }} /> : null}</Modal>
    <Modal open={Boolean(assetId)} width={1000} footer={null} onCancel={() => setAssetId(undefined)} title="Prepare source Asset Stamp">{assetId ? <SourceAssetReviewCreate key={assetId} assetId={assetId} onCreated={created} /> : null}</Modal>
    <Modal open={manualOpen} width={1000} footer={null} onCancel={() => setManualOpen(false)} title="Record a source interpretation">{sourceDocumentId ? <ManualInterpretationCreate sourceDocumentId={sourceDocumentId} onCreated={created} /> : null}</Modal>
    <Modal open={Boolean(artifactDetail)} width={1000} footer={null} title="Immutable extraction evidence" onCancel={() => setArtifactDetail(undefined)}><pre className="json-evidence">{JSON.stringify(artifactDetail, null, 2)}</pre></Modal>
    <Modal open={Boolean(importId)} title="Prepare extracted source evidence for review" confirmLoading={busy} onCancel={() => setImportId(undefined)} okText="Prepare review" okButtonProps={{ disabled: Boolean(importNeedsAsset && !chosenAsset) }} onOk={() => void importArtifact()}>
      <Space direction="vertical" className="full-width"><Alert type="info" message="Extraction remains candidate evidence" description="Review every item and its source before applying a human stamp." />{importNeedsAsset || importUsesVisualAssets ? imagePicker : null}{importUsesVisualAssets ? <Typography.Text type="secondary">An optional Asset Stamp is retained only for items from that exact crop. Other visual items stay unresolved until their own source image is approved and bound in review.</Typography.Text> : null}</Space>
    </Modal>
    <Modal open={mappingOpen} title="Interpret an access map from the source" confirmLoading={busy} onCancel={() => setMappingOpen(false)} okText="Create access map draft" okButtonProps={{ disabled: !chosenAsset || !mappingReason.trim() }} onOk={() => void run(async () => {
      if (!chosenAsset) return;
      const result = await evidenceApi.create({ requestId: crypto.randomUUID(), subjectKind: "access_map",
        payload: { schemaVersion: "rockingest-access-map.v1", assetSubjectId: chosenAsset.subjectId, assetStampId: chosenAsset.stamp!.id, features: [], state: "image_only" },
        dependencies: [{ subjectId: chosenAsset.subjectId, revision: chosenAsset.revision, stampId: chosenAsset.stamp!.id }], sourceDocumentIds: chosenAsset.sourceDocumentIds, citationIds: chosenAsset.citationIds, reason: mappingReason }); await created(result.subjectId);
    })}><Space direction="vertical" className="full-width">{imagePicker}<Input.TextArea aria-label="Mapping creation reason" value={mappingReason} onChange={(event) => setMappingReason(event.target.value)} placeholder="Identify the access map in the source and what it depicts" maxLength={4000} /></Space></Modal>
  </Space>;
}
