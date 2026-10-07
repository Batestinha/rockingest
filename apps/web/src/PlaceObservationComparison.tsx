import { Alert, Button, Collapse, Space, Table, Tag, Typography } from "antd";
import { PlaceObservationItemSchema } from "@topomare/rockingest-core";
import { useEffect, useRef, useState } from "react";
import { z } from "zod";
import { requestJson } from "./api.js";
import { displayEvidenceValue, EVIDENCE_API } from "./evidenceApi.js";

const Id = z.string().uuid(), Hash = z.string().regex(/^[a-f0-9]{64}$/u);
const Source = z.object({ documentId: Id, originalFilename: z.string(), sourceWorkId: Id, editionAssertionId: Id, editionLabel: z.string(), date: z.object({ precision: z.string(), value: z.string() }).nullable() }).strict();
const Evidence = z.object({ subjectId: Id, revision: z.number(), approvalState: z.enum(["current_approved", "draft", "returned", "stale"]), stampId: Id.nullable(), reviewIssues: z.array(z.string()),
  observation: PlaceObservationItemSchema, source: Source, legendDefinition: z.record(z.unknown()).nullable() }).strict();
const Physical = z.object({ version: z.literal("physical-units-v1"), value: z.number(), unit: z.enum(["min", "m"]), sourceValue: z.number(), sourceUnit: z.string(), conversionFactor: z.number() }).strict();
const Row = z.object({ evidence: Evidence, comparison: z.object({ status: z.enum(["equivalent", "conflict", "not_comparable"]), reasons: z.array(z.string()),
  normalization: z.object({ version: z.literal("physical-units-v1"), left: Physical, right: Physical }).strict().nullable(), groupKey: Hash.nullable(), independentSource: z.boolean() }).strict() }).strict();
