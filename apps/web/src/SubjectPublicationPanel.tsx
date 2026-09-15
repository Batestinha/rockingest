import { Alert, App, Button, Checkbox, Collapse, Input, List, Radio, Select, Space, Tag, Typography } from "antd";
import { Eye, RefreshCw, Send } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { z } from "zod";
import { mutationJson, requestJson } from "./api.js";
import { evidenceApi, EVIDENCE_API, evidenceLabel, type ReviewSubjectDto } from "./evidenceApi.js";
import { SubjectCatalogSelect, type AcceptedCatalogReference } from "./SubjectCatalogSelect.js";
import type { CatalogMatchContext } from "./catalogMatchRanking.js";

const RecordValue = z.record(z.unknown());
const PreviewSchema = z.object({ envelope: RecordValue, envelopeSha256: z.string(), evidenceSha256: z.string(), subjectId: z.string().uuid(), subjectRevision: z.number().int(), finalStampId: z.string().uuid() }).strict();
const ReceiptSchema = z.object({ snapshotId: z.string().uuid(), centralProposalId: z.string().uuid(), centralState: z.string(), envelopeSha256: z.string(), evidenceSha256: z.string(), replayed: z.boolean() }).strict();
type Selection = { visibility: "PRIVATE" | "MEMBERS" | "PUBLIC"; name?: string; target?: AcceptedCatalogReference; parent?: AcceptedCatalogReference; boulder?: AcceptedCatalogReference; place?: AcceptedCatalogReference; route?: AcceptedCatalogReference; startingPoint?: AcceptedCatalogReference; approach?: AcceptedCatalogReference;
  references: Array<{ subjectId: string; subjectRevision: number; stampId: string; catalog: AcceptedCatalogReference }> };
