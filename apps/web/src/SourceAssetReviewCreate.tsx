import { Alert, App, Button, Checkbox, Input, Space, Spin, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { SourceAssetReviewPayloadSchema } from "@topomare/rockingest-core";
import { evidenceApi, EVIDENCE_API } from "./evidenceApi.js";

export function SourceAssetReviewCreate({ assetId, onCreated }: { assetId: string; onCreated: (subjectId: string) => Promise<void> }) {
  const { message } = App.useApp();
  const [attestation, setAttestation] = useState<Record<string, unknown>>();
  const [error, setError] = useState<string>();
  const [usage, setUsage] = useState("");
  const [allowed, setAllowed] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    setBusy(true); setAttestation(undefined); setError(undefined);
    void evidenceApi.attestAsset(assetId).then((value) => { if (active) setAttestation(value); }).catch((cause) => { if (active) setError(cause instanceof Error ? cause.message : "Could not verify source pixels."); }).finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [assetId]);
  const save = async () => {
    if (!attestation) return;
    setBusy(true);
    try {
      const payload = SourceAssetReviewPayloadSchema.parse({ schemaVersion: "rockingest-source-asset.v1",
        ...Object.fromEntries(["assetId", "evidenceId", "sha256", "canonicalPixelSha256", "pixelDecoderSha256", "mimeType", "byteSize", "width", "height", "orientationDegrees", "sourceToCrop", "sourceLocator"].map((key) => [key, attestation[key]])),
        usageDeclaration: { visibility: "MEMBERS", allowed: true, description: usage } });
      const sourceDocumentId = String(attestation.sourceDocumentId);
      const citation = await evidenceApi.citation(sourceDocumentId, { requestId: crypto.randomUUID(), citation: { sourceLocator: { ...payload.sourceLocator, assetId: payload.assetId, assetSha256: payload.sha256, sourceToCrop: payload.sourceToCrop } } });
      const result = await evidenceApi.create({ requestId: crypto.randomUUID(), subjectKind: "topo_asset", payload, dependencies: [], sourceDocumentIds: [sourceDocumentId], citationIds: [citation.citationId], reason });
      await onCreated(result.subjectId);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not prepare the source asset review."); }
    finally { setBusy(false); }
  };
  return <Spin spinning={busy}><Space direction="vertical" className="full-width" size="middle">
    {error ? <Alert type="error" showIcon message={error} /> : null}
    <img className="evidence-preview" src={`${EVIDENCE_API}/evidence/assets/${assetId}/image`} alt="Immutable source raster for review" />
    {attestation ? <><Space wrap><Tag>{String(attestation.mimeType)}</Tag><Typography.Text>{String(attestation.width)} × {String(attestation.height)} pixels · {String(attestation.orientationDegrees)}°</Typography.Text></Space><Typography.Text copyable>{String(attestation.sha256)}</Typography.Text>
      <Input.TextArea aria-label="Permitted use of source raster" rows={3} value={usage} onChange={(event) => setUsage(event.target.value)} placeholder="Describe why this exact source image may be used in the members Catalog" maxLength={4000} />
      <Checkbox checked={allowed} onChange={(event) => setAllowed(event.target.checked)}>This source raster may be shared with members under the stated permission.</Checkbox>
      <Input.TextArea aria-label="Asset preparation reason" rows={2} value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Identify the source crop and any orientation corrections" maxLength={4000} />
      <Button type="primary" disabled={!allowed || !usage.trim() || !reason.trim()} loading={busy} onClick={() => void save()}>Prepare Asset Stamp review</Button>
      <Typography.Text type="secondary">This prepares an evidence revision. Its human Asset Stamp is recorded separately.</Typography.Text>
    </> : null}
  </Space></Spin>;
}
