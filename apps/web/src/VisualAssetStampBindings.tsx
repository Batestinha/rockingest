import { Alert, App, Button, Select, Space, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { evidenceApi, evidenceLabel, EVIDENCE_API, type ReviewSubjectDto, type SubjectSummary } from "./evidenceApi.js";
import { currentAssetApproval, matchesVisualAsset, typedEvidenceDependencyIds, visualAssetRequirements, type VisualAssetRequirement } from "./visualAssetBindings.js";

export function VisualAssetStampBindings({ subject, value, dependencies, onChange, onOpenSubject }: {
  subject: ReviewSubjectDto; value: Record<string, unknown>; dependencies: ReviewSubjectDto["dependencies"];
  onChange: (dependencies: ReviewSubjectDto["dependencies"]) => void; onOpenSubject: (id: string) => Promise<void>;
}) {
  const { message } = App.useApp();
  const requirements = visualAssetRequirements(value);
  const typed = new Set([...typedEvidenceDependencyIds(value), ...typedEvidenceDependencyIds(subject.payload)]);
  const assetDependencyIds = dependencies.filter((dependency) => !typed.has(dependency.subjectId)).map((dependency) => dependency.subjectId);
  const [bound, setBound] = useState<ReviewSubjectDto[]>([]);
  const [choices, setChoices] = useState<Record<string, { subjects: SubjectSummary[]; offset: number; more: boolean }>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const idsKey = JSON.stringify(assetDependencyIds);
  useEffect(() => {
    let active = true; setBound([]); setError(undefined);
    void (async () => {
      const loaded: ReviewSubjectDto[] = [];
      // Dependency reads are bounded, with at most eight concurrent requests.
      for (let at = 0; at < assetDependencyIds.length && active; at += 8) loaded.push(...await Promise.all(assetDependencyIds.slice(at, at + 8).map((id) => evidenceApi.subject(id))));
      if (active) setBound(loaded.filter((item) => item.subjectKind === "topo_asset"));
    })().catch((cause) => { if (active) setError(cause instanceof Error ? cause.message : "Could not check source Asset Stamps."); });
    return () => { active = false; };
  }, [idsKey, subject.revision, subject.stale, JSON.stringify(subject.staleReasons), subject.stamp?.id]);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (cause) { void message.error(cause instanceof Error ? cause.message : "Could not bind source approval."); } finally { setBusy(false); } };
  const loadChoices = async (requirement: VisualAssetRequirement, offset = 0) => {
    const result = await evidenceApi.subjects({ kind: "topo_asset", sourceDocumentId: requirement.sourceDocumentId, limit: 50, offset });
    setChoices((current) => ({ ...current, [requirement.key]: { subjects: offset ? [...(current[requirement.key]?.subjects ?? []), ...result.subjects] : result.subjects,
      offset, more: result.subjects.length === 50 } }));
  };
  const choose = async (requirement: VisualAssetRequirement, id: string) => {
    const asset = await evidenceApi.subject(id);
    if (!matchesVisualAsset(requirement, asset)) throw new Error("Choose an Asset Stamp for this exact source crop and page.");
    if (!currentAssetApproval(asset)) throw new Error("This source crop needs a current human Asset Stamp first.");
    const replaced = new Set(bound.filter((item) => matchesVisualAsset(requirement, item)).map((item) => item.subjectId));
    replaced.add(asset.subjectId);
    setBound((current) => [...current.filter((item) => !replaced.has(item.subjectId)), asset]);
    onChange([...dependencies.filter((dependency) => !replaced.has(dependency.subjectId)), { subjectId: asset.subjectId, revision: asset.revision, stampId: asset.stamp!.id }]);
  };
  if (!requirements.length) return null;
  return <Space direction="vertical" className="full-width" size="middle">
    <Alert type="info" showIcon message="Visual interpretation requires source image approval" description="Bind the exact Asset Stamp for each crop, then save this interpretation before applying its Final Stamp. Returning or changing the image approval requires a fresh interpretation review." />
    {error ? <Alert type="warning" message={error} /> : null}
    {requirements.map((requirement, index) => {
      const assets = bound.filter((asset) => matchesVisualAsset(requirement, asset));
      const selected = assets.find((asset) => dependencies.some((dependency) => dependency.subjectId === asset.subjectId && dependency.revision === asset.revision && dependency.stampId === asset.stamp?.id) && currentAssetApproval(asset));
      const choice = choices[requirement.key];
      return <Space key={requirement.key} direction="vertical" className="full-width">
        <Space wrap><Typography.Text strong>Source image {index + 1}</Typography.Text><Tag color={selected ? "green" : "orange"}>{selected ? `Asset Stamp · revision ${selected.revision}` : "Current Asset Stamp required"}</Tag></Space>
        {requirement.cropSha256 ? <Typography.Text copyable>{requirement.cropSha256}</Typography.Text> : null}
        {requirement.assetId ? <a href={`${EVIDENCE_API}/evidence/assets/${requirement.assetId}/image`} target="_blank" rel="noreferrer">View exact source crop</a> : null}
        {selected ? <Button size="small" onClick={() => void run(() => onOpenSubject(selected.subjectId))}>Review bound source image</Button> : null}
        <Button size="small" loading={busy} onClick={() => void run(() => loadChoices(requirement))}>Choose Asset Stamp for image {index + 1}</Button>
        {choice ? <Select className="full-width" aria-label={`Asset Stamp for visual image ${index + 1}`} value={selected?.subjectId} loading={busy}
          options={choice.subjects.filter((item) => !requirement.assetId || item.summary.assetId === requirement.assetId).map((item) => ({ value: item.subjectId, label: `${evidenceLabel(item)} · revision ${item.revision} · ${item.subjectId.slice(0, 8)}` }))}
          placeholder="Choose the current approval for the exact crop" onChange={(id) => { if (id) void run(() => choose(requirement, id)); }} /> : null}
        {choice?.more ? <Button size="small" loading={busy} onClick={() => void run(() => loadChoices(requirement, choice.offset + 50))}>Load more source image approvals</Button> : null}
        {!selected ? <Typography.Text type="secondary">Use Source images and extraction to prepare and approve this crop if its Asset Stamp is still missing.</Typography.Text> : null}
      </Space>;
    })}
  </Space>;
}
