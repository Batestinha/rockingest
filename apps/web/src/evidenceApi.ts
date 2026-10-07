import { z } from "zod";
import { ClusterPayloadSchema, IdentityContextSchema, ReviewDependencySchema, ReviewSubjectKindSchema } from "@topomare/rockingest-core";
import { mutationJson, requestJson } from "./api.js";

export const EVIDENCE_API = "/api/workspace/v1";
const Id = z.string().uuid();
const DateValue = z.string().datetime({ offset: true });
const RecordValue = z.record(z.unknown());
export const ReviewSubjectDtoSchema = z.object({
  subjectId: Id, subjectKind: ReviewSubjectKindSchema, revision: z.number().int().positive(), payload: RecordValue,
  dependencies: z.array(ReviewDependencySchema), sourceDocumentIds: z.array(Id), citationIds: z.array(z.string()),
  dependencySha256: z.string().regex(/^[a-f0-9]{64}$/u), stale: z.boolean(), staleReasons: z.array(z.string()),
  publicationIssues: z.array(z.string()), createdAt: DateValue,
  stamp: z.object({ id: Id, reviewerId: Id, revision: z.number().int().positive(), dependencySha256: z.string(),
    decision: z.enum(["approve", "return"]), safetyAcknowledged: z.boolean(), reason: z.string(), citationIds: z.array(z.string()), createdAt: DateValue }).strict().nullable()
}).strict();
export type ReviewSubjectDto = z.infer<typeof ReviewSubjectDtoSchema>;
const SubjectSummarySchema = ReviewSubjectDtoSchema.pick({ subjectId: true, subjectKind: true, revision: true,
  sourceDocumentIds: true, citationIds: true, dependencySha256: true, createdAt: true }).extend({ summary: RecordValue });
export type SubjectSummary = z.infer<typeof SubjectSummarySchema>;
const AssetSchema = z.object({ id: Id, assetType: z.string(), mimeType: z.string(), evidenceId: Id,
  sourceDocumentId: Id, sourcePageId: Id.nullable(), sha256: z.string(), byteSize: z.number(), width: z.number(), height: z.number(),
  orientationDegrees: z.number(), sourceToCrop: z.array(z.number()), sourceLocator: RecordValue, createdAt: DateValue }).strict();
export type SourceAsset = z.infer<typeof AssetSchema>;
export const ClusterMemberSchema = z.object({
  id: Id, sourceDocumentId: Id, name: z.string(), entityType: z.string(), citationIds: z.array(z.string()),
  payload: RecordValue, sourcePageId: Id.nullable(), identity: IdentityContextSchema, identityRevision: z.number().int().nonnegative(),
  sourceWorkId: Id.nullable(), editionAssertionId: Id.nullable(), confirmedDate: z.object({ precision: z.enum(["year", "month", "day"]), value: z.string() }).nullable()
}).passthrough();
export const ClusterDetailSchema = ReviewSubjectDtoSchema.extend({
  payload: ClusterPayloadSchema, members: z.array(ClusterMemberSchema), citations: z.array(z.object({ id: z.string(), citation: RecordValue })),
  lineage: z.array(RecordValue), protectedHistory: z.boolean()
}).strict();
export type ClusterDetail = z.infer<typeof ClusterDetailSchema>;
const ClusterSummarySchema = z.object({
  subjectId: Id, subjectKind: z.literal("reconciliation"), entityType: z.string(), revision: z.number().int().positive(),
  state: z.enum(["active", "merged"]), selectedValues: RecordValue,
  identityReviewRequired: z.union([z.boolean(), z.enum(["true", "false"])]).transform((value) => value === true || value === "true"),
  sourceDocumentIds: z.array(Id), createdAt: DateValue, stampId: Id.nullable()
}).strict();
export type ClusterSummary = z.infer<typeof ClusterSummarySchema>;
const Page = { limit: z.number().int(), offset: z.number().int() };
const MatchSummarySchema = z.object({ matchId: Id, leftCandidateId: Id, rightCandidateId: Id, status: z.string(), basis: z.string(), detail: RecordValue, createdAt: DateValue }).passthrough();
const MatchDetailSchema = z.object({ matchId: Id, status: z.string(), basis: z.string(), detail: RecordValue,
  candidates: z.array(ClusterMemberSchema), citations: z.array(z.object({ id: z.string(), citation: RecordValue }).strict()),
  clusters: z.array(z.object({ clusterId: Id, revision: z.number().int().positive(), protectedHistory: z.boolean(), candidateIds: z.array(Id) }).strict()),
  recordedIdentitySha256: z.string().optional(), currentIdentitySha256: z.string(), stale: z.boolean() }).strict();
