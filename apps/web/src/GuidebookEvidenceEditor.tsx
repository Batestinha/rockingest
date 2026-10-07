import { Alert, App, Button, Checkbox, Collapse, Form, Input, InputNumber, Select, Space, Table, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { evidenceApi, EVIDENCE_API, evidenceLabel, type ReviewSubjectDto, type SubjectSummary } from "./evidenceApi.js";
import { ReviewedTargetSelect, type ReviewedTarget } from "./ReviewedTargetSelect.js";
import { MapReferencePicker } from "./MapReferencePicker.js";
import { PlaceObservationComparison } from "./PlaceObservationComparison.js";

type RecordValue = Record<string, unknown>;
const record = (value: unknown): RecordValue => value && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
const records = (value: unknown): RecordValue[] => Array.isArray(value) ? value.map(record) : [];
const text = (value: unknown): string => value === null || value === undefined ? "" : String(value);
const number = (value: unknown): number | null => typeof value === "number" ? value : null;
const options = (values: string[]) => values.map((value) => ({ value, label: value.replaceAll("_", " ") }));

function LegendBinding({ value, onChange }: { value: RecordValue; onChange: (binding: RecordValue | undefined) => void }) {
  const { message } = App.useApp();
  const [legends, setLegends] = useState<SubjectSummary[]>([]);
  const [legend, setLegend] = useState<ReviewSubjectDto>();
  const [busy, setBusy] = useState(false);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const loadChoices = async (at = 0) => {
    const result = await evidenceApi.subjects({ kind: "legend", limit: 50, offset: at });
    setLegends((current) => at ? [...current, ...result.subjects] : result.subjects); setOffset(at); setMore(result.subjects.length === 50);
  };
  const load = async (id: string) => {
    setBusy(true);
    try {
      const subject = await evidenceApi.subject(id);
      if (subject.stale || !subject.stamp || subject.stamp.decision !== "approve" || subject.stamp.revision !== subject.revision) throw new Error("This legend needs a current human Final Stamp.");
      setLegend(subject);
    } catch (error) { void message.error(error instanceof Error ? error.message : "Could not load legend."); }
    finally { setBusy(false); }
  };
  useEffect(() => { void loadChoices().catch((error) => void message.error(error instanceof Error ? error.message : "Could not load legends.")); }, []);
  useEffect(() => { if (value.subjectId) void load(String(value.subjectId)); }, [value.subjectId]);
  return <Space direction="vertical" className="full-width">
    <Select className="full-width" aria-label="Reviewed source legend" value={legend?.subjectId ?? (value.subjectId ? String(value.subjectId) : undefined)} loading={busy} options={legends.map((item) => ({ value: item.subjectId, label: `${evidenceLabel(item)} · ${item.subjectId.slice(0, 8)}` }))} onChange={(id) => { onChange(undefined); if (id) void load(id); }} placeholder="Select the legend from this work, edition, and section" />
    {more ? <Button onClick={() => void loadChoices(offset + 50).catch((error) => void message.error(error instanceof Error ? error.message : "Could not load legends."))}>Load more source legends</Button> : null}
    {legend ? <Select className="full-width" aria-label="Legend symbol" value={value.symbolId ? String(value.symbolId) : undefined} options={records(legend.payload.symbols).filter((symbol) => symbol.disposition === "accepted").map((symbol) => ({ value: String(symbol.id), label: `${text(symbol.label)} · ${text(symbol.meaning)} · ${text(symbol.state)}` }))} onChange={(symbolId) => onChange({ subjectId: legend.subjectId, revision: legend.revision, stampId: legend.stamp!.id, symbolId })} placeholder="Choose the verified symbol meaning" /> : null}
    {value.symbolId ? <Button size="small" onClick={() => { onChange(undefined); setLegend(undefined); }}>Remove legend binding</Button> : null}
  </Space>;
}

export function GuidebookEvidenceEditor({ subject, value, onChange }: {
  subject: ReviewSubjectDto; value: RecordValue; onChange: (payload: RecordValue) => void;
}) {
  const [valueTypes, setValueTypes] = useState<Record<string, string>>({});
  const update = (changes: RecordValue) => onChange({ ...value, ...changes });
  const listKey = subject.subjectKind === "legend" ? "symbols" : "observations";
  const items = records(value[listKey]);
  const patchItem = (index: number, changes: RecordValue) => update({ [listKey]: items.map((item, position) => position === index ? { ...item, ...changes } : item) });
  const removeOptional = (index: number, key: string) => { const next = { ...items[index] }; delete next[key]; update({ [listKey]: items.map((item, position) => position === index ? next : item) }); };
  const field = (label: string, key: string, object: RecordValue, change: (changes: RecordValue) => void, required = false) => <Form.Item label={label} required={required}><Input aria-label={label} value={text(object[key])} onChange={(event) => change({ [key]: !required && !event.target.value ? undefined : event.target.value })} maxLength={4000} /></Form.Item>;
  if (subject.subjectKind === "topo_asset") return <Space direction="vertical" className="full-width" size="middle">
    <img className="evidence-preview" src={`${EVIDENCE_API}/evidence/assets/${String(value.assetId)}/image`} alt="Exact source crop submitted for Asset Stamp" />
    <Space wrap><Tag>{text(value.mimeType)}</Tag><Typography.Text>{text(value.width)} × {text(value.height)} pixels · {text(value.byteSize)} bytes · {text(value.orientationDegrees)}°</Typography.Text></Space>
    <Typography.Text copyable>{text(value.sha256)}</Typography.Text>
    <Form layout="vertical"><Form.Item label="Permitted use of this source image" required><Input.TextArea aria-label="Source image usage declaration" rows={3} value={text(record(value.usageDeclaration).description)} onChange={(event) => update({ usageDeclaration: { ...record(value.usageDeclaration), description: event.target.value } })} maxLength={4000} /></Form.Item></Form>
    <Alert type="info" message="Image publication is restricted to members" description="Verify the exact crop, orientation, original source, and permitted use before applying the Asset Stamp. Changing the raster requires a new immutable source asset." />
  </Space>;
  if (subject.subjectKind === "geographic_feature") {
    const verification = record(value.explicitVerification);
    const geometry = record(value.geometry);
    const coords = Array.isArray(verification.coordinates) && verification.coordinates.length === 2 ? verification.coordinates as [number, number] : undefined;
    return <Space direction="vertical" className="full-width" size="large"><Form layout="vertical">
      {field("Geographic feature label", "label", value, update, true)}
      <Form.Item label="Meaning"><Select aria-label="Geographic feature meaning" value={text(value.kind)} options={options(["parking", "trailhead", "approach", "boundary", "access", "hazard"])} onChange={(kind) => update({ kind })} /></Form.Item>
      <ReviewedTargetSelect placeOnly value={value.target as ReviewedTarget | undefined} onChange={(target) => { const next = { ...value }; delete next.target; onChange({ ...next, ...(target ? { target } : {}) }); }} />
      <Typography.Paragraph>Source origin: {text(value.origin).replaceAll("_", " ")} · WGS84, longitude first</Typography.Paragraph>
      <pre className="json-evidence">{JSON.stringify(geometry, null, 2)}</pre>
      {value.origin === "explicit_source_coordinates" ? <>
        <MapReferencePicker value={coords} onChange={(coordinates) => update({ explicitVerification: { ...verification, coordinates }, verifiedExplicitCoordinates: false })} />
        {field("Independent coordinate reference", "reference", verification, (changes) => update({ explicitVerification: { ...verification, ...changes }, verifiedExplicitCoordinates: false }), true)}
        <Space wrap><Form.Item label="Source precision (metres)" required><InputNumber min={0} value={number(verification.sourcePrecisionMeters)} onChange={(sourcePrecisionMeters) => update({ explicitVerification: { ...verification, sourcePrecisionMeters }, verifiedExplicitCoordinates: false })} /></Form.Item>
          <Form.Item label="Reference uncertainty (metres)" required><InputNumber min={0} value={number(verification.uncertaintyMeters)} onChange={(uncertaintyMeters) => update({ explicitVerification: { ...verification, uncertaintyMeters }, verifiedExplicitCoordinates: false })} /></Form.Item></Space>
        <Checkbox checked={value.verifiedExplicitCoordinates === true} onChange={(event) => update({ verifiedExplicitCoordinates: event.target.checked })}>I verified the datum, axis order, source wording, intended location, and independent reference.</Checkbox>
      </> : <Alert type="info" message="Coordinates are derived from the exact accepted map revision" description="Review the map anchors and feature geometry to change these coordinates." />}
      <Form.Item label="Conservative total uncertainty (metres)" required><InputNumber aria-label="Geographic uncertainty" min={0} value={number(value.uncertaintyMeters)} onChange={(uncertaintyMeters) => update({ uncertaintyMeters })} /></Form.Item>
      <Form.Item label="Disposition"><Select aria-label="Geographic interpretation disposition" value={text(value.disposition)} options={options(["unresolved", "accepted", "rejected"])} onChange={(disposition) => update({ disposition })} /></Form.Item>
    </Form></Space>;
  }
  return <Space direction="vertical" className="full-width" size="large">
    {subject.subjectKind === "legend" ? <><Alert type="info" showIcon message="Interpret this source's own legend" description="Unknown, inactive, and false have different meanings. Ratings retain the publisher's scale and direction; they remain source-attributed opinions." />
      <Form layout="vertical">{field("Guidebook section", "section", value, update)}</Form></> : null}
    <Collapse defaultActiveKey={items.length ? [String(items[0]!.id)] : []} items={items.map((item, index) => {
      const change = (changes: RecordValue) => patchItem(index, changes);
      return { key: String(item.id), label: <Space><Tag>{text(item.kind || "legend symbol")}</Tag><Typography.Text>{text(item.subjectName || item.label || item.title || item.criterion || item.attribute || `Item ${index + 1}`)}</Typography.Text><Tag color={item.disposition === "unresolved" ? "orange" : "default"}>{text(item.disposition)}</Tag></Space>, children: <Form layout="vertical">
        {subject.subjectKind === "legend" ? <>
          {field("Symbol label", "label", item, change, true)}{field("Symbol shape", "shape", item, change, true)}
          <Form.Item label="Symbol colours"><Select mode="tags" aria-label="Symbol colours" value={Array.isArray(item.colours) ? item.colours.map(String) : []} onChange={(colours) => change({ colours })} /></Form.Item>
          {field("Symbol meaning", "meaning", item, change, true)}{field("Meaning category", "category", item, change, true)}{field("Unit, if declared", "unit", item, change)}
          <Space wrap><Form.Item label="Symbol state"><Select aria-label="Symbol state" value={text(item.state)} options={options(["active", "inactive", "unknown"])} onChange={(state) => change({ state })} /></Form.Item>
            <Form.Item label="Truth value, when applicable"><Select allowClear aria-label="Symbol truth value" value={item.truthValue ? text(item.truthValue) : undefined} options={options(["true", "false", "unknown"])} onChange={(truthValue) => truthValue ? change({ truthValue }) : removeOptional(index, "truthValue")} /></Form.Item></Space>
          <Checkbox checked={Boolean(item.scale)} onChange={(event) => event.target.checked ? change({ scale: { min: null, max: null, direction: "nominal" } }) : removeOptional(index, "scale")}>This legend declares a scale</Checkbox>
          {item.scale ? <Space wrap><Form.Item label="Scale minimum"><InputNumber value={number(record(item.scale).min)} onChange={(min) => change({ scale: { ...record(item.scale), min } })} /></Form.Item><Form.Item label="Scale maximum"><InputNumber value={number(record(item.scale).max)} onChange={(max) => change({ scale: { ...record(item.scale), max } })} /></Form.Item><Form.Item label="Scale direction"><Select value={text(record(item.scale).direction)} options={options(["higher_is_more", "higher_is_less", "nominal"])} onChange={(direction) => change({ scale: { ...record(item.scale), direction } })} /></Form.Item></Space> : null}
        </> : <>
          <Form.Item label="Subject identified in this source"><Input aria-label="Subject identified in this source" value={text(item.subjectName)} onChange={(event) => change({ subjectName: event.target.value || null })} maxLength={4000} /></Form.Item>
          <Form.Item label="Source wording" required><Input.TextArea aria-label="Exact source wording" value={text(item.sourceWording)} onChange={(event) => change({ sourceWording: event.target.value })} rows={3} maxLength={16000} /></Form.Item>
          <ReviewedTargetSelect value={item.target as ReviewedTarget | undefined} onChange={(target) => target ? change({ target }) : removeOptional(index, "target")} />
          {item.kind === "attribute" ? <>
            <Form.Item label="Attribute"><Select value={text(item.attribute)} options={options(["walking_duration", "aspect", "elevation", "rock", "landing", "facilities", "access", "hazard", "other"])} onChange={(attribute) => change({ attribute })} /></Form.Item>
            <Form.Item label="Source value"><Space.Compact className="full-width"><Select aria-label="Attribute value type" value={valueTypes[String(item.id)] ?? (item.value === null || item.value === undefined ? "unknown" : typeof item.value)} options={options(["unknown", "string", "number", "boolean"])} onChange={(type) => { setValueTypes((current) => ({ ...current, [String(item.id)]: type })); change({ value: null }); }} />
              {(valueTypes[String(item.id)] ?? typeof item.value) === "number" ? <InputNumber aria-label="Numeric source attribute" value={number(item.value)} onChange={(value) => change({ value })} /> : (valueTypes[String(item.id)] ?? typeof item.value) === "boolean" ? <Select aria-label="Boolean source attribute" placeholder="Unknown until verified" value={typeof item.value === "boolean" ? String(item.value) : undefined} options={options(["true", "false"])} onChange={(value) => change({ value: value === "true" })} /> : (valueTypes[String(item.id)] ?? typeof item.value) === "string" ? <Input aria-label="Text source attribute" value={text(item.value)} onChange={(event) => change({ value: event.target.value || null })} /> : null}</Space.Compact></Form.Item>
            {field("Unit", "unit", item, change)}
            {item.attribute === "walking_duration" ? <>{field("Starting point", "startingPoint", item, change)}{field("Approach identifier, if applicable", "approachId", item, change)}<Typography.Paragraph type="secondary">A walking duration must identify its starting point or approach.</Typography.Paragraph></> : null}
          </> : null}
          {item.kind === "rating" ? <>
            {field("Rating criterion", "criterion", item, change, true)}{field("Publisher's declared scale", "declaredScale", item, change, true)}
            <Space wrap><Form.Item label="Numerator"><InputNumber value={number(item.numerator)} onChange={(numerator) => change({ numerator })} /></Form.Item><Form.Item label="Denominator"><InputNumber min={0.001} value={number(item.denominator)} onChange={(denominator) => change({ denominator })} /></Form.Item><Form.Item label="Direction"><Select value={text(item.direction)} options={options(["higher_is_more", "higher_is_less", "nominal"])} onChange={(direction) => change({ direction })} /></Form.Item></Space>
            <Tag>Publisher's subjective assessment</Tag>
          </> : null}
          {item.kind === "pictogram" ? <>{field("Pictogram criterion", "criterion", item, change, true)}<Form.Item label="Interpreted value"><Select value={text(item.value)} options={options(["true", "false", "unknown"])} onChange={(value) => change({ value })} /></Form.Item></> : null}
          {item.kind === "pictogram" || item.legend ? <Form.Item label="Reviewed source legend"><LegendBinding value={record(item.legend)} onChange={(legend) => legend ? change({ legend }) : removeOptional(index, "legend")} /></Form.Item> : <Button size="small" onClick={() => change({ legend: {} })}>Bind a source legend</Button>}
          {item.kind === "chart" ? <>
            {field("Chart title", "title", item, change, true)}{field("Chart scope", "scope", item, change, true)}{field("Horizontal axis", "horizontalAxis", item, change, true)}{field("Vertical axis", "verticalAxis", item, change, true)}{field("Chart unit", "unit", item, change, true)}{field("Grade system, if declared", "gradeSystem", item, change)}
            <Form.Item label="Total stated in the source"><InputNumber min={0} value={number(item.statedTotal)} onChange={(statedTotal) => statedTotal === null ? removeOptional(index, "statedTotal") : change({ statedTotal })} /></Form.Item>
            <Table<RecordValue> size="small" rowKey={(_, rowIndex) => String(rowIndex)} pagination={false} dataSource={records(item.values)} columns={[
              { title: "Category", render: (_, row, rowIndex) => <Input aria-label={`Chart category ${rowIndex + 1}`} value={text(row.category)} onChange={(event) => change({ values: records(item.values).map((value, offset) => offset === rowIndex ? { ...value, category: event.target.value } : value) })} /> },
              { title: "Value", render: (_, row, rowIndex) => <InputNumber aria-label={`Chart value ${rowIndex + 1}`} min={0} value={number(row.value)} onChange={(value) => change({ values: records(item.values).map((entry, offset) => offset === rowIndex ? { ...entry, value } : entry) })} /> },
              { title: "Basis", render: (_, row, rowIndex) => <Select aria-label={`Chart basis ${rowIndex + 1}`} value={text(row.basis)} options={options(["explicit", "estimated"])} onChange={(basis) => change({ values: records(item.values).map((entry, offset) => offset === rowIndex ? { ...entry, basis } : entry) })} /> },
              { title: "Uncertainty", render: (_, row, rowIndex) => <InputNumber aria-label={`Chart uncertainty ${rowIndex + 1}`} min={0} value={number(row.uncertainty)} onChange={(uncertainty) => change({ values: records(item.values).map((entry, offset) => offset === rowIndex ? { ...entry, uncertainty } : entry) })} /> }
            ]} />
            <Space wrap><Button disabled={records(item.values).length >= 250} onClick={() => change({ values: [...records(item.values), { category: "", value: null, basis: "explicit", uncertainty: null }] })}>Add chart category</Button><Button disabled={records(item.values).length <= 1} onClick={() => change({ values: records(item.values).slice(0, -1) })}>Remove last draft category</Button></Space>
            <Alert type="info" message="Chart counts remain source observations" description="Estimates require nonzero uncertainty. Chart counts never create route candidates." />
          </> : null}
          {field("Interpretation uncertainty", "uncertainty", item, change)}
          <Space wrap>{Array.isArray(item.alternatives) ? item.alternatives.map((alternative, alternativeIndex) => <Tag key={alternativeIndex}>{alternative === null ? "Unknown" : text(alternative)}</Tag>) : null}</Space>
          <Collapse items={[{ key: "provenance", label: "Source and extraction provenance", children: <pre className="json-evidence">{JSON.stringify(item.provenance, null, 2)}</pre> }]} />
          <PlaceObservationComparison subjectId={subject.subjectId} revision={subject.revision} observationId={String(item.id)} disabled={JSON.stringify(value) !== JSON.stringify(subject.payload)} />
        </>}
        <Form.Item label="Item disposition"><Select aria-label={`Disposition for item ${index + 1}`} value={text(item.disposition)} options={options(["unresolved", "accepted", "rejected"])} onChange={(disposition) => change({ disposition })} /></Form.Item>
      </Form> };
    })} />
    {subject.subjectKind === "legend" ? <Button disabled={items.length >= 250} onClick={() => update({ symbols: [...items, { id: crypto.randomUUID(), shape: "", colours: [], label: "", meaning: "", category: "", state: "unknown", disposition: "unresolved", citationIds: subject.citationIds }] })}>Add source legend symbol</Button> : null}
  </Space>;
}
