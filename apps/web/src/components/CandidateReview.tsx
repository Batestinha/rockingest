import { Alert, Button, Card, Empty, Image, Input, InputNumber, List, Select, Space, Switch, Tag, Typography, message } from "antd";
import { Check, HelpCircle, Pencil, RefreshCw, Search, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  apiUrl,
  type CandidateEntity,
  type RenderedPageTable,
  type RenderedTableRow,
  fetchCandidatesPage,
  reviewCandidate
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";
import { DiagnosticJsonCollapse, WorkbenchSection } from "./Workbench";

const { Text } = Typography;
const { TextArea } = Input;
const candidateAutoRefreshSeconds = 15;
const candidatePageSize = 25;

type PayloadRecord = Record<string, unknown>;
type FieldKind = "text" | "textarea" | "number" | "select" | "switch";

interface RefreshOptions {
  silent?: boolean;
}

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

interface FieldConfig {
  key: string;
  label: string;
  kind: FieldKind;
  required?: boolean;
  options?: Array<{ label: string; value: string }>;
}

const stateOptions = [
  { label: "Pending", value: "pending" },
  { label: "Needs context", value: "needs_more_context" },
  { label: "Approved", value: "approved" },
  { label: "Edited", value: "edited" },
  { label: "Rejected", value: "rejected" },
  { label: "All", value: "all" }
];

const typeOptions = [
  { label: "All types", value: "all" },
  { label: "Areas", value: "area" },
  { label: "Crags", value: "crag" },
  { label: "Sectors", value: "sector" },
  { label: "Walls", value: "wall" },
  { label: "Sport routes", value: "sport_route" },
  { label: "Boulders", value: "boulder_problem" },
  { label: "Multipitch", value: "multipitch_route" },
  { label: "Pitches", value: "pitch" },
  { label: "Approaches", value: "approach" },
  { label: "Parking", value: "parking" },
  { label: "Access", value: "access_note" },
  { label: "Hazards", value: "hazard_note" },
  { label: "Topo images", value: "topo_image" }
];

const candidateTypeOptions = typeOptions.filter((option) => option.value !== "all");

const sourceOptions = [
  { label: "All sources", value: "all" },
  { label: "Parser claims", value: "deterministic" },
  { label: "Codex artifacts", value: "llm_assisted" },
  { label: "Unknown", value: "unknown" }
];

const accessStatusOptions = [
  { label: "Open", value: "open" },
  { label: "Restricted", value: "restricted" },
  { label: "Seasonal", value: "seasonal" },
  { label: "Banned", value: "banned" },
  { label: "Unknown", value: "unknown" }
];

const severityOptions = [
  { label: "Low", value: "low" },
  { label: "Medium", value: "medium" },
  { label: "High", value: "high" },
  { label: "Unknown", value: "unknown" }
];

const routeFields: FieldConfig[] = [
  { key: "name", label: "Name", kind: "text", required: true },
  { key: "grade", label: "Grade", kind: "text" },
  { key: "lengthMeters", label: "Length (m)", kind: "number" },
  { key: "protection", label: "Protection", kind: "text" },
  { key: "description", label: "Description", kind: "textarea" },
  { key: "firstAscent", label: "First ascent", kind: "text" },
  { key: "sourceLabel", label: "Source label", kind: "text" }
];

const pitchFields: FieldConfig[] = [
  { key: "pitchNumber", label: "Pitch number", kind: "number", required: true },
  { key: "name", label: "Name", kind: "text" },
  { key: "grade", label: "Grade", kind: "text" },
  { key: "lengthMeters", label: "Length (m)", kind: "number" },
  { key: "protection", label: "Protection", kind: "text" },
  { key: "description", label: "Description", kind: "textarea" }
];

const payloadFieldConfig: Record<string, FieldConfig[]> = {
  area: [
    { key: "name", label: "Name", kind: "text", required: true },
    { key: "parentName", label: "Parent area", kind: "text" },
    { key: "notes", label: "Notes", kind: "textarea" }
  ],
  crag: [
    { key: "name", label: "Name", kind: "text", required: true },
    { key: "areaName", label: "Area", kind: "text" },
    { key: "aspect", label: "Aspect", kind: "text" },
    { key: "notes", label: "Notes", kind: "textarea" }
  ],
  sector: [
    { key: "name", label: "Name", kind: "text", required: true },
    { key: "cragName", label: "Crag", kind: "text" },
    { key: "notes", label: "Notes", kind: "textarea" }
  ],
  wall: [
    { key: "name", label: "Name", kind: "text", required: true },
    { key: "sectorName", label: "Sector", kind: "text" },
    { key: "aspect", label: "Aspect", kind: "text" },
    { key: "notes", label: "Notes", kind: "textarea" }
  ],
  sport_route: routeFields,
  boulder_problem: [
    ...routeFields,
    { key: "sitStart", label: "Sit start", kind: "switch" }
  ],
  multipitch_route: routeFields,
  pitch: [
    { key: "routeName", label: "Route", kind: "text" },
    ...pitchFields
  ],
  approach: [
    { key: "targetName", label: "Target", kind: "text" },
    { key: "description", label: "Description", kind: "textarea", required: true },
    { key: "estimatedMinutes", label: "Estimated minutes", kind: "number" }
  ],
  parking: [
    { key: "name", label: "Name", kind: "text" },
    { key: "description", label: "Description", kind: "textarea" },
    { key: "latitude", label: "Latitude", kind: "number" },
    { key: "longitude", label: "Longitude", kind: "number" }
  ],
  access_note: [
    { key: "targetName", label: "Target", kind: "text" },
    { key: "status", label: "Status", kind: "select", required: true, options: accessStatusOptions },
    { key: "note", label: "Note", kind: "textarea", required: true }
  ],
  hazard_note: [
    { key: "targetName", label: "Target", kind: "text" },
    { key: "severity", label: "Severity", kind: "select", required: true, options: severityOptions },
    { key: "note", label: "Note", kind: "textarea", required: true }
  ],
  topo_image: [
    { key: "title", label: "Title", kind: "text" },
    { key: "sourceAssetId", label: "Source asset ID", kind: "text" }
  ]
};

type ReviewDecision = "approved" | "edited" | "rejected" | "needs_more_context";

function isRecord(value: unknown): value is PayloadRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function fieldRecord(record: PayloadRecord, key: string): PayloadRecord | null {
  const value = record[key];
  return isRecord(value) ? value : null;
}

function fieldValue(record: PayloadRecord, key: string): unknown {
  const extracted = fieldRecord(record, key);
  return extracted && "value" in extracted ? extracted.value : record[key];
}

function fieldAsString(record: PayloadRecord, key: string): string {
  const value = fieldValue(record, key);
  return typeof value === "string" ? value : "";
}

function fieldAsNumber(record: PayloadRecord, key: string): number | null {
  const value = fieldValue(record, key);
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function fieldAsBoolean(record: PayloadRecord, key: string): boolean {
  return fieldValue(record, key) === true;
}

function updateExtractedField(record: PayloadRecord, key: string, value: unknown, required = false): PayloadRecord {
  const next = { ...record };
  const empty = value === undefined || value === null || (typeof value === "string" && value.trim() === "");
  if (empty && !required) {
    delete next[key];
    return next;
  }

  const existing = fieldRecord(record, key);
  next[key] = existing ? { ...existing, value } : { value };
  return next;
}

function normalizePayload(rawPayload: unknown, fallbackType: string): PayloadRecord {
  const payload = isRecord(rawPayload) ? { ...rawPayload } : {};
  const entityType = typeof payload.entityType === "string" ? payload.entityType : fallbackType;
  payload.entityType = entityType;

  if (entityType === "sport_route" || entityType === "multipitch_route") {
    payload.gradeSystem = "french_sport";
  }
  if (entityType === "boulder_problem") {
    payload.gradeSystem = "font_boulder";
  }
  if (entityType === "multipitch_route" && !Array.isArray(payload.pitches)) {
    payload.pitches = [];
  }
  if (entityType === "topo_image" && !Array.isArray(payload.routeLabels)) {
    payload.routeLabels = [];
  }

  return payload;
}

function setEntityType(payload: PayloadRecord, entityType: string): PayloadRecord {
  return normalizePayload({ ...payload, entityType }, entityType);
}

function routeLabelValues(payload: PayloadRecord): string[] {
  const labels = payload.routeLabels;
  if (!Array.isArray(labels)) {
    return [];
  }
  return labels
    .map((label) => {
      if (typeof label === "string") {
        return label;
      }
      return isRecord(label) && typeof label.value === "string" ? label.value : "";
    })
    .filter((label) => label.trim().length > 0);
}

function updateRouteLabels(payload: PayloadRecord, value: string): PayloadRecord {
  const labels = value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => ({ value: line }));
  return { ...payload, routeLabels: labels };
}

function pitchRows(payload: PayloadRecord): PayloadRecord[] {
  return Array.isArray(payload.pitches) ? payload.pitches.filter(isRecord) : [];
}

function updatePitch(payload: PayloadRecord, index: number, key: string, value: unknown, required = false): PayloadRecord {
  const pitches = pitchRows(payload);
  const current = pitches[index] ?? {};
  const nextPitch = updateExtractedField(current, key, value, required);
  const nextPitches = [...pitches];
  nextPitches[index] = nextPitch;
  return { ...payload, pitches: nextPitches };
}

function addPitch(payload: PayloadRecord): PayloadRecord {
  const pitches = pitchRows(payload);
  return {
    ...payload,
    pitches: [...pitches, { pitchNumber: { value: pitches.length + 1 } }]
  };
}

function removePitch(payload: PayloadRecord, index: number): PayloadRecord {
  return { ...payload, pitches: pitchRows(payload).filter((_, itemIndex) => itemIndex !== index) };
}

function confidenceColor(confidence?: number | null): string {
  if (confidence == null) {
    return "default";
  }
  if (confidence >= 0.8) {
    return "green";
  }
  if (confidence >= 0.5) {
    return "gold";
  }
  return "red";
}

function citationPreview(citation: unknown, index: number): JSX.Element | null {
  if (!isRecord(citation)) {
    return null;
  }
  const text = typeof citation.sourceText === "string" ? citation.sourceText : null;
  const page = typeof citation.pageNumber === "number" ? `p.${citation.pageNumber}` : "source";
  const confidence = typeof citation.confidence === "number" ? ` ${Math.round(citation.confidence * 100)}%` : "";
  const table = typeof citation.renderedTableKey === "string" ? " table" : "";
  return (
    <Tag key={`${page}-${index}`} className="citation-tag">
      {page}
      {table}
      {confidence}
      {text ? `: ${text.slice(0, 90)}` : ""}
    </Tag>
  );
}

function renderedTableKey(table: RenderedPageTable): string {
  if (typeof table.renderedTableKey === "string") {
    return table.renderedTableKey;
  }
  const payload = isRecord(table.payload) ? table.payload : null;
  return typeof payload?.renderedTableKey === "string" ? payload.renderedTableKey : `table-${table.tableIndex ?? 0}`;
}

function pageRenderedTables(candidate: CandidateEntity): RenderedPageTable[] {
  const sourcePage = candidate.sourcePage;
  if (!sourcePage) {
    return [];
  }
  if (Array.isArray(sourcePage.renderedTables) && sourcePage.renderedTables.length) {
    return sourcePage.renderedTables;
  }
  return Array.isArray(sourcePage.artifact.tables) ? sourcePage.artifact.tables : [];
}

function renderedTableReferences(candidate: CandidateEntity): Array<{ key: string; rowIndex?: number }> {
  return candidate.sourceCitations
    .filter(isRecord)
    .flatMap((citation) => {
      const key = typeof citation.renderedTableKey === "string" ? citation.renderedTableKey : "";
      const rowIndex = typeof citation.renderedTableRowIndex === "number" ? citation.renderedTableRowIndex : undefined;
      if (!key) {
        return [];
      }
      return rowIndex === undefined ? [{ key }] : [{ key, rowIndex }];
    });
}

function renderedRowMatches(row: RenderedTableRow, tableKey: string, references: Array<{ key: string; rowIndex?: number }>): boolean {
  return references.some((reference) => reference.key === tableKey && reference.rowIndex === row.rowIndex);
}

function RenderedTableProvenance(props: { candidate: CandidateEntity }): JSX.Element | null {
  const tables = pageRenderedTables(props.candidate);
  if (!tables.length) {
    return null;
  }

  const references = renderedTableReferences(props.candidate);
  return (
    <div className="rendered-table-panel">
      <div className="payload-section-heading">
        <Text strong>Rendered table provenance</Text>
        <Tag>{tables.length} table{tables.length === 1 ? "" : "s"}</Tag>
      </div>
      {tables.map((table) => {
        const key = renderedTableKey(table);
        const rows = Array.isArray(table.rows) ? table.rows : [];
        return (
          <div className="rendered-table-block" key={table.id ?? key}>
            <Space size="small" wrap>
              <Tag>Table {table.tableIndex ?? 0}</Tag>
              {typeof table.orientationDegrees === "number" ? <Tag>{table.orientationDegrees} deg</Tag> : null}
              {typeof table.confidence === "number" ? <Tag color={confidenceColor(table.confidence)}>{Math.round(table.confidence * 100)}%</Tag> : null}
              <Text type="secondary" copyable>{key}</Text>
            </Space>
            <div className="rendered-table-rows">
              {rows.slice(0, 14).map((row) => {
                const cells = Array.isArray(row.cells) ? row.cells.filter((cell) => cell.text.trim()) : [];
                const matched = renderedRowMatches(row, key, references);
                return (
                  <div className={`rendered-table-row${matched ? " matched" : ""}`} key={row.rowIndex}>
                    <Tag>{row.rowIndex + 1}</Tag>
                    <div className="rendered-table-cells">
                      {cells.length ? cells.map((cell) => (
                        <span className="rendered-table-cell" key={`${row.rowIndex}-${cell.columnIndex}`}>
                          {cell.text}
                        </span>
                      )) : <span className="rendered-table-cell muted">{row.text || "Empty row"}</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function normalizedPayloadRecord(candidate: CandidateEntity): PayloadRecord {
  return isRecord(candidate.normalizedPayload) ? candidate.normalizedPayload : {};
}

function extractionSourceLabel(source: string): string {
  switch (source) {
    case "deterministic":
      return "Parser claim";
    case "llm_assisted":
      return "Codex artifact";
    default:
      return "Unknown source";
  }
}

function extractionSourceColor(source: string): string {
  switch (source) {
    case "deterministic":
      return "blue";
    case "llm_assisted":
      return "purple";
    default:
      return "default";
  }
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function requiredPayloadWarnings(payload: PayloadRecord): string[] {
  const entityType = typeof payload.entityType === "string" ? payload.entityType : "";
  const configs = payloadFieldConfig[entityType] ?? [];
  const missing = configs
    .filter((field) => field.required)
    .filter((field) => {
      if (field.kind === "number") {
        return fieldAsNumber(payload, field.key) === null;
      }
      return fieldAsString(payload, field.key).trim() === "";
    })
    .map((field) => field.label);
  return missing.length ? [`Missing required field${missing.length === 1 ? "" : "s"}: ${missing.join(", ")}`] : [];
}

function searchTextForCandidate(candidate: CandidateEntity): string {
  return [
    candidate.id,
    candidate.displayName,
    candidate.entityType,
    candidate.reviewState,
    candidate.sourceDocument.originalFilename,
    candidate.sourceDocument.id,
    candidate.sourcePage?.pageNumber,
    candidate.sourcePage?.textPreview,
    JSON.stringify(candidate.sourceCitations)
  ]
    .filter((value) => value !== undefined && value !== null)
    .join(" ")
    .toLowerCase();
}

function PayloadField(props: {
  payload: PayloadRecord;
  field: FieldConfig;
  onChange: (payload: PayloadRecord) => void;
}): JSX.Element {
  const { payload, field, onChange } = props;
  const label = field.required ? `${field.label} *` : field.label;

  if (field.kind === "number") {
    return (
      <label className="payload-field">
        <Text type="secondary">{label}</Text>
        <InputNumber
          value={fieldAsNumber(payload, field.key)}
          onChange={(value) => onChange(updateExtractedField(payload, field.key, typeof value === "number" ? value : null, field.required))}
          className="full-width"
        />
      </label>
    );
  }

  if (field.kind === "select") {
    return (
      <label className="payload-field">
        <Text type="secondary">{label}</Text>
        <Select
          value={fieldAsString(payload, field.key) || undefined}
          options={field.options ?? []}
          onChange={(value) => onChange(updateExtractedField(payload, field.key, value, field.required))}
          allowClear={!field.required}
        />
      </label>
    );
  }

  if (field.kind === "switch") {
    return (
      <label className="payload-field payload-switch-field">
        <Text type="secondary">{field.label}</Text>
        <Switch
          checked={fieldAsBoolean(payload, field.key)}
          onChange={(checked) => onChange(updateExtractedField(payload, field.key, checked, true))}
        />
      </label>
    );
  }

  if (field.kind === "textarea") {
    return (
      <label className="payload-field payload-field-wide">
        <Text type="secondary">{label}</Text>
        <TextArea
          value={fieldAsString(payload, field.key)}
          onChange={(event) => onChange(updateExtractedField(payload, field.key, event.target.value, field.required))}
          autoSize={{ minRows: 2, maxRows: 6 }}
        />
      </label>
    );
  }

  return (
    <label className="payload-field">
      <Text type="secondary">{label}</Text>
      <Input
        value={fieldAsString(payload, field.key)}
        onChange={(event) => onChange(updateExtractedField(payload, field.key, event.target.value, field.required))}
      />
    </label>
  );
}

function PitchEditor(props: {
  payload: PayloadRecord;
  onChange: (payload: PayloadRecord) => void;
}): JSX.Element | null {
  const { payload, onChange } = props;
  if (payload.entityType !== "multipitch_route") {
    return null;
  }

  const pitches = pitchRows(payload);
  return (
    <Space direction="vertical" size="small" className="full-width">
      <div className="payload-section-heading">
        <Text strong>Pitches</Text>
        <Button size="small" onClick={() => onChange(addPitch(payload))}>Add pitch</Button>
      </div>
      {pitches.length ? pitches.map((pitch, index) => (
        <div className="pitch-editor" key={index}>
          <div className="payload-section-heading">
            <Text type="secondary">Pitch {index + 1}</Text>
            <Button size="small" danger onClick={() => onChange(removePitch(payload, index))}>Remove</Button>
          </div>
          <div className="payload-form-grid">
            {pitchFields.map((field) => (
              <PayloadField
                key={field.key}
                payload={pitch}
                field={field}
                onChange={(nextPitch) => {
                  const nextPitches = [...pitches];
                  nextPitches[index] = nextPitch;
                  onChange({ ...payload, pitches: nextPitches });
                }}
              />
            ))}
          </div>
        </div>
      )) : <Text type="secondary">No pitches listed.</Text>}
    </Space>
  );
}

function CandidatePayloadEditor(props: {
  payload: PayloadRecord;
  onChange: (payload: PayloadRecord) => void;
}): JSX.Element {
  const { payload, onChange } = props;
  const entityType = typeof payload.entityType === "string" ? payload.entityType : "sport_route";
  const fields = payloadFieldConfig[entityType] ?? [];

  return (
    <Space direction="vertical" size="small" className="candidate-payload-editor">
      <label className="payload-field payload-type-field">
        <Text type="secondary">Entity type</Text>
        <Select
          value={entityType}
          options={candidateTypeOptions}
          onChange={(value) => onChange(setEntityType(payload, value))}
        />
      </label>
      <div className="payload-form-grid">
        {fields.map((field) => (
          <PayloadField key={field.key} payload={payload} field={field} onChange={onChange} />
        ))}
      </div>
      {entityType === "topo_image" ? (
        <label className="payload-field payload-field-wide">
          <Text type="secondary">Route labels</Text>
          <TextArea
            value={routeLabelValues(payload).join("\n")}
            onChange={(event) => onChange(updateRouteLabels(payload, event.target.value))}
            autoSize={{ minRows: 2, maxRows: 8 }}
          />
        </label>
      ) : null}
      <PitchEditor payload={payload} onChange={onChange} />
    </Space>
  );
}

function CandidateCard(props: {
  candidate: CandidateEntity;
  reviewerName: string;
  reviewerEmail: string;
  onEditingChange: (candidateId: string, editing: boolean) => void;
  onReviewed: () => Promise<void>;
}): JSX.Element {
  const { candidate, reviewerName, reviewerEmail, onEditingChange, onReviewed } = props;
  const [notes, setNotes] = useState("");
  const [draftPayload, setDraftPayload] = useState<PayloadRecord>(() => normalizePayload(candidate.rawPayload, candidate.entityType));
  const [busyDecision, setBusyDecision] = useState<ReviewDecision | null>(null);

  useEffect(() => {
    setNotes("");
    setDraftPayload(normalizePayload(candidate.rawPayload, candidate.entityType));
    onEditingChange(candidate.id, false);

    return () => {
      onEditingChange(candidate.id, false);
    };
  }, [candidate.id, candidate.rawPayload, candidate.entityType, onEditingChange]);

  const updateDraftPayload = useCallback((payload: PayloadRecord) => {
    setDraftPayload(payload);
    onEditingChange(candidate.id, true);
  }, [candidate.id, onEditingChange]);

  const decide = async (decision: ReviewDecision) => {
    const warnings = decision === "edited" ? requiredPayloadWarnings(draftPayload) : [];
    if (warnings.length) {
      message.error(warnings.join(" "));
      return;
    }

    setBusyDecision(decision);
    try {
      await reviewCandidate({
        candidateId: candidate.id,
        reviewerName,
        decision,
        ...(reviewerEmail ? { reviewerEmail } : {}),
        ...(decision === "edited" ? { editedPayload: draftPayload } : {}),
        ...(notes ? { notes } : {})
      });
      setNotes("");
      onEditingChange(candidate.id, false);
      await onReviewed();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not save review decision");
    } finally {
      setBusyDecision(null);
    }
  };

  const latestDecision = candidate.reviewDecisions[0];
  const metadata = normalizedPayloadRecord(candidate);
  const extractionSource = typeof metadata.extractionSource === "string" ? metadata.extractionSource : "unknown";
  const provider = typeof metadata.provider === "string" ? metadata.provider : null;
  const model = typeof metadata.model === "string" ? metadata.model : null;
  const task = typeof metadata.task === "string" ? metadata.task : null;
  const warnings = stringList(metadata.warnings);
  const draftChanged = JSON.stringify(draftPayload) !== JSON.stringify(normalizePayload(candidate.rawPayload, candidate.entityType));

  return (
    <Card className="candidate-card" size="small">
      <Space direction="vertical" size="small" className="full-width">
        <div className="candidate-heading">
          <Space wrap>
            <Tag>{candidate.entityType}</Tag>
            <Tag color={extractionSourceColor(extractionSource)}>{extractionSourceLabel(extractionSource)}</Tag>
            <Tag>
              {candidate.confidence == null ? "parser score unknown" : `Parser score ${Math.round(candidate.confidence * 100)}%`}
            </Tag>
            <Tag color="gold">unverified parser claim</Tag>
            {provider ? <Tag>{model ? `${provider} / ${model}` : provider}</Tag> : null}
            {task ? <Tag>{task}</Tag> : null}
            <Text strong>{candidate.displayName ?? "Unnamed candidate"}</Text>
          </Space>
          <Text type="secondary" copyable>
            {candidate.id}
          </Text>
        </div>

        <Space wrap>
          <Text type="secondary">{candidate.sourceDocument.originalFilename}</Text>
          {candidate.sourcePage ? <Tag>Page {candidate.sourcePage.pageNumber}</Tag> : null}
          <Tag>{candidate.reviewState}</Tag>
          {latestDecision ? <Tag>{latestDecision.decision}</Tag> : null}
        </Space>

        {candidate.sourcePage ? (
          <div className="candidate-source-grid">
            {candidate.sourcePage.imageUrl ? (
              <Image
                src={apiUrl(candidate.sourcePage.imageUrl)}
                alt={`Page ${candidate.sourcePage.pageNumber}`}
                className="candidate-page-image"
              />
            ) : null}
            <pre className="source-preview">{candidate.sourcePage.textPreview || "No text extracted"}</pre>
          </div>
        ) : null}

        <Alert
          type="warning"
          showIcon
          message="Parser output is not trusted as candidate truth. Codex must verify the source and produce the final candidate proposal before anything can enter the canonical DB."
        />

        {candidate.sourceCitations.length ? (
          <Space wrap>{candidate.sourceCitations.map((citation, index) => citationPreview(citation, index))}</Space>
        ) : null}

        <RenderedTableProvenance candidate={candidate} />

        {warnings.length ? <Alert type="warning" showIcon message={warnings.join(" ")} /> : null}

        <WorkbenchSection title="Candidate Fields" description="Edit structured fields only when the source evidence supports the correction.">
          <CandidatePayloadEditor payload={draftPayload} onChange={updateDraftPayload} />
        </WorkbenchSection>
        <DiagnosticJsonCollapse
          value={{
            candidateId: candidate.id,
            rawPayload: candidate.rawPayload,
            draftPayload,
            normalizedPayload: candidate.normalizedPayload
          }}
          label="Candidate payload diagnostics"
        />
        <TextArea
          value={notes}
          onChange={(event) => {
            setNotes(event.target.value);
            onEditingChange(candidate.id, true);
          }}
          placeholder="Review notes"
          autoSize={{ minRows: 2, maxRows: 5 }}
        />

        <Space wrap>
          <Button icon={<Pencil size={16} />} onClick={() => void decide("edited")} loading={busyDecision === "edited"} disabled={!draftChanged}>
            Send edited claim to Codex
          </Button>
          <Button icon={<HelpCircle size={16} />} onClick={() => void decide("needs_more_context")} loading={busyDecision === "needs_more_context"}>
            Needs Codex review
          </Button>
          <Button danger icon={<X size={16} />} onClick={() => void decide("rejected")} loading={busyDecision === "rejected"}>
            Reject parser claim
          </Button>
        </Space>
      </Space>
    </Card>
  );
}

export function CandidateReview(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [reviewerName, setReviewerName] = useState("Local reviewer");
  const [reviewerEmail, setReviewerEmail] = useState("");
  const [reviewState, setReviewState] = useState("pending");
  const [entityType, setEntityType] = useState("all");
  const [extractionSource, setExtractionSource] = useState("all");
  const [query, setQuery] = useState("");
  const [candidates, setCandidates] = useState<CandidateEntity[]>([]);
  const [candidatePage, setCandidatePage] = useState<PageState>({ current: 1, pageSize: candidatePageSize, total: 0 });
  const [loading, setLoading] = useState(false);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);
  const [dirtyCandidateIds, setDirtyCandidateIds] = useState<Set<string>>(() => new Set());

  const markCandidateEditing = useCallback((candidateId: string, editing: boolean) => {
    setDirtyCandidateIds((current) => {
      const next = new Set(current);
      if (editing) {
        next.add(candidateId);
      } else {
        next.delete(candidateId);
      }
      return next;
    });
  }, []);

  const refresh = useCallback(async (options: RefreshOptions = {}) => {
    const silent = options.silent === true;
    if (!silent) {
      setLoading(true);
    }
    try {
      const result = await fetchCandidatesPage({
        state: reviewState,
        ...(entityType === "all" ? {} : { type: entityType }),
        ...(extractionSource === "all" ? {} : { extractionSource }),
        ...(query.trim() ? { q: query.trim() } : {}),
        limit: candidatePage.pageSize,
        offset: (candidatePage.current - 1) * candidatePage.pageSize
      });
      const nextCandidates = result.candidates;
      setCandidates(nextCandidates);
      setCandidatePage((current) => ({ ...current, total: result.pagination.total }));
      setDirtyCandidateIds((current) => {
        const candidateIds = new Set(nextCandidates.map((candidate) => candidate.id));
        return new Set([...current].filter((candidateId) => candidateIds.has(candidateId)));
      });
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load candidates");
      }
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, [candidatePage.current, candidatePage.pageSize, entityType, extractionSource, query, reviewState]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    setCandidatePage((current) => current.current === 1 ? current : { ...current, current: 1 });
  }, [entityType, extractionSource, query, reviewState]);

  const hasUnsavedEdits = dirtyCandidateIds.size > 0;
  const autoRefreshPaused = loading || hasUnsavedEdits;
  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: candidateAutoRefreshSeconds * 1000,
    onRefresh: () => refresh({ silent: true }),
    paused: autoRefreshPaused
  });

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Input
            aria-label="Reviewer name"
            value={reviewerName}
            onChange={(event) => setReviewerName(event.target.value)}
            className="reviewer-input"
          />
          <Input
            aria-label="Reviewer email"
            value={reviewerEmail}
            onChange={(event) => setReviewerEmail(event.target.value)}
            placeholder="Reviewer email"
            className="reviewer-input"
          />
          <Input
            aria-label="Search candidates"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search candidates"
            prefix={<Search size={16} />}
            allowClear
            className="search-input"
          />
          <Select value={reviewState} options={stateOptions} onChange={setReviewState} className="filter-select" />
          <Select value={entityType} options={typeOptions} onChange={setEntityType} className="filter-select" />
          <Select
            value={extractionSource}
            options={sourceOptions}
            onChange={setExtractionSource}
            className="filter-select"
          />
          <Button icon={<RefreshCw size={16} />} onClick={() => void refresh()} loading={loading}>
            Refresh
          </Button>
          <AutoRefreshControl
            enabled={autoRefreshEnabled}
            intervalSeconds={candidateAutoRefreshSeconds}
            lastUpdatedAt={lastUpdatedAt}
            onEnabledChange={setAutoRefreshEnabled}
            paused={autoRefreshPaused}
            pausedReason={hasUnsavedEdits ? "unsaved edits" : "loading"}
          />
        </Space>
      </Card>

      {candidates.length === 0 ? (
        <Empty description="No candidates match the current filters" />
      ) : (
        <List
          loading={loading}
          dataSource={candidates}
          pagination={{
            current: candidatePage.current,
            pageSize: candidatePage.pageSize,
            total: candidatePage.total,
            showSizeChanger: true,
            pageSizeOptions: [10, 25, 50, 100],
            onChange: (page, pageSize) => {
              setCandidatePage({ current: page, pageSize, total: candidatePage.total });
            }
          }}
          renderItem={(candidate) => (
            <List.Item>
              <CandidateCard
                candidate={candidate}
                reviewerName={reviewerName}
                reviewerEmail={reviewerEmail}
                onEditingChange={markCandidateEditing}
                onReviewed={refresh}
              />
            </List.Item>
          )}
        />
      )}
    </Space>
  );
}