const EvidenceItemSchema = z.object({ id: Id, kind: z.string(), payload: RecordValue, sourcePageId: Id.nullable(), extractionArtifactId: Id.nullable(), citationIds: z.array(z.string()),
  interpretations: z.array(z.object({ subjectId: Id, subjectKind: ReviewSubjectKindSchema, revision: z.number().int().positive(), disposition: z.enum(["accepted", "rejected", "unresolved"]) }).strict()),
  interpretationsTruncated: z.boolean(), coordinateInterpretation: z.object({ eligible: z.boolean(), issueCode: z.string().nullable() }).strict() }).strict();
const query = (input: Record<string, string | number | undefined>) => {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(input)) if (value !== undefined && value !== "") params.set(key, String(value));
  return params.toString();
};
export const evidenceApi = {
  documents: (offset = 0) => requestJson(`${EVIDENCE_API}/source-works/documents?${query({ limit: 100, offset })}`, z.object({ documents: z.array(z.object({ id: Id, originalFilename: z.string(), sha256: z.string(), sourceKind: z.string() }).passthrough()), ...Page }).passthrough()),
  candidates: (offset = 0, sourceDocumentId?: string) => requestJson(`${EVIDENCE_API}/candidates?${query({ limit: 200, offset, state: "pending", documentId: sourceDocumentId })}`, z.object({ candidates: z.array(z.object({ id: Id, entityType: z.string(), displayName: z.string().nullable(), sourceDocument: z.object({ id: Id, originalFilename: z.string() }).passthrough(), sourceCitations: z.array(z.unknown()) }).passthrough()), pagination: z.object({ limit: z.number(), offset: z.number(), total: z.number() }) }).passthrough()),
  createCluster: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/clusters`, ReviewSubjectDtoSchema, body),
  clusters: (input: { sourceDocumentId?: string; limit?: number; offset?: number } = {}) => requestJson(`${EVIDENCE_API}/reconciliation/clusters?${query({ limit: 50, offset: 0, ...input })}`, z.object({ clusters: z.array(ClusterSummarySchema), ...Page }).strict()),
  cluster: (id: string) => requestJson(`${EVIDENCE_API}/reconciliation/clusters/${id}`, ClusterDetailSchema),
  merge: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/merge`, z.object({ cluster: ReviewSubjectDtoSchema, predecessors: z.array(Id) }).passthrough(), body),
  split: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/clusters/${id}/split`, z.object({ survivorClusterId: Id, clusters: z.array(ReviewSubjectDtoSchema) }).strict(), body),
  clusterMutation: (id: string, action: "refresh" | "override", body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/clusters/${id}/${action}`, ReviewSubjectDtoSchema.passthrough(), body),
  match: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/match`, z.object({ matches: z.array(RecordValue), clusters: z.array(ReviewSubjectDtoSchema), sourceDocumentIds: z.array(Id) }).strict(), body),
  matches: (offset = 0, sourceDocumentId?: string) => requestJson(`${EVIDENCE_API}/reconciliation/matches?${query({ limit: 50, offset, sourceDocumentId })}`, z.object({ matches: z.array(MatchSummarySchema), ...Page }).strict()),
  matchDetail: (id: string) => requestJson(`${EVIDENCE_API}/reconciliation/matches/${id}`, MatchDetailSchema),
  reviewMatch: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/matches/${id}/review`, z.object({ matchId: Id, decision: z.enum(["same", "distinct"]), requiredAction: z.enum(["merge", "split", "create_cluster"]).nullable(), clusters: z.array(ReviewSubjectDtoSchema) }).strict(), body),
  candidateIdentity: (id: string) => requestJson(`${EVIDENCE_API}/reconciliation/candidates/${id}/identity`, z.object({ candidate: ClusterMemberSchema, citations: z.array(RecordValue) }).strict()),
  updateIdentity: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/candidates/${id}/identity`, RecordValue, body),
  reconciliationRuns: (offset = 0) => requestJson(`${EVIDENCE_API}/reconciliation/runs?${query({ limit: 50, offset })}`, z.object({ runs: z.array(RecordValue), indexing: z.object({ currentSources: z.number(), readySources: z.number() }).strict(), ...Page }).strict()),
  backfill: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/reconciliation/backfill`, z.object({ clusters: z.array(ReviewSubjectDtoSchema), nextAfterCandidateId: Id.nullable() }).strict(), body),
  subjects: (input: { kind?: string; sourceDocumentId?: string; limit?: number; offset?: number } = {}) => requestJson(`${EVIDENCE_API}/evidence/subjects?${query({ limit: input.limit ?? 50, offset: input.offset ?? 0, subjectKind: input.kind, sourceDocumentId: input.sourceDocumentId })}`, z.object({ subjects: z.array(SubjectSummarySchema), ...Page }).strict()),
  subject: (id: string) => requestJson(`${EVIDENCE_API}/evidence/subjects/${id}`, ReviewSubjectDtoSchema.extend({ citations: z.array(z.object({ id: z.string(), citation: RecordValue })) }).strict()),
  revise: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${id}/revisions`, ReviewSubjectDtoSchema, body),
  stamp: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${id}/stamps`, ReviewSubjectDtoSchema, body),
  create: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/subjects`, ReviewSubjectDtoSchema, body),
  history: (id: string) => requestJson(`${EVIDENCE_API}/evidence/subjects/${id}/history`, RecordValue),
  assets: (sourceDocumentId: string, offset = 0) => requestJson(`${EVIDENCE_API}/evidence/assets?${query({ sourceDocumentId, limit: 50, offset })}`, z.object({ assets: z.array(AssetSchema), ...Page }).strict()),
  attestAsset: (id: string) => mutationJson("POST", `${EVIDENCE_API}/evidence/assets/${id}/attest`, RecordValue, {}),
  sourcePages: (sourceDocumentId: string, offset = 0) => requestJson(`${EVIDENCE_API}/evidence/source-pages?${query({ sourceDocumentId, limit: 50, offset })}`, z.object({ pages: z.array(z.object({ id: Id, pageNumber: z.number().int(), width: z.number().nullable(), height: z.number().nullable(), ingestionRunId: Id }).strict()), ...Page }).strict()),
  crop: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/source-pages/${id}/crops`, RecordValue, body),
  artifacts: (sourceDocumentId: string, offset = 0) => requestJson(`${EVIDENCE_API}/evidence/artifacts?${query({ sourceDocumentId, limit: 50, offset })}`, z.object({ artifacts: z.array(z.object({ id: Id, artifactType: z.string(), sourcePageId: Id.nullable(), extractorName: z.string(), extractorVersion: z.string().nullable(), createdAt: DateValue }).passthrough()), ...Page }).strict()),
  artifact: (id: string) => requestJson(`${EVIDENCE_API}/evidence/artifacts/${id}`, RecordValue),
  importArtifact: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/artifacts/${id}/import`, z.object({ subject: ReviewSubjectDtoSchema.nullable(), subjects: z.array(ReviewSubjectDtoSchema), itemIds: z.array(Id), citationIds: z.array(z.string()), issues: z.array(z.string()) }).strict(), body),
  items: (sourceDocumentId: string, offset = 0) => requestJson(`${EVIDENCE_API}/evidence/items?${query({ sourceDocumentId, limit: 50, offset })}`, z.object({ items: z.array(EvidenceItemSchema), ...Page }).strict()),
  interpretCoordinate: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/items/${id}/coordinate-interpretation`, ReviewSubjectDtoSchema, body),
  dismissItem: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/items/${id}/dismiss`, ReviewSubjectDtoSchema, body),
  geographicFeatures: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${id}/geographic-features`, z.object({ subjects: z.array(ReviewSubjectDtoSchema), issues: z.array(z.object({ featureId: z.string(), code: z.string(), message: z.string() }).strict()), mapSubjectId: Id, mapRevision: z.number(), mapStampId: Id }).strict(), body),
  georeference: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${id}/georeference-jobs`, RecordValue, body),
  georeferenceJobs: (id: string) => requestJson(`${EVIDENCE_API}/evidence/subjects/${id}/georeference-jobs`, z.object({ jobs: z.array(z.object({ id: Id, expectedRevision: z.number(), request: RecordValue, state: z.string(), errorCode: z.string().nullable(), artifactId: Id.nullable(), attemptCount: z.number(), createdAt: DateValue, completedAt: DateValue.nullable() }).strict()), ...Page }).strict()),
  importGeoreference: (id: string, jobId: string, expectedRevision: number) => mutationJson("POST", `${EVIDENCE_API}/evidence/subjects/${id}/georeference-jobs/${jobId}/import`, ReviewSubjectDtoSchema, { requestId: crypto.randomUUID(), expectedRevision }),
  sourceWorks: (offset = 0) => requestJson(`${EVIDENCE_API}/source-works?${query({ limit: 100, offset })}`, z.object({ sourceWorks: z.array(z.object({ id: Id, title: z.string(), publisher: z.string().nullable(), authors: z.array(z.string()), createdAt: DateValue }).strict()), ...Page }).strict()),
  createWork: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/source-works`, RecordValue, body),
  editions: (id: string) => requestJson(`${EVIDENCE_API}/source-works/documents/${id}`, z.object({ document: RecordValue, assertions: z.array(RecordValue), observations: z.array(RecordValue), citations: z.array(z.object({ id: z.string(), citation: RecordValue })) }).strict()),
  confirmEdition: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/source-works/documents/${id}/editions`, RecordValue, body),
  citation: (id: string, body: unknown) => mutationJson("POST", `${EVIDENCE_API}/source-works/documents/${id}/citations`, z.object({ citationId: z.string() }).strict(), body),
  policies: (offset = 0) => requestJson(`${EVIDENCE_API}/priority-policies?${query({ limit: 100, offset })}`, z.object({ policies: z.array(RecordValue), ...Page }).strict()),
  policy: (body: unknown) => mutationJson("POST", `${EVIDENCE_API}/priority-policies`, RecordValue, body)
};

export function evidenceLabel(subject: { payload?: Record<string, unknown>; summary?: Record<string, unknown>; selectedValues?: Record<string, unknown>; subjectKind?: string; subjectId: string }): string {
  const values = subject.selectedValues ?? (subject.payload?.selectedValues as Record<string, unknown> | undefined) ?? (subject.summary?.selectedValues as Record<string, unknown> | undefined) ?? subject.payload ?? subject.summary ?? {};
  return String(values.name ?? values.title ?? values.label ?? subject.subjectKind?.replaceAll("_", " ") ?? "Evidence");
}
export function displayEvidenceValue(value: unknown): string {
  return value === undefined || value === null ? "Unknown" : typeof value === "object" ? JSON.stringify(value) : String(value);
}