type Request = { requestId: string; expectedRevision: number; finalStampId: string; schemaVersion: 1 | 2; selection: Selection };
const familyFor = (subject: ReviewSubjectDto): string => {
  const kind = String(subject.payload.entityType);
  if (subject.subjectKind === "reconciliation") return ["area", "crag", "sector", "wall", "boulder"].includes(kind) ? "PLACE" : kind === "boulder_problem" ? "PROBLEM" : kind === "pitch" ? "PITCH" : "ROUTE";
  const families: Partial<Record<ReviewSubjectDto["subjectKind"], string>> = { topo_mapping: "ROCKINGEST_TOPO", access_map: "ACCESS_MAP", geographic_feature: "ACCESS_FEATURE", place_observation: "PLACE_CONTEXT" };
  return families[subject.subjectKind] ?? "EVIDENCE";
};
const matchingContext = (subject: ReviewSubjectDto): CatalogMatchContext => {
  const values = subject.payload.selectedValues as Record<string, unknown> | undefined;
  return { name: evidenceLabel(subject),
    placeKind: ["area", "crag", "sector", "wall", "boulder"].includes(String(subject.payload.entityType)) ? String(subject.payload.entityType).toUpperCase() : undefined,
    ancestors: Array.isArray(subject.payload.hierarchy) ? subject.payload.hierarchy.map(item => String((item as { name: string }).name)) : [],
    gradeSystem: typeof values?.gradeSystem === "string" ? values.gradeSystem : undefined,
    gradeValue: typeof values?.grade === "string" ? values.grade : undefined };
};
export function SubjectPublicationPanel({ subject }: { subject: ReviewSubjectDto }) {
  const { message, modal } = App.useApp();
  const v1Eligible = subject.subjectKind === "reconciliation" && ["area", "crag", "sector", "boulder", "boulder_problem"].includes(String(subject.payload.entityType));
  const [schemaVersion, setSchemaVersion] = useState<1 | 2>(v1Eligible ? 1 : 2);
  const [selection, setSelection] = useState<Selection>({ visibility: "MEMBERS", references: [] });
  const [families, setFamilies] = useState<string[]>([]);
  const [capabilityError, setCapabilityError] = useState<string>();
  const [dependencies, setDependencies] = useState<ReviewSubjectDto[]>([]);
  const [preview, setPreview] = useState<{ request: Request; result: z.infer<typeof PreviewSchema> }>();
  const [publications, setPublications] = useState<Array<Record<string, unknown>>>([]);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [moreHistory, setMoreHistory] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const generation = useRef(0);
  const family = familyFor(subject);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Catalog action failed."); } finally { setBusy(false); } };
  const loadHistory = async (at = 0) => { const result = await requestJson(`${EVIDENCE_API}/evidence/subjects/${subject.subjectId}/publications?limit=25&offset=${at}`, z.object({ publications: z.array(RecordValue), limit: z.number(), offset: z.number() }).strict()); setPublications((current) => at ? [...current, ...result.publications] : result.publications); setHistoryOffset(at); setMoreHistory(result.publications.length === 25); };
  const loadCapabilities = async () => {
    try { const result = await requestJson(`${EVIDENCE_API}/evidence/catalog-capabilities`, z.object({ schemaVersion: z.literal(2), contract: z.literal("topomare.rockdb.catalog-capabilities.v2"), proposalContract: z.string(), families: z.array(z.object({ family: z.string(), contract: z.string() }).strict()) }).strict()); setFamilies(result.families.map((item) => item.family)); setCapabilityError(undefined); }
    catch (error) { setCapabilityError(error instanceof Error ? error.message : "Catalog capabilities are unavailable."); }
  };
  useEffect(() => {
    void loadCapabilities(); void run(loadHistory);
    let active = true;
    void (async () => {
      const result: ReviewSubjectDto[] = [];
      // Bound requests and retain every dependency; no dropped target mappings.
      for (let offset = 0; offset < subject.dependencies.length; offset += 4) {
        const page = await Promise.all(subject.dependencies.slice(offset, offset + 4).map((dependency) => evidenceApi.subject(dependency.subjectId)));
        result.push(...page.filter((item) => item.subjectKind === "reconciliation"));
        if (!active) return;
      }
      if (active) setDependencies(result);
    })().catch((error) => { if (active) void message.error(error instanceof Error ? error.message : "Could not load target bindings."); });
    return () => { active = false; };
  }, [subject.subjectId, subject.revision]);
  const edit = (next: Selection) => { ++generation.current; setSelection(next); setPreview(undefined); setConfirmed(false); };
  const reference = (key: Exclude<keyof Selection, "visibility" | "name" | "references">, value: AcceptedCatalogReference | undefined) => {
    const next = { ...selection }; delete next[key]; edit({ ...next, ...(value ? { [key]: value } : {}) });
  };
  const isCurrent = Boolean(subject.stamp && subject.stamp.decision === "approve" && subject.stamp.revision === subject.revision && !subject.stale && subject.stamp.dependencySha256 === subject.dependencySha256 && !subject.publicationIssues.length);
  const submit = async (request: Request) => {
    const receipt = await mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${subject.subjectId}/publications`, ReceiptSchema, request);
    await loadHistory(); void message.success(`Catalog proposal ${receipt.centralState.toLowerCase().replaceAll("_", " ")}.`);
  };
  if (["topo_asset", "legend", "candidate"].includes(subject.subjectKind)) return <Alert type="info" message="This stamp supports dependent evidence" description="Publish the reviewed topo mapping, access map, or place interpretation that uses this asset or legend." />;
  const type = String(subject.payload.entityType);
  return <Space direction="vertical" className="full-width" size="large">
    {!isCurrent ? <Alert type="warning" showIcon message="A current Final Stamp is required" description={subject.publicationIssues.join(" · ") || "Resolve the evidence, review its current dependencies, and apply your Final Stamp before previewing publication."} /> : null}
    <Radio.Group aria-label="Catalog proposal version" value={schemaVersion} disabled={busy} onChange={(event) => { ++generation.current; setSchemaVersion(event.target.value); setPreview(undefined); setConfirmed(false); }} options={[{ value: 1, label: "Catalog V1", disabled: !v1Eligible }, { value: 2, label: "Catalog V2" }]} />
    {schemaVersion === 2 ? <Alert showIcon type={families.includes(family) ? "success" : "warning"} message={families.includes(family) ? `Catalog supports ${family.replaceAll("_", " ")}` : capabilityError ?? `Catalog has not enabled ${family.replaceAll("_", " ")}`} action={<Button icon={<RefreshCw size={14} />} onClick={() => void loadCapabilities()}>Refresh</Button>} /> : null}
    {subject.subjectKind === "reconciliation" ? <Select aria-label="Catalog visibility" value={selection.visibility} onChange={(visibility) => edit({ ...selection, visibility })} options={["PRIVATE", "MEMBERS", "PUBLIC"].map((value) => ({ value, label: value.toLowerCase() }))} /> : <Tag>Members only</Tag>}
    {["topo_mapping", "access_map", "place_observation"].includes(subject.subjectKind) ? <Input aria-label="Catalog evidence name" value={selection.name ?? ""} onChange={(event) => edit({ ...selection, name: event.target.value })} placeholder="Name for this source topo, map, or place observation" maxLength={240} /> : null}
    <SubjectCatalogSelect sourceSubjectId={subject.subjectKind === "reconciliation" ? subject.subjectId : undefined} matching={matchingContext(subject)} label="Update an existing Catalog entity (optional)" entityKind={family === "ROCKINGEST_TOPO" ? "TOPO" : family as "PLACE" | "PROBLEM" | "ROUTE" | "PITCH" | "ACCESS_MAP" | "ACCESS_FEATURE" | "PLACE_CONTEXT"} value={selection.target} onChange={(value) => reference("target", value)} />
    {subject.subjectKind === "reconciliation" && ["area", "crag", "sector", "wall", "boulder"].includes(type) ? <SubjectCatalogSelect label={type === "area" ? "Parent place (optional)" : "Accepted parent place"} entityKind="PLACE" value={selection.parent} onChange={(value) => reference("parent", value)} /> : null}
    {type === "boulder_problem" ? <SubjectCatalogSelect label="Accepted boulder" entityKind="PLACE" value={selection.boulder} onChange={(value) => reference("boulder", value)} /> : null}
    {type === "pitch" ? <SubjectCatalogSelect label="Accepted multipitch route" entityKind="ROUTE" value={selection.route} onChange={(value) => reference("route", value)} /> : null}
    {subject.subjectKind !== "reconciliation" || ["sport_route", "multipitch_route"].includes(type) ? <SubjectCatalogSelect label="Accepted place for this evidence" entityKind="PLACE" value={selection.place} onChange={(value) => reference("place", value)} /> : null}
    {subject.subjectKind === "place_observation" ? <Collapse items={[{ key: "walking", label: "Walking duration references", children: <Space direction="vertical" className="full-width"><SubjectCatalogSelect label="Accepted starting point" entityKind="ACCESS_FEATURE" value={selection.startingPoint} onChange={(value) => reference("startingPoint", value)} /><SubjectCatalogSelect label="Accepted approach" entityKind="ACCESS_FEATURE" value={selection.approach} onChange={(value) => reference("approach", value)} /></Space> }]} /> : null}
    {dependencies.length ? <Collapse items={[{ key: "mappings", label: `Map ${dependencies.length} reviewed source identities to Catalog entries`, children: <List dataSource={dependencies} renderItem={(dependency) => <List.Item><Space direction="vertical" className="full-width"><Typography.Text strong>{evidenceLabel(dependency)} · reviewed revision {dependency.revision}</Typography.Text><SubjectCatalogSelect sourceSubjectId={dependency.subjectId} matching={matchingContext(dependency)} entityKind={familyFor(dependency) as "PLACE" | "PROBLEM" | "ROUTE" | "PITCH"} label={`Catalog identity for ${evidenceLabel(dependency)}`} value={selection.references.find((item) => item.subjectId === dependency.subjectId)?.catalog} onChange={(catalog) => {
      const bound = subject.dependencies.find((item) => item.subjectId === dependency.subjectId)!;
      edit({ ...selection, references: [...selection.references.filter((item) => item.subjectId !== dependency.subjectId), ...(catalog && bound.stampId ? [{ subjectId: dependency.subjectId, subjectRevision: bound.revision, stampId: bound.stampId, catalog }] : [])] });
    }} /></Space></List.Item>} /> }]} /> : null}
    <Button icon={<Eye size={16} />} loading={busy} disabled={!isCurrent || (schemaVersion === 2 && !families.includes(family))} onClick={() => void run(async () => {
      const revision = generation.current;
      const request: Request = { requestId: crypto.randomUUID(), expectedRevision: subject.revision, finalStampId: subject.stamp!.id, schemaVersion, selection };
      const result = await mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${subject.subjectId}/publication-preview`, PreviewSchema, request);
      if (revision === generation.current) { setPreview({ request, result }); setConfirmed(false); }
    })}>Preview exact Catalog proposal</Button>
    {preview ? <Space direction="vertical" className="full-width"><pre className="json-evidence">{JSON.stringify(preview.result.envelope, null, 2)}</pre><Typography.Text copyable>{preview.result.envelopeSha256}</Typography.Text>
      <Checkbox checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)}>I reviewed these Catalog targets, versions, visibility, and source evidence.</Checkbox>
      <Button type="primary" icon={<Send size={16} />} loading={busy} disabled={!confirmed} onClick={() => modal.confirm({ title: "Seal and submit this reviewed proposal?", content: "Catalog will receive this exact proposal under your Platform identity. Its curators control publication.", okText: "Seal and submit", onOk: () => run(() => submit(preview.request)) })}>Seal and submit</Button>
    </Space> : null}
    <List header="Sealed proposal history" dataSource={publications} renderItem={(item) => <List.Item><Space direction="vertical" className="full-width"><Space><Tag>Revision {String(item.subjectRevision)}</Tag><Typography.Text copyable>{String(item.envelopeSha256)}</Typography.Text></Space><pre className="json-evidence">{JSON.stringify(item.receipts, null, 2)}</pre>
      <Button onClick={() => void run(async () => { const result = await requestJson(`${EVIDENCE_API}/evidence/subjects/${subject.subjectId}/publications/${String(item.id)}`, RecordValue); modal.info({ title: "Exact sealed proposal", width: 1000, content: <pre className="json-evidence">{JSON.stringify(result, null, 2)}</pre> }); })}>Inspect sealed evidence</Button>
      {Array.isArray(item.receipts) && !item.receipts.length ? <Button loading={busy} onClick={() => modal.confirm({ title: "Retry this exact sealed proposal?", content: "The original sealed envelope and source evidence will be used. No new revision will replace them.", okText: "Retry sealed submission", onOk: () => run(() => submit({ requestId: String(item.requestId), expectedRevision: Number(item.subjectRevision), finalStampId: String(item.finalStampId), schemaVersion: Number(item.schemaVersion) as 1 | 2, selection: item.selection as Selection })) })}>Retry sealed submission</Button> : null}
    </Space></List.Item>} />
    {moreHistory ? <Button loading={busy} onClick={() => void run(() => loadHistory(historyOffset + 25))}>Load older sealed proposals</Button> : null}
  </Space>;
}
