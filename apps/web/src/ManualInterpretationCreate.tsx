import { Alert, Button, Form, Input, List, Select, Space, Spin, Typography } from "antd";
import { useEffect, useState } from "react";
import { evidenceApi, type ReviewSubjectDto } from "./evidenceApi.js";
import { GuidebookEvidenceEditor } from "./GuidebookEvidenceEditor.js";
import { evidenceDraftDependencies, validateEvidenceDraft } from "./evidenceDraft.js";

const pendingCitation = "unsaved-source-citation";
export function ManualInterpretationCreate({ sourceDocumentId, onCreated }: { sourceDocumentId: string; onCreated: (id: string) => Promise<void> }) {
  const [source, setSource] = useState<Awaited<ReturnType<typeof evidenceApi.editions>>>();
  const [kind, setKind] = useState("attribute");
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [sourceLocator, setSourceLocator] = useState("");
  const [sourceText, setSourceText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  useEffect(() => { let active = true; setBusy(true); void evidenceApi.editions(sourceDocumentId).then((result) => { if (active) setSource(result); }).catch((cause) => { if (active) setError(cause instanceof Error ? cause.message : "Source edition could not be loaded."); }).finally(() => { if (active) setBusy(false); }); return () => { active = false; }; }, [sourceDocumentId]);
  const edition = source?.assertions[0];
  const subjectKind = kind === "legend" ? "legend" : "place_observation";
  useEffect(() => {
    if (!edition) return;
    const provenance = { sourceDocumentId, sourceWorkId: edition.source_work_id, editionAssertionId: edition.id, extractionVersion: "human-interpretation.v1", origin: "human_corrected", citationIds: [pendingCitation] };
    const base = { id: crypto.randomUUID(), subjectName: "", sourceWording: "", disposition: "unresolved", provenance, alternatives: [], uncertainty: "" };
    const observation = kind === "rating" ? { ...base, kind, criterion: "", numerator: null, denominator: null, direction: "nominal", declaredScale: "", subjective: true }
      : kind === "pictogram" ? { ...base, kind, criterion: "", value: "unknown" }
      : kind === "chart" ? { ...base, kind, title: "", scope: "", horizontalAxis: "", verticalAxis: "", unit: "", values: [{ category: "", value: null, basis: "explicit", uncertainty: null }] }
      : { ...base, kind, attribute: "other", value: null };
    setDraft(kind === "legend" ? { schemaVersion: "rockingest-legend.v1", sourceWorkId: edition.source_work_id, editionAssertionId: edition.id,
      symbols: [{ id: crypto.randomUUID(), shape: "", colours: [], label: "", meaning: "", category: "", state: "unknown", disposition: "unresolved", citationIds: [pendingCitation] }], provenance }
      : { schemaVersion: "rockingest-place-observations.v1", observations: [observation] });
  }, [kind, edition?.id]);
  const errors = validateEvidenceDraft(subjectKind, draft);
  const placeholder: ReviewSubjectDto = { subjectId: "00000000-0000-4000-8000-000000000000", subjectKind, revision: 1, payload: draft, dependencies: [], sourceDocumentIds: [sourceDocumentId], citationIds: [pendingCitation], dependencySha256: "0".repeat(64), stale: false, staleReasons: [], publicationIssues: [], createdAt: new Date(0).toISOString(), stamp: null };
  const save = async () => {
    setBusy(true); setError(undefined);
    try {
      const citation = await evidenceApi.citation(sourceDocumentId, { requestId: crypto.randomUUID(), citation: { sourceText, sourceLocator: { pageOrSection: sourceLocator } } });
      const replaceCitation = (value: unknown): unknown => value === pendingCitation ? citation.citationId : Array.isArray(value) ? value.map(replaceCitation) : value && typeof value === "object" ? Object.fromEntries(Object.entries(value).map(([key, item]) => [key, replaceCitation(item)])) : value;
      const payload = replaceCitation(draft) as Record<string, unknown>;
      const result = await evidenceApi.create({ requestId: crypto.randomUUID(), subjectKind, payload, dependencies: evidenceDraftDependencies(payload, []), sourceDocumentIds: [sourceDocumentId], citationIds: [citation.citationId], reason });
      await onCreated(result.subjectId);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not record source interpretation."); }
    finally { setBusy(false); }
  };
  return <Spin spinning={busy}><Space direction="vertical" className="full-width" size="large">
    {error ? <Alert type="error" message={error} /> : null}
    {!edition ? <Alert type="warning" showIcon message="Confirm this source's work and edition first" description="Source dates may stay unknown. The work and edition binding is required to keep legends and opinions correctly attributed." /> : <>
      <Typography.Text>Source edition: {String(edition.edition_label)} · {String(edition.date_value ?? "date unknown")}</Typography.Text>
      <Select aria-label="Manual interpretation type" value={kind} onChange={setKind} options={[{ value: "legend", label: "Source legend" }, { value: "attribute", label: "Place attribute" }, { value: "rating", label: "Publisher rating" }, { value: "pictogram", label: "Pictogram observation" }, { value: "chart", label: "Chart observation" }]} />
      <GuidebookEvidenceEditor subject={placeholder} value={draft} onChange={setDraft} />
      <Form layout="vertical"><Form.Item label="Source page or section" required><Input aria-label="Interpretation source locator" value={sourceLocator} onChange={(event) => setSourceLocator(event.target.value)} maxLength={4000} /></Form.Item><Form.Item label="Supporting source excerpt" required><Input.TextArea aria-label="Interpretation source excerpt" value={sourceText} onChange={(event) => setSourceText(event.target.value)} rows={3} maxLength={16000} /></Form.Item><Form.Item label="Reason for this interpretation" required><Input.TextArea aria-label="Manual interpretation reason" value={reason} onChange={(event) => setReason(event.target.value)} maxLength={4000} /></Form.Item></Form>
      {errors.length ? <Alert type="warning" message="Complete the source interpretation" description={<List size="small" dataSource={errors} renderItem={(item) => <List.Item>{item}</List.Item>} />} /> : null}
      <Button type="primary" loading={busy} disabled={errors.length > 0 || !sourceLocator.trim() || !sourceText.trim() || !reason.trim()} onClick={() => void save()}>Record interpretation for review</Button>
    </>}
  </Space></Spin>;
}
