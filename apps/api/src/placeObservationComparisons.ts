import { z } from "zod";
import { comparePlaceObservations, LegendPayloadSchema, normalizedValue, PlaceObservationPayloadSchema,
  type ComparedLegendSymbol, type ComparedPlaceObservation, type PlaceObservationComparison, type ReviewSubject } from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceHash, evidenceRow, requireRevision, type EvidenceClient } from "./evidenceReviewStore.js";
import { loadSubject } from "./reviewSubjectService.js";
import { sourceReviewGeneration } from "./sourceReviewGeneration.js";

export const PlaceComparisonQuerySchema = z.object({ expectedRevision: z.coerce.number().int().positive(), observationId: z.string().min(1).max(4000).optional(),
  limit: z.coerce.number().int().min(1).max(25).default(10), afterSubjectId: z.string().uuid().optional(), afterObservationId: z.string().min(1).max(4000).optional(),
  generationSha256: z.string().regex(/^[a-f0-9]{64}$/).optional() }).strict().superRefine((value, ctx) => {
  const count = [value.afterSubjectId, value.afterObservationId, value.generationSha256].filter((item) => item !== undefined).length;
  if (count !== 0 && count !== 3) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Comparison continuation requires both item locators and their evidence generation" });
});
export interface ComparedSource {
  documentId: string; originalFilename: string; sourceWorkId: string; editionAssertionId: string; editionLabel: string;
  date: { precision: string; value: string } | null;
}
export interface ObservationComparisonEvidence {
  subjectId: string; revision: number; approvalState: "current_approved" | "draft" | "returned" | "stale";
  stampId: string | null; reviewIssues: string[]; observation: ComparedPlaceObservation; source: ComparedSource;
  legendDefinition: ComparedLegendSymbol | null;
}
export interface ObservationComparisonRow {
  evidence: ObservationComparisonEvidence;
  comparison: Omit<PlaceObservationComparison, "comparisonKey"> & { groupKey: string | null; independentSource: boolean };
}
export interface PlaceComparisonPage {
  schemaVersion: "rockingest-place-comparisons.v1";
  reference: ObservationComparisonEvidence; rows: ObservationComparisonRow[]; issues: string[]; generationSha256: string;
  nextCursor: { afterSubjectId: string; afterObservationId: string; generationSha256: string } | null;
  truncated: boolean; limit: number;
}
const MAX_BYTES = 4 * 1024 * 1024;
const bytes = (value: unknown) => Buffer.byteLength(JSON.stringify(value), "utf8");
function approval(subject: ReviewSubject): ObservationComparisonEvidence["approvalState"] {
  if (subject.stale) return "stale";
  if (!subject.stamp || subject.stamp.revision !== subject.revision || subject.stamp.dependencySha256 !== subject.dependencySha256) return "draft";
  if (subject.stamp.decision === "return") return "returned";
  return subject.publicationIssues.length ? "draft" : "current_approved";
}
function independent(left: ComparedSource, right: ComparedSource): boolean {
  return left.documentId !== right.documentId && (left.sourceWorkId !== right.sourceWorkId ||
    normalizedValue(left.editionLabel) !== normalizedValue(right.editionLabel));
}

