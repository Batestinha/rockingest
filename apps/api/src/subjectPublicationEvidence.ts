import { z } from "zod";
import { ClusterPayloadSchema, SourceAssetReviewPayloadSchema, type ReviewSubject } from "@topomare/rockingest-core";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { EvidenceReviewError, type EvidenceClient } from "./evidenceReviewStore.js";
import { loadStampedReconciliation } from "./reconciliationService.js";
import type { SubjectPublicationRequest } from "./subjectPublicationProjection.js";

export const publicationEvidenceByteLimit = 16 * 1024 * 1024;
export function requirePublicationEvidenceBytes(bytes: number): void {
  if (bytes > publicationEvidenceByteLimit) throw new EvidenceReviewError(409, "publication_evidence_bound", "Narrow the reviewed evidence before publication; a complete seal must fit within 16 MiB");
}
function missing(): never { throw new EvidenceReviewError(409, "sealed_publication_conflict", "Required contributing source evidence disappeared before sealing"); }
const uuid = z.string().uuid();
function ids(rows: Record<string, unknown>[], key: string): string[] {
  return [...new Set(rows.flatMap(row => uuid.safeParse(row[key]).success ? [String(row[key])] : []))].sort();
}
function referencedIds(value: unknown, key: string): string[] {
  const result = new Set<string>();
  const visit = (item: unknown): void => {
    if (Array.isArray(item)) { for (const child of item) visit(child); return; }
    if (!item || typeof item !== "object") return;
    for (const [name, child] of Object.entries(item)) {
      if (name === key && uuid.safeParse(child).success) result.add(String(child));
      else visit(child);
    }
  };
  visit(value); return [...result].sort();
}
const unique = (...values: string[][]) => [...new Set(values.flat())].sort();