const Cursor = z.object({ afterSubjectId: Id, afterObservationId: z.string(), generationSha256: Hash }).strict();
const Page = z.object({ schemaVersion: z.literal("rockingest-place-comparisons.v1"), reference: Evidence, rows: z.array(Row), issues: z.array(z.string()), generationSha256: Hash, nextCursor: Cursor.nullable(), truncated: z.boolean(), limit: z.number() }).strict();
type Observation = z.infer<typeof PlaceObservationItemSchema>;
const observationValue = (item: Observation): string => {
  if (item.kind === "rating") return `${item.numerator ?? "Unknown"}/${item.denominator ?? "Unknown"} · ${item.declaredScale} · ${item.direction.replaceAll("_", " ")} (subjective)`;
  if (item.kind === "chart") return `${item.title} · ${item.scope} · ${item.values.map(entry => `${entry.category}: ${entry.value ?? "Unknown"}${entry.basis === "estimated" ? ` ± ${entry.uncertainty ?? "?"}` : ""}`).join("; ")} ${item.unit}`;
  return displayEvidenceValue(item.value) + ("unit" in item && item.unit ? ` ${item.unit}` : "");
};
export function PlaceObservationComparison({ subjectId, revision, observationId, disabled }: { subjectId: string; revision: number; observationId: string; disabled: boolean }) {
  const [result, setResult] = useState<z.infer<typeof Page>>();
  const [busy, setBusy] = useState(false), [error, setError] = useState<string>();
  const generation = useRef(0);
  useEffect(() => { ++generation.current; setResult(undefined); setError(undefined); setBusy(false); return () => { ++generation.current; }; }, [subjectId, revision, observationId]);
  const load = async (cursor?: z.infer<typeof Cursor> | null) => {
    const requestGeneration = ++generation.current;
    setBusy(true); setError(undefined);
    try {
      const params = new URLSearchParams({ expectedRevision: String(revision), observationId, limit: "10", ...(cursor ?? {}) });
      const page = await requestJson(`${EVIDENCE_API}/evidence/subjects/${subjectId}/comparisons?${params}`, Page);
      if (requestGeneration !== generation.current) return;
      if (page.reference.subjectId !== subjectId || page.reference.revision !== revision || page.reference.observation.id !== observationId) throw new Error("Comparison belongs to a different source revision; reload the current evidence.");
      setResult(current => cursor && current ? { ...page, rows: [...current.rows, ...page.rows] } : page);
    } catch (cause) { if (requestGeneration === generation.current) { setResult(undefined); setError(cause instanceof Error ? cause.message : "Source comparison failed; reload the current evidence."); } }
    finally { if (requestGeneration === generation.current) setBusy(false); }
  };
  return <Space direction="vertical" className="full-width">
    <Button aria-label="Compare this observation across sources" aria-busy={busy} loading={busy} disabled={disabled} onClick={() => void load()}>Compare this observation across sources</Button>
    {disabled ? <Typography.Text type="secondary">Save this draft before comparing its current source bindings.</Typography.Text> : null}
    {error ? <Alert type="warning" showIcon message={error} /> : null}
    {result && !disabled ? <>
      <Alert type="info" message="Compare source interpretations" description={`Reference: ${result.reference.source.originalFilename} · revision ${result.reference.revision} · ${result.reference.approvalState.replaceAll("_", " ")}. Matching values do not establish truth. Corrections require a cited revision and a new Final Stamp.`} />
      {result.issues.length ? <Alert type="warning" message={result.issues.map(issue => issue.replaceAll("_", " ")).join(" · ")} /> : null}
      <Table<z.infer<typeof Row>> rowKey={row => `${row.evidence.subjectId}:${row.evidence.observation.id}`} dataSource={result.rows} pagination={false} size="small" tableLayout="fixed" scroll={{ x: 720 }}
        columns={[
          { title: "Source and wording", width: "45%", render: (_, row) => <Space direction="vertical"><Typography.Text strong>{row.evidence.source.originalFilename}</Typography.Text><Typography.Text>{row.evidence.source.editionLabel || "Edition unspecified"} · {row.evidence.source.date ? `${row.evidence.source.date.value} (${row.evidence.source.date.precision})` : "Date unknown"}</Typography.Text><Tag>{row.evidence.approvalState.replaceAll("_", " ")}</Tag><Typography.Paragraph ellipsis={{ rows: 3, expandable: true, symbol: "Show all wording" }}>{row.evidence.observation.sourceWording}</Typography.Paragraph></Space> },
          { title: "Recorded value", width: "25%", render: (_, row) => <Space direction="vertical"><Typography.Text>{observationValue(row.evidence.observation)}</Typography.Text>{row.comparison.normalization ? <Typography.Text type="secondary">Reference {row.comparison.normalization.left.value} {row.comparison.normalization.left.unit}; compared {row.comparison.normalization.right.value} {row.comparison.normalization.right.unit} · {row.comparison.normalization.version}</Typography.Text> : null}</Space> },
          { title: "Comparison", width: "30%", render: (_, row) => <Space direction="vertical"><Tag color={row.comparison.status === "conflict" ? "orange" : row.comparison.status === "equivalent" ? "blue" : "default"}>{row.comparison.status.replaceAll("_", " ")}</Tag><Typography.Text>{row.comparison.reasons.map(reason => reason.replaceAll("_", " ")).join(" · ")}</Typography.Text>{!row.comparison.independentSource ? <Tag>Same source work and edition</Tag> : null}</Space> }
        ]} expandable={{ expandedRowRender: row => <Collapse items={[{ key: "source", label: "Complete observations, source citations, alternatives and legend", children: <pre className="json-evidence">{JSON.stringify({ reference: result.reference, compared: row.evidence, comparison: row.comparison }, null, 2)}</pre> }]} /> }} />
      {result.nextCursor ? <Button aria-label="Load more source comparisons" aria-busy={busy} loading={busy} onClick={() => void load(result.nextCursor)}>Load more source comparisons</Button> : null}
    </> : null}
  </Space>;
}