/** Read-only review aid. Values never resolve themselves or become canonical facts. */
export async function compareSubjectPlaceObservations(client: EvidenceClient, subjectId: string, rawQuery: unknown): Promise<PlaceComparisonPage> {
  const input = PlaceComparisonQuerySchema.parse(rawQuery); const generationSha256 = await sourceReviewGeneration(client);
  if (input.generationSha256 && input.generationSha256 !== generationSha256) throw new EvidenceReviewError(409, "comparison_generation_changed", "Source review evidence changed; restart the comparison");
  const subjectCache = new Map<string, ReviewSubject>(); const editionCache = new Map<string, ComparedSource>();
  const subject = async (id: string) => {
    let value = subjectCache.get(id); if (!value) { value = await loadSubject(client, id); subjectCache.set(id, value); }
    return value;
  };
  const evidence = async (review: ReviewSubject, observation: ComparedPlaceObservation): Promise<ObservationComparisonEvidence> => {
    let source = editionCache.get(observation.provenance.editionAssertionId);
    if (!source) {
      const row = evidenceRow((await client.query(`SELECT d.id,d.original_filename,a.id AS edition_id,a.source_work_id,a.edition_label,a.date_precision,a.date_value
        FROM source_edition_assertions a JOIN source_documents d ON d.id=a.source_document_id WHERE a.id=$1`, [observation.provenance.editionAssertionId])).rows);
      source = { documentId: String(row.id), originalFilename: String(row.original_filename), sourceWorkId: String(row.source_work_id),
        editionAssertionId: String(row.edition_id), editionLabel: String(row.edition_label), date: row.date_precision ? { precision: String(row.date_precision), value: String(row.date_value) } : null };
      editionCache.set(observation.provenance.editionAssertionId, source);
    }
    let legendDefinition: ComparedLegendSymbol | null = null;
    if (observation.legend) {
      const row = evidenceRow((await client.query("SELECT payload_json FROM review_subject_revisions WHERE subject_id=$1 AND revision=$2", [observation.legend.subjectId, observation.legend.revision])).rows);
      legendDefinition = LegendPayloadSchema.parse(row.payload_json).symbols.find((symbol) => symbol.id === observation.legend!.symbolId) ?? null;
    }
    return { subjectId: review.subjectId, revision: review.revision, approvalState: approval(review), stampId: review.stamp?.id ?? null,
      reviewIssues: [...review.staleReasons, ...review.publicationIssues], observation, source, legendDefinition };
  };
  const baseline = await subject(subjectId); requireRevision(baseline.revision, input.expectedRevision);
  if (baseline.subjectKind !== "place_observation") throw new EvidenceReviewError(400, "place_observation_required", "Choose a place observation for source comparison");
  const items = PlaceObservationPayloadSchema.parse(baseline.payload).observations;
  const selected = input.observationId ? items.find((item) => item.id === input.observationId) : items.length === 1 ? items[0] : undefined;
  if (!selected) throw new EvidenceReviewError(400, "observation_selection_required", "Select one exact observation from this subject revision");
  const reference = await evidence(baseline, selected);
  const result: PlaceComparisonPage = { schemaVersion: "rockingest-place-comparisons.v1", reference, rows: [], issues: [], generationSha256, nextCursor: null, truncated: false, limit: input.limit };
  let usedBytes = bytes(result) + 8192;
  if (usedBytes > MAX_BYTES) throw new EvidenceReviewError(413, "comparison_evidence_limit", "This source observation exceeds the comparison response bound; inspect its complete subject directly");
  if (!selected.target) result.issues.push("reviewed_target_required");
  else {
    const candidates = (await client.query(`WITH heads AS(SELECT DISTINCT ON(r.subject_id) r.subject_id,r.revision,r.payload_json FROM review_subject_revisions r
      JOIN review_subjects s ON s.id=r.subject_id WHERE s.subject_kind='place_observation' ORDER BY r.subject_id,r.revision DESC)
      SELECT h.subject_id,h.revision,observation->>'id' AS observation_id FROM heads h
      CROSS JOIN LATERAL jsonb_array_elements(h.payload_json->'observations') observation
      WHERE observation#>>'{target,clusterId}'=$1 AND observation->>'kind'=$2 AND (h.subject_id<>$3::uuid OR observation->>'id'<>$4)
        AND($5::uuid IS NULL OR h.subject_id>$5 OR(h.subject_id=$5 AND(observation->>'id') COLLATE "C">$6))
      ORDER BY h.subject_id,(observation->>'id') COLLATE "C" LIMIT $7`,
    [selected.target.clusterId, selected.kind, subjectId, selected.id, input.afterSubjectId ?? null, input.afterObservationId ?? null, input.limit + 1])).rows;
    let last: { subjectId: string; observationId: string } | undefined;
    for (const candidate of candidates.slice(0, input.limit)) {
      const compared = await subject(String(candidate.subject_id));
      if (compared.revision !== Number(candidate.revision)) throw new EvidenceReviewError(409, "comparison_generation_changed", "A compared subject changed; restart the comparison");
      const item = PlaceObservationPayloadSchema.parse(compared.payload).observations.find((entry) => entry.id === candidate.observation_id)!;
      const entry = await evidence(compared, item);
      const comparison = comparePlaceObservations(selected, item, { ...(reference.legendDefinition ? { leftLegend: reference.legendDefinition } : {}), ...(entry.legendDefinition ? { rightLegend: entry.legendDefinition } : {}) });
      const independentSource = independent(reference.source, entry.source);
      if (!independentSource) comparison.reasons.push(reference.source.documentId === entry.source.documentId ? "same_source_document" : "same_source_work_and_edition");
      if (baseline.stale || compared.stale) comparison.reasons.push("stale_review_dependencies");
      if (reference.approvalState === "returned" || entry.approvalState === "returned") comparison.reasons.push("returned_interpretation");
      const { comparisonKey, ...detail } = comparison;
      const row: ObservationComparisonRow = { evidence: entry, comparison: { ...detail, reasons: [...new Set(detail.reasons)],
        status: detail.reasons.length ? "not_comparable" : detail.status, groupKey: !detail.reasons.length && comparisonKey ? evidenceHash(comparisonKey) : null, independentSource } };
      const size = bytes(row) + 2;
      if (usedBytes + size > MAX_BYTES) {
        if (!last) throw new EvidenceReviewError(413, "comparison_evidence_limit", "This comparison pair exceeds the response bound; inspect both complete subjects directly");
        result.issues.push("comparison_page_byte_limit"); result.truncated = true; break;
      }
      result.rows.push(row); usedBytes += size; last = { subjectId: compared.subjectId, observationId: item.id };
    }
    result.truncated ||= candidates.length > result.rows.length;
    if (result.truncated && last) result.nextCursor = { afterSubjectId: last.subjectId, afterObservationId: last.observationId, generationSha256 };
  }
  if (generationSha256 !== await sourceReviewGeneration(client)) throw new EvidenceReviewError(409, "comparison_generation_changed", "Source review evidence changed while comparing observations");
  return result;
}