/** Full internal evidence stays with Rockingest. Catalog receives only its strict projection and this seal's digest. */
export async function captureSubjectPublicationEvidence(client: EvidenceClient, subject: ReviewSubject, dependencies: ReviewSubject[], request: SubjectPublicationRequest, actorId: string) {
  const reviewed = [subject, ...dependencies];
  const evidence: Record<string, unknown> = { schemaVersion: "rockingest-subject-publication-evidence.v1", subject, dependencies, request, actorId };
  let remaining = publicationEvidenceByteLimit - Buffer.byteLength(canonicalJson(evidence));
  requirePublicationEvidenceBytes(publicationEvidenceByteLimit - remaining);
  // The database checks the complete result size before returning row bodies. A large artifact never crosses into the API merely to discover it is over budget.
  const rows = async (key: string, select: string, values: unknown[], requiredIds: string[] = []): Promise<Record<string, unknown>[]> => {
    const budgetParameter = `$${values.length + 1}`;
    const result = await client.query(`WITH selected AS MATERIALIZED (${select}), bounds AS (
      SELECT count(*) AS row_count,COALESCE(sum(octet_length(value::text)),0) AS byte_size FROM selected)
      SELECT b.row_count,b.byte_size,s.value FROM bounds b LEFT JOIN LATERAL (
        SELECT value FROM selected WHERE b.row_count<=10000 AND b.byte_size<=${budgetParameter}::bigint
      ) s ON true ORDER BY COALESCE(s.value->>'id',s.value->>'request_id'),s.value::text`, [...values, Math.max(0, remaining)]);
    const count = Number(result.rows[0]?.row_count ?? 0), byteSize = Number(result.rows[0]?.byte_size ?? 0);
    if (count > 10_000 || !Number.isSafeInteger(byteSize) || byteSize > remaining) requirePublicationEvidenceBytes(publicationEvidenceByteLimit + 1);
    const loaded = result.rows.flatMap(row => row.value === null || row.value === undefined ? [] : [z.record(z.unknown()).parse(row.value)]);
    if (loaded.length !== count || requiredIds.some(id => !loaded.some(row => row.id === id))) missing();
    evidence[key] = loaded;
    remaining -= byteSize + Buffer.byteLength(key) + loaded.length + 8;
    requirePublicationEvidenceBytes(publicationEvidenceByteLimit - remaining);
    return loaded;
  };
  const sourceIds = unique(...reviewed.map(item => item.sourceDocumentIds)), citationIds = unique(...reviewed.map(item => item.citationIds));
  if (sourceIds.length > 100 || citationIds.length > 10_000) throw new EvidenceReviewError(409, "publication_evidence_bound", "This publication exceeds the source or citation bound");
  await rows("sourceDocuments", "SELECT to_jsonb(d) AS value FROM source_documents d WHERE id=ANY($1::uuid[])", [sourceIds], sourceIds);
  const editions = await rows("editions", "SELECT to_jsonb(e) AS value FROM source_edition_assertions e WHERE source_document_id=ANY($1::uuid[])", [sourceIds]);
  const bibliography = await rows("bibliographyObservations", "SELECT to_jsonb(b) AS value FROM source_bibliography_observations b WHERE source_document_id=ANY($1::uuid[])", [sourceIds]);
  const workIds = ids(editions, "source_work_id");
  await rows("works", "SELECT to_jsonb(w) AS value FROM source_works w WHERE id=ANY($1::uuid[])", [workIds], workIds);
  const clusters = reviewed.filter(item => item.subjectKind === "reconciliation");
  const memberSourceBindings = clusters.map(item => ({ subjectId: item.subjectId, subjectRevision: item.revision,
    candidateIds: ClusterPayloadSchema.parse(item.payload).memberCandidateIds }));
  const candidateIds = unique(...memberSourceBindings.map(item => item.candidateIds));
  const candidates = await rows("candidates", "SELECT to_jsonb(c) AS value FROM candidate_entities c WHERE id=ANY($1::uuid[])", [candidateIds], candidateIds);
  const memberSources = new Map<string, Record<string, unknown>>();
  for (const cluster of clusters) {
    const sealed = await loadStampedReconciliation(client, cluster.subjectId, cluster.stamp!.id);
    for (const member of sealed.memberSources) memberSources.set(String(member.candidateId), member);
  }
  evidence.memberSources = [...memberSources.values()].sort((a, b) => String(a.candidateId).localeCompare(String(b.candidateId)));
  evidence.memberSourceBindings = memberSourceBindings;
  remaining -= Buffer.byteLength(canonicalJson({ memberSources: evidence.memberSources, memberSourceBindings }));
  requirePublicationEvidenceBytes(publicationEvidenceByteLimit - remaining);
  const policyIds = unique(...clusters.map(item => ClusterPayloadSchema.parse(item.payload).resolutions.flatMap(resolution => resolution.policyVersionIds)));
  await rows("policies", "SELECT to_jsonb(p) AS value FROM source_priority_policy_versions p WHERE id=ANY($1::uuid[])", [policyIds], policyIds);
  const fullCitationIds = unique(citationIds, ...[...editions, ...bibliography].map(row => Array.isArray(row.citation_ids) ? row.citation_ids.map(String) : []),
    ...[...memberSources.values()].map(row => Array.isArray(row.citationIds) ? row.citationIds.map(String) : []));
  if (fullCitationIds.length > 10_000) throw new EvidenceReviewError(409, "publication_evidence_bound", "Contributing evidence exceeds the citation bound");
  const citations = await rows("citations", "SELECT to_jsonb(c) AS value FROM evidence_citations c WHERE id=ANY($1::text[])", [fullCitationIds], fullCitationIds);
  const assetIds = unique(reviewed.filter(item => item.subjectKind === "topo_asset").map(item => SourceAssetReviewPayloadSchema.parse(item.payload).assetId), referencedIds(reviewed, "assetId"));
  await rows("assets", "SELECT to_jsonb(a) AS value FROM source_assets a WHERE id=ANY($1::uuid[])", [assetIds], assetIds);
  const assetEvidence = await rows("assetEvidence", "SELECT to_jsonb(e) AS value FROM source_asset_evidence e WHERE source_asset_id=ANY($1::uuid[])", [assetIds]);
  await rows("pixelAttestations", "SELECT to_jsonb(a) AS value FROM source_asset_pixel_attestations a WHERE source_asset_id=ANY($1::uuid[])", [assetIds]);
  await rows("cropRequests", "SELECT to_jsonb(c) AS value FROM source_asset_crop_requests c WHERE source_asset_id=ANY($1::uuid[])", [assetIds]);
  const observationIds = referencedIds(reviewed, "coordinateObservationId");
  const interpretationItems = await rows("interpretationItems", `SELECT to_jsonb(i) AS value FROM place_evidence_items i WHERE i.id=ANY($1::uuid[]) OR EXISTS (
    SELECT 1 FROM place_interpretation_revision_items b JOIN jsonb_to_recordset($2::jsonb) AS r(subject_id uuid,revision integer)
      ON r.subject_id=b.subject_id AND r.revision=b.revision WHERE b.item_id=i.id)`,
  [observationIds, JSON.stringify(reviewed.map(item => ({ subject_id: item.subjectId, revision: item.revision })))], observationIds);
  const pageIds = unique(ids(candidates, "source_page_id"), ids(assetEvidence, "source_page_id"), ids(citations, "source_page_id"), ids(interpretationItems, "source_page_id"), referencedIds(reviewed, "sourcePageId"));
  const pages = await rows("sourcePages", "SELECT to_jsonb(p) AS value FROM source_pages p WHERE id=ANY($1::uuid[])", [pageIds], pageIds);
  const runIds = unique(ids(candidates, "ingestion_run_id"), ids(assetEvidence, "ingestion_run_id"), ids(pages, "ingestion_run_id"));
  const wholeRunIds = ids(candidates.filter(item => item.source_page_id === null), "ingestion_run_id");
  const scope = "a.ingestion_run_id=ANY($2::uuid[]) AND (a.source_page_id IS NULL OR a.source_page_id=ANY($3::uuid[]) OR a.ingestion_run_id=ANY($4::uuid[]))";
  const artifactIds = unique(ids(citations, "extraction_artifact_id"), ids(bibliography, "extraction_artifact_id"), ids(interpretationItems, "extraction_artifact_id"), referencedIds(reviewed, "extractionArtifactId"), referencedIds(reviewed, "computationArtifactId"));
  const artifacts = await rows("extractionArtifacts", `SELECT to_jsonb(a) AS value FROM extraction_artifacts a WHERE a.id=ANY($1::uuid[]) OR (${scope})`, [artifactIds, runIds, pageIds, wholeRunIds], artifactIds);
  if ((await client.query("SELECT to_regclass('public.qr_capture_requests') AS relation")).rows[0]?.relation) {
    const qrRequests = await rows("qrCaptureRequests", "SELECT to_jsonb(q) AS value FROM qr_capture_requests q WHERE qr_artifact_id=ANY($1::uuid[]) OR result_artifact_id=ANY($1::uuid[])", [ids(artifacts, "id")]);
    await rows("qrCaptureAttempts", "SELECT to_jsonb(a) AS value FROM qr_capture_attempts a WHERE request_id=ANY($1::uuid[])", [ids(qrRequests, "id")]);
  }
  const runtimeIds = referencedIds(reviewed, "runtimeReviewId");
  const runtimeReviews = await rows("runtimeReviews", `SELECT to_jsonb(a) AS value FROM llm_runtime_reviews a WHERE a.id=ANY($1::uuid[]) OR (${scope})`, [runtimeIds, runIds, pageIds, wholeRunIds], runtimeIds);
  await rows("runtimeFindings", "SELECT to_jsonb(f) AS value FROM llm_runtime_review_findings f WHERE review_id=ANY($1::uuid[]) OR created_candidate_id=ANY($2::uuid[])", [ids(runtimeReviews, "id"), candidateIds]);
  await rows("ocrAdjudications", `SELECT to_jsonb(a) AS value FROM ocr_adjudications a WHERE a.runtime_review_id=ANY($1::uuid[]) OR (${scope})`, [ids(runtimeReviews, "id"), runIds, pageIds, wholeRunIds]);
  await rows("computationJobs", "SELECT to_jsonb(j) AS value FROM evidence_computation_jobs j WHERE artifact_id=ANY($1::uuid[])", [ids(artifacts, "id")]);
  const allRunIds = unique(runIds, ids(artifacts, "ingestion_run_id"), ids(runtimeReviews, "ingestion_run_id"));
  await rows("ingestionRuns", "SELECT to_jsonb(r) AS value FROM ingestion_runs r WHERE id=ANY($1::uuid[])", [allRunIds], allRunIds);
  requirePublicationEvidenceBytes(Buffer.byteLength(canonicalJson(evidence)));
  return { evidence, memberSources: [...memberSources.values()] };
}
