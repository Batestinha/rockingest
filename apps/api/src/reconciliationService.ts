import { randomUUID } from "node:crypto";
import { z } from "zod";
import {
  CandidateIdentityUpdateSchema, ClusterCreateSchema, ClusterMergeSchema, ClusterMutationSchema, ClusterPayloadSchema,
  ClusterSplitSchema, EditionAssertionSchema, FieldOverrideSchema, IdentityContextSchema, MatchBatchSchema, MatchDecisionReviewSchema, PriorityPolicySchema,
  SourceWorkCreateSchema, compatibleHierarchy, isSafetySensitive, matchCandidates, resolveField, splitMembership,
  type ActivePriorityPolicy, type ClusterPayload, type FieldObservation, type IdentityCandidate, type IdentityContext,
  type ReviewSubject, type IdentityMatch
} from "@topomare/rockingest-core";
import {
  EvidenceReviewError, assertEvidenceCitations, evidenceDate, evidenceHash, evidenceOperation, evidenceRow, registerEvidenceCitation,
  requireRevision, type EvidenceClient, type EvidencePool
} from "./evidenceReviewStore.js";
import { appendSubjectRevision, assertCurrentSubjectStamp, createSubject, loadSubject } from "./reviewSubjectService.js";
import type { WorkspaceActor } from "./workspaceAuthorization.js";

interface CandidateRecord extends IdentityCandidate {
  identityRevision: number;
  citations: Array<{ id: string; citation: Record<string, unknown> }>;
  sourcePageId: string | null; ingestionRunId: string; payload: Record<string, unknown>;
  citationIds: string[]; sourceWorkId: string | null; editionAssertionId: string | null;
  confirmedDate: FieldObservation["confirmedDate"]; sourceSha256: string; sourceKind: string; capturedAt: string;
}
const RefreshSchema = ClusterMutationSchema;
const BackfillSchema = z.object({ requestId: z.string().uuid(), limit: z.number().int().min(1).max(100).default(50), afterCandidateId: z.string().uuid().optional(),
  sourceDocumentIds: z.array(z.string().uuid()).min(1).max(100).optional() }).strict();
function asRecord(value: unknown): Record<string, unknown> { return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {}; }
function fieldValue(value: unknown): unknown { return value && typeof value === "object" && !Array.isArray(value) && "value" in value ? (value as { value: unknown }).value : value; }
function textField(payload: Record<string, unknown>, field: string): string | undefined {
  const value = fieldValue(payload[field]); return typeof value === "string" && value.trim() ? value.trim() : undefined;
}
function inferredIdentity(payload: Record<string, unknown>, entityType: string, citationIds: string[]): IdentityContext {
  const declared = IdentityContextSchema.safeParse(payload.sourceIdentity ?? payload.identityContext);
  if (declared.success) return { ...declared.data, citationIds };
  const hierarchy: IdentityContext["hierarchy"] = [];
  for (const [field, kind] of [["areaName", "area"], ["cragName", "crag"], ["sectorName", "sector"], ["wallName", "wall"], ["routeName", "route"]]) {
    const name = textField(payload, field!); if (name) hierarchy.push({ kind: kind!, name });
  }
  const sourceLabel = textField(payload, "sourceLabel");
  const topic = textField(payload, "topic") ?? (isSafetySensitive(entityType) ? textField(payload, "targetName") : undefined);
  const safetyText = isSafetySensitive(entityType) ? textField(payload, "note") ?? textField(payload, "description") : undefined;
  return { hierarchy, hierarchyCertain: entityType === "area" || hierarchy.length > 0, citationIds,
    ...(sourceLabel ? { sourceLabel } : {}), ...(topic ? { topic } : {}), ...(safetyText ? { safetyText } : {}) };
}

async function candidates(client: EvidenceClient, ids: readonly string[], recordCitations = false): Promise<CandidateRecord[]> {
  const rows = (await client.query(`SELECT c.*,d.sha256,d.source_kind,d.captured_at,
    i.identity_json,i.revision AS identity_revision,a.id AS edition_assertion_id,a.source_work_id,a.date_value,a.date_precision
    FROM candidate_entities c JOIN source_documents d ON d.id=c.source_document_id
    LEFT JOIN LATERAL (SELECT identity_json,revision FROM candidate_identity_contexts WHERE candidate_id=c.id ORDER BY revision DESC LIMIT 1) i ON true
    LEFT JOIN LATERAL (SELECT * FROM source_edition_assertions WHERE source_document_id=c.source_document_id ORDER BY revision DESC LIMIT 1) a ON true
    WHERE c.id=ANY($1::uuid[]) ORDER BY c.created_at,c.id`, [[...new Set(ids)]])).rows;
  if (rows.length !== new Set(ids).size) throw new EvidenceReviewError(404, "candidate_not_found", "One or more candidates do not exist");
  const records: CandidateRecord[] = [];
  for (const row of rows) {
    const raw = asRecord(row.raw_payload);
    const normalized = asRecord(row.normalized_payload);
    const payload = { ...raw, ...normalized };
    const citationIds: string[] = [];
    const sourceCitations: CandidateRecord["citations"] = [];
    for (const citation of (row.source_citations as unknown[]).length ? row.source_citations as unknown[] : [{}]) {
      const citationValue = { ...asRecord(citation), candidateId: String(row.id), sourceDocumentId: String(row.source_document_id),
        ...(row.source_page_id ? { sourcePageId: String(row.source_page_id) } : {}) };
      const citationId = recordCitations ? await registerEvidenceCitation(client, { sourceDocumentId: String(row.source_document_id), sourcePageId: row.source_page_id ? String(row.source_page_id) : null,
        citation: citationValue }) : `citation:${evidenceHash(citationValue)}`;
      citationIds.push(citationId); sourceCitations.push({ id: citationId, citation: citationValue });
    }
    const identity = row.identity_json ? IdentityContextSchema.parse(row.identity_json) : inferredIdentity(payload, String(row.entity_type), citationIds);
    records.push({ id: String(row.id), sourceDocumentId: String(row.source_document_id), sourcePageId: row.source_page_id ? String(row.source_page_id) : null,
      ingestionRunId: String(row.ingestion_run_id), entityType: String(row.entity_type), name: textField(payload, "name") ?? textField(payload, "title") ?? String(row.display_name ?? ""),
      payload, citationIds, citations: sourceCitations, identity, identityRevision: Number(row.identity_revision ?? 0), sourceWorkId: row.source_work_id ? String(row.source_work_id) : null,
      editionAssertionId: row.edition_assertion_id ? String(row.edition_assertion_id) : null,
      confirmedDate: row.date_precision ? { precision: row.date_precision as "year" | "month" | "day", value: String(row.date_value) } : null,
      sourceSha256: String(row.sha256), sourceKind: String(row.source_kind), capturedAt: evidenceDate(row.captured_at) });
  }
  return records;
}
async function activePolicies(client: EvidenceClient): Promise<ActivePriorityPolicy[]> {
  return (await client.query(`SELECT * FROM (SELECT DISTINCT ON(policy_id) * FROM source_priority_policy_versions
    ORDER BY policy_id,version DESC) p WHERE active ORDER BY policy_id`)).rows.map((row) => ({ id: String(row.id), policyId: String(row.policy_id),
    version: Number(row.version), locationPath: row.location_path as string[], entityType: row.entity_type ? String(row.entity_type) : null,
    field: row.field_name ? String(row.field_name) : null, sourceWorkIds: row.source_work_ids as string[] }));
}
async function observeFields(client: EvidenceClient, candidate: CandidateRecord): Promise<FieldObservation[]> {
  const observations: FieldObservation[] = [];
    const skip = new Set(["entityType", "sourceIdentity", "identityContext", "sourceLabel", "sourceContext", "textProvenance"]);
  for (const [field, raw] of Object.entries(candidate.payload)) {
    if (skip.has(field) || raw === undefined || raw === null) continue;
    const value = fieldValue(raw);
    if (value === undefined || value === null || value === "") continue;
    const record = asRecord(raw);
    const fieldCitations = [...candidate.citationIds];
    if (record.citation && typeof record.citation === "object") fieldCitations.push(await registerEvidenceCitation(client, {
      sourceDocumentId: candidate.sourceDocumentId, sourcePageId: candidate.sourcePageId,
      citation: { ...asRecord(record.citation), candidateId: candidate.id, field }
    }));
    const base = { candidateId: candidate.id, sourceDocumentId: candidate.sourceDocumentId, sourceWorkId: candidate.sourceWorkId,
      editionAssertionId: candidate.editionAssertionId, confirmedDate: candidate.confirmedDate, field, value,
      ...(record.normalizedValue !== undefined ? { normalizedValue: record.normalizedValue } : {}),
      mode: Array.isArray(value) && ["aliases", "facilities"].includes(field) ? "set" as const : "scalar" as const, citationIds: [...new Set(fieldCitations)].sort(),
      origin: asRecord(record.evidenceOrigin).origin === "codex_visual_transcription" ? "codex_visual_transcription" : typeof record.origin === "string" ? record.origin : "deterministic",
      sourceContext: { ingestionRunId: candidate.ingestionRunId, sourcePageId: candidate.sourcePageId,
        ...(asRecord(record.evidenceOrigin).origin === "codex_visual_transcription" ? { ...asRecord(record.evidenceOrigin) } : {}) } };
    const hash = evidenceHash(base);
    const prior = (await client.query("SELECT id FROM reconciliation_field_observations WHERE candidate_id=$1 AND field_name=$2 AND observation_sha256=$3", [candidate.id, field, hash])).rows[0];
    const id = prior ? String(prior.id) : randomUUID();
    const observation: FieldObservation = { id, ...base };
    if (!prior) await client.query(`INSERT INTO reconciliation_field_observations(id,candidate_id,field_name,observation_sha256,observation_json)
      VALUES($1,$2,$3,$4,$5::jsonb)`, [id, candidate.id, field, hash, JSON.stringify(observation)]);
    observations.push(observation);
  }
  return observations;
}
async function currentMembers(client: EvidenceClient, clusterId: string): Promise<string[]> {
  return (await client.query("SELECT candidate_id::text FROM current_reconciliation_memberships WHERE cluster_id=$1 ORDER BY candidate_id", [clusterId])).rows.map((row) => String(row.candidate_id));
}
async function protectedCluster(client: EvidenceClient, clusterId: string): Promise<boolean> {
  const legacy = (await client.query(`SELECT EXISTS(SELECT 1 FROM catalog_proposal_snapshots s JOIN reconciliation_membership_events m
    ON m.candidate_id=s.candidate_entity_id WHERE m.cluster_id=$1) AS protected`, [clusterId])).rows[0];
  if (legacy?.protected) return true;
  const table = (await client.query("SELECT to_regclass('catalog_subject_publication_snapshots') AS relation")).rows[0];
  if (table?.relation) return Boolean((await client.query("SELECT EXISTS(SELECT 1 FROM catalog_subject_publication_snapshots WHERE subject_id=$1) AS protected", [clusterId])).rows[0]?.protected);
  return false;
}

async function clusterPayload(client: EvidenceClient, clusterId: string, input: { identityReviewRequired: boolean; lineage?: ClusterPayload["lineage"] }): Promise<{ payload: ClusterPayload; citationIds: string[] }> {
  const members = await candidates(client, await currentMembers(client, clusterId), true);
  if (!members.length) throw new EvidenceReviewError(409, "empty_cluster", "An active cluster requires at least one member");
  const observations: FieldObservation[] = [];
  for (const member of members) observations.push(...await observeFields(client, member));
  const policies = await activePolicies(client);
  const fields = [...new Set(observations.map((observation) => observation.field))].sort();
  const first = members[0]!;
  const resolutions = fields.map((field) => resolveField(observations.filter((observation) => observation.field === field), {
    field, entityType: first.entityType, locationPath: first.identity.hierarchy.map((part) => part.name), policies
  }));
  const sourceDocumentIds = [...new Set(members.map((candidate) => candidate.sourceDocumentId))].sort();
  const citationIds = [...new Set([...members.flatMap((candidate) => candidate.citationIds), ...resolutions.flatMap((resolution) => resolution.citationIds)])].sort();
  const payload = ClusterPayloadSchema.parse({ schemaVersion: "rockingest-reconciliation.v1", entityType: first.entityType, state: "active",
    memberCandidateIds: members.map((member) => member.id), sourceDocumentIds, hierarchy: first.identity.hierarchy,
    identityReviewRequired: input.identityReviewRequired, resolutions,
    selectedValues: Object.fromEntries(resolutions.filter((resolution) => resolution.status === "resolved").map((resolution) => [resolution.field, resolution.value])),
    sourceCount: sourceDocumentIds.length, safetySensitive: isSafetySensitive(first.entityType), lineage: input.lineage ?? [] });
  return { payload, citationIds };
}
async function refreshCluster(client: EvidenceClient, clusterId: string, input: {
  expectedRevision: number; reason: string; actor?: WorkspaceActor; identityReviewRequired?: boolean; lineage?: ClusterPayload["lineage"]
}): Promise<ReviewSubject> {
  const prior = await loadSubject(client, clusterId);
  requireRevision(prior.revision, input.expectedRevision);
  const previous = ClusterPayloadSchema.parse(prior.payload);
  if (previous.state !== "active") throw new EvidenceReviewError(409, "cluster_merged", "A merged cluster cannot be edited; use its surviving identity");
  const built = await clusterPayload(client, clusterId, { identityReviewRequired: input.identityReviewRequired ?? previous.identityReviewRequired, lineage: input.lineage ?? previous.lineage });
  return appendSubjectRevision(client, clusterId, { expectedRevision: prior.revision, payload: built.payload, dependencies: [],
    sourceDocumentIds: built.payload.sourceDocumentIds, citationIds: built.citationIds, reason: input.reason, ...(input.actor ? { actor: input.actor } : {}) });
}
async function membership(client: EvidenceClient, clusterId: string, candidateId: string, event: "joined" | "left", operationId: string, reason: string, actor?: WorkspaceActor): Promise<void> {
  await client.query(`INSERT INTO reconciliation_membership_events(cluster_id,candidate_id,event_type,operation_id,reason,actor_topomare_user_id)
    VALUES($1,$2,$3,$4,$5,$6)`, [clusterId, candidateId, event, operationId, reason, actor?.topomareUserId ?? null]);
}
async function createCluster(client: EvidenceClient, input: {
  candidateIds: string[]; requestId: string; reason: string; confirmAmbiguousIdentity: boolean; actor?: WorkspaceActor;
  lineage?: ClusterPayload["lineage"]; identityReviewRequired?: boolean
}): Promise<ReviewSubject> {
  if (new Set(input.candidateIds).size !== input.candidateIds.length) throw new EvidenceReviewError(400, "duplicate_candidate", "Candidate membership must be unique");
  const records = await candidates(client, input.candidateIds, true);
  if (new Set(records.map((record) => record.entityType)).size !== 1) throw new EvidenceReviewError(400, "incompatible_entity_types", "A cluster cannot combine different entity types");
  const existing = (await client.query("SELECT candidate_id,cluster_id FROM current_reconciliation_memberships WHERE candidate_id=ANY($1::uuid[])", [input.candidateIds])).rows;
  if (existing.length) throw new EvidenceReviewError(409, "candidate_already_clustered", "Use merge or split to change existing membership");
  const ambiguous = records.length > 1 && !records.every((record) => compatibleHierarchy(records[0]!, record));
  const clusterId = randomUUID();
  await client.query("INSERT INTO review_subjects(id,subject_kind) VALUES($1,'reconciliation')", [clusterId]);
  await client.query("INSERT INTO reconciliation_clusters(id,entity_type) VALUES($1,$2)", [clusterId, records[0]!.entityType]);
  for (const candidate of records) await membership(client, clusterId, candidate.id, "joined", input.requestId, input.reason, input.actor);
  const built = await clusterPayload(client, clusterId, { identityReviewRequired: input.identityReviewRequired ?? (ambiguous && !input.confirmAmbiguousIdentity), ...(input.lineage ? { lineage: input.lineage } : {}) });
  return appendSubjectRevision(client, clusterId, { expectedRevision: 0, payload: built.payload, dependencies: [], sourceDocumentIds: built.payload.sourceDocumentIds,
    citationIds: built.citationIds, reason: input.reason, ...(input.actor ? { actor: input.actor } : {}) });
}

export async function loadStampedReconciliation(client: EvidenceClient, clusterId: string, stampId: string): Promise<ReviewSubject & { memberSources: Record<string, unknown>[] }> {
  const subject = await assertCurrentSubjectStamp(client, clusterId, stampId);
  if (subject.subjectKind !== "reconciliation") throw new EvidenceReviewError(400, "invalid_subject_kind", "Expected a reconciliation subject");
  const payload = ClusterPayloadSchema.parse(subject.payload);
  const members = await candidates(client, payload.memberCandidateIds);
  const memberSources = members.map((member) => ({ candidateId: member.id, sourceDocumentId: member.sourceDocumentId, sourcePageId: member.sourcePageId,
    ingestionRunId: member.ingestionRunId, sha256: member.sourceSha256, sourceKind: member.sourceKind, capturedAt: member.capturedAt,
    sourceWorkId: member.sourceWorkId, editionAssertionId: member.editionAssertionId, confirmedDate: member.confirmedDate,
    identity: member.identity, citationIds: member.citationIds, payload: member.payload }));
  return { ...subject, memberSources };
}

function identityFingerprint(left: CandidateRecord, right: CandidateRecord): string {
  return evidenceHash([left, right].sort((a, b) => a.id.localeCompare(b.id)).map((candidate) => ({ id: candidate.id, entityType: candidate.entityType, name: candidate.name, identity: candidate.identity })));
}

async function recordPartitionDecisions(client: EvidenceClient, groups: string[][], input: { requestId: string; reason: string; citationIds: string[] }, actor: WorkspaceActor): Promise<void> {
  const ids = groups.flat();
  const pairs = (await client.query(`SELECT DISTINCT ON(least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id)) *
    FROM reconciliation_match_decisions WHERE left_candidate_id=ANY($1::uuid[]) AND right_candidate_id=ANY($1::uuid[])
    ORDER BY least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id),sequence DESC LIMIT 5001`, [ids])).rows;
  if (pairs.length > 5000) throw new EvidenceReviewError(400, "identity_review_limit", "A single merge or split is bounded to 5000 prior identity decisions");
  if (!pairs.length) return;
  const records = new Map((await candidates(client, ids)).map((candidate) => [candidate.id, candidate]));
  for (const pair of pairs) {
    const left = records.get(String(pair.left_candidate_id))!; const right = records.get(String(pair.right_candidate_id))!;
    const same = groups.findIndex((group) => group.includes(left.id)) === groups.findIndex((group) => group.includes(right.id));
    await client.query(`INSERT INTO reconciliation_match_decisions(operation_id,left_candidate_id,right_candidate_id,status,basis,detail_json,actor_topomare_user_id)
      VALUES($1,$2,$3,$4,'human_membership_review',$5::jsonb,$6)`, [input.requestId, left.id, right.id, same ? "human_match" : "human_distinct",
      JSON.stringify({ identitySha256: identityFingerprint(left, right), reason: input.reason, citationIds: input.citationIds, reviewedMatchId: pair.id }), actor.topomareUserId]);
  }
}

async function applyMatchingGroups(client: EvidenceClient, records: CandidateRecord[], matches: IdentityMatch[], operationId: string, previousCandidateIds?: string[]): Promise<{ clusters: ReviewSubject[]; reviewNeeded: Record<string, unknown>[] }> {
  const rows = (await client.query(`SELECT m.candidate_id::text,m.cluster_id::text FROM current_reconciliation_memberships m JOIN candidate_entities c ON c.id=m.candidate_id
    WHERE c.source_document_id=ANY($1::uuid[]) AND ($2::uuid[] IS NULL OR c.id=ANY($2::uuid[])) ORDER BY c.id LIMIT 1001`,
  [[...new Set(records.map((record) => record.sourceDocumentId))], previousCandidateIds ? [...previousCandidateIds, ...records.map((record) => record.id)] : null])).rows;
  if (rows.length > 1000) throw new EvidenceReviewError(400, "matching_context_limit", "This identity context has more than 1000 prior memberships and requires narrower review");
  const membershipByCandidate = new Map(rows.map((row) => [String(row.candidate_id), String(row.cluster_id)]));
  const latestIds = new Set(records.map((record) => record.id));
  const previous = await candidates(client, rows.filter((row) => !latestIds.has(String(row.candidate_id))).map((row) => String(row.candidate_id)));
  const replacements = new Map<string, string>();
  for (const documentId of new Set(records.map((record) => record.sourceDocumentId))) {
    const earlier = previous.filter((record) => record.sourceDocumentId === documentId);
    const current = records.filter((record) => record.sourceDocumentId === documentId);
    if (earlier.length + current.length > 1000) throw new EvidenceReviewError(400, "matching_context_limit", "This source identity context exceeds the 1000-candidate alignment bound");
    // The two contexts identify extraction generations, not independent source documents.
    const alignment = matchCandidates([...earlier.map((record) => ({ ...record, sourceDocumentId: `previous:${documentId}` })), ...current]);
    for (const pair of alignment.filter((match) => match.status === "unique_match")) {
      const old = earlier.find((record) => record.id === pair.leftCandidateId || record.id === pair.rightCandidateId);
      const next = current.find((record) => record.id === pair.leftCandidateId || record.id === pair.rightCandidateId);
      if (old && next && !membershipByCandidate.has(next.id)) replacements.set(next.id, old.id);
    }
  }
  const occupied = (id: string) => membershipByCandidate.get(id) ?? membershipByCandidate.get(replacements.get(id) ?? "");
  const legacyProtected = new Set((await client.query("SELECT candidate_entity_id::text FROM catalog_proposal_snapshots WHERE candidate_entity_id=ANY($1::uuid[])", [records.map((record) => record.id)])).rows.map((row) => String(row.candidate_entity_id)));
  const visited = new Set<string>(); const clusters: ReviewSubject[] = []; const reviewNeeded: Record<string, unknown>[] = [];
  const edges = matches.filter((match) => match.status === "unique_match");
  for (const record of records) {
    if (visited.has(record.id)) continue;
    const group = new Set([record.id]); const stack = [record.id];
    while (stack.length) {
      const id = stack.pop()!;
      for (const edge of edges) {
        const neighbour = edge.leftCandidateId === id ? edge.rightCandidateId : edge.rightCandidateId === id ? edge.leftCandidateId : null;
        if (neighbour && !group.has(neighbour)) { group.add(neighbour); stack.push(neighbour); }
      }
    }
    group.forEach((id) => visited.add(id));
    const groupRecords = records.filter((candidate) => group.has(candidate.id));
    const clusterIds = [...new Set([...group].map(occupied).filter((id): id is string => Boolean(id)))];
    const review = (reason: string) => reviewNeeded.push({ candidateIds: [...group], clusterIds, reason });
    if (group.size > 500) { review("cluster_member_limit"); continue; }
    if (new Set(groupRecords.map((candidate) => candidate.sourceDocumentId)).size !== group.size) { review("competing_transitive_alignment"); continue; }
    if (clusterIds.length > 1) { review("existing_clusters_require_explicit_merge"); continue; }
    if ([...group].some((id) => legacyProtected.has(id))) { review("sealed_legacy_identity_requires_review"); continue; }
    const ambiguous = groupRecords.some((candidate) => !candidate.identity.hierarchyCertain || (!candidate.identity.hierarchy.length && candidate.entityType !== "area")) ||
      matches.some((match) => match.status === "needs_match_review" && (group.has(match.leftCandidateId) || group.has(match.rightCandidateId)));
    if (!clusterIds.length) {
      const created = await createCluster(client, { candidateIds: [...group], requestId: operationId, reason: "Deterministic source identity reconciliation",
        confirmAmbiguousIdentity: false, identityReviewRequired: ambiguous });
      clusters.push(created); group.forEach((id) => membershipByCandidate.set(id, created.subjectId)); continue;
    }
    const clusterId = clusterIds[0]!;
    const additions = groupRecords.filter((candidate) => !membershipByCandidate.has(candidate.id));
    if (!additions.length) continue;
    if (ambiguous) { review("ambiguous_membership_requires_review"); continue; }
    if (await protectedCluster(client, clusterId)) { review("sealed_or_submitted_identity_requires_review"); continue; }
    const currentIds = await currentMembers(client, clusterId);
    const currentRecords = await candidates(client, currentIds);
    if (currentIds.length + additions.length - additions.filter((candidate) => replacements.has(candidate.id)).length > 500) { review("cluster_member_limit"); continue; }
    if (additions.some((candidate) => currentRecords.some((member) => member.sourceDocumentId === candidate.sourceDocumentId && member.id !== replacements.get(candidate.id)))) { review("same_source_competing_extraction"); continue; }
    const before = await loadSubject(client, clusterId);
    for (const addition of additions) {
      const old = replacements.get(addition.id);
      if (old) await membership(client, clusterId, old, "left", operationId, "Superseded extraction from the same source document");
      await membership(client, clusterId, addition.id, "joined", operationId, old ? "Revised extraction; source identity unchanged" : "Unique cross-source identity alignment");
      membershipByCandidate.set(addition.id, clusterId);
    }
    clusters.push(await refreshCluster(client, clusterId, { expectedRevision: before.revision, reason: "Reconciled current source observations", identityReviewRequired: false }));
  }
  return { clusters, reviewNeeded };
}

export class ReconciliationService {
  constructor(private readonly pool: EvidencePool) {}
  create(actor: WorkspaceActor, raw: unknown): Promise<ReviewSubject> {
    const input = ClusterCreateSchema.parse(raw);
    return evidenceOperation(this.pool, actor, "cluster.create", input, (client) => createCluster(client, { ...input, actor }));
  }
  refresh(actor: WorkspaceActor, clusterId: string, raw: unknown): Promise<ReviewSubject> {
    const input = RefreshSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `cluster.refresh:${clusterId}`, input, (client) => refreshCluster(client, clusterId, { ...input, actor }));
  }
  async merge(actor: WorkspaceActor, raw: unknown): Promise<{ cluster: ReviewSubject; predecessors: string[] }> {
    const input = ClusterMergeSchema.parse(raw);
    return evidenceOperation(this.pool, actor, "cluster.merge", input, async (client) => {
      const ids = input.clusters.map((cluster) => cluster.clusterId);
      if (new Set(ids).size !== ids.length) throw new EvidenceReviewError(400, "duplicate_cluster", "Merge requires distinct clusters");
      const order = (await client.query("SELECT id,entity_type FROM reconciliation_clusters WHERE id=ANY($1::uuid[]) ORDER BY created_at,id", [ids])).rows;
      if (order.length !== ids.length) throw new EvidenceReviewError(404, "cluster_not_found", "A merge cluster does not exist");
      if (new Set(order.map((row) => row.entity_type)).size !== 1) throw new EvidenceReviewError(400, "incompatible_entity_types", "Merge clusters must have the same entity type");
      const snapshots = new Map<string, ReviewSubject>();
      for (const target of input.clusters) {
        const subject = await loadSubject(client, target.clusterId); requireRevision(subject.revision, target.expectedRevision);
        if (subject.payload.state !== "active") throw new EvidenceReviewError(409, "cluster_merged", "A merge input is already merged");
        if (await protectedCluster(client, target.clusterId) && !input.confirmSubmittedHistory) throw new EvidenceReviewError(409, "submitted_history_confirmation_required", "This merge changes a sealed or submitted identity and requires explicit human review");
        snapshots.set(target.clusterId, subject);
      }
      const allSources = [...new Set([...snapshots.values()].flatMap((subject) => subject.sourceDocumentIds))];
      await assertEvidenceCitations(client, input.citationIds, allSources);
      const survivorId = String(order[0]!.id);
      const survivor = snapshots.get(survivorId)!;
      const predecessors = ids.filter((id) => id !== survivorId);
      const totalMembers = [...snapshots.values()].reduce((count, subject) => count + (subject.payload.memberCandidateIds as unknown[]).length, 0);
      if (totalMembers > 500) throw new EvidenceReviewError(400, "cluster_member_limit", "A reconciliation cluster is limited to 500 source candidates");
      await recordPartitionDecisions(client, [[...snapshots.values()].flatMap((subject) => subject.payload.memberCandidateIds as string[])], input, actor);
      for (const predecessor of predecessors) {
        const old = snapshots.get(predecessor)!;
        for (const candidateId of await currentMembers(client, predecessor)) {
          await membership(client, predecessor, candidateId, "left", input.requestId, input.reason, actor);
          await membership(client, survivorId, candidateId, "joined", input.requestId, input.reason, actor);
        }
        await client.query(`INSERT INTO reconciliation_lineage_events(operation_id,relation,predecessor_cluster_id,successor_cluster_id,survivor_cluster_id,actor_topomare_user_id,reason,citation_ids)
          VALUES($1,'merged_from',$2,$3,$3,$4,$5,$6)`, [input.requestId, predecessor, survivorId, actor.topomareUserId, input.reason, input.citationIds]);
        await appendSubjectRevision(client, predecessor, { expectedRevision: old.revision, payload: { ...old.payload, state: "merged", mergedIntoClusterId: survivorId },
          dependencies: [], sourceDocumentIds: old.sourceDocumentIds, citationIds: old.citationIds, reason: input.reason, actor });
      }
      const lineage = [...ClusterPayloadSchema.parse(survivor.payload).lineage, ...predecessors.map((clusterId) => ({ relation: "merged_from" as const, clusterId }))];
      const cluster = await refreshCluster(client, survivorId, { expectedRevision: survivor.revision, reason: input.reason, actor, identityReviewRequired: false, lineage });
      return { cluster, predecessors };
    });
  }
  async split(actor: WorkspaceActor, clusterId: string, raw: unknown): Promise<{ survivorClusterId: string; clusters: ReviewSubject[] }> {
    const input = ClusterSplitSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `cluster.split:${clusterId}`, input, async (client) => {
      const original = await loadSubject(client, clusterId); requireRevision(original.revision, input.expectedRevision);
      if (original.payload.state !== "active") throw new EvidenceReviewError(409, "cluster_merged", "A merged cluster cannot be split");
      const protectedHistory = await protectedCluster(client, clusterId);
      if (protectedHistory && !input.confirmSubmittedHistory) throw new EvidenceReviewError(409, "submitted_history_confirmation_required", "This split changes a sealed or submitted identity and requires explicit human review");
      let partition: ReturnType<typeof splitMembership>;
      try { partition = splitMembership(await currentMembers(client, clusterId), input.groups,
        { previouslySubmitted: protectedHistory, ...(input.survivorGroupIndex !== undefined ? { survivorGroupIndex: input.survivorGroupIndex } : {}) }); }
      catch (error) { throw new EvidenceReviewError(400, "invalid_split", error instanceof Error ? error.message : "Invalid membership partition"); }
      await assertEvidenceCitations(client, input.citationIds, original.sourceDocumentIds);
      await recordPartitionDecisions(client, partition.groups, input, actor);
      const results: ReviewSubject[] = [];
      for (const [index, group] of partition.groups.entries()) {
        if (index === partition.survivorGroupIndex) continue;
        for (const candidateId of group) await membership(client, clusterId, candidateId, "left", input.requestId, input.reason, actor);
        const created = await createCluster(client, { candidateIds: group, requestId: input.requestId, reason: input.reason, confirmAmbiguousIdentity: true,
          actor, lineage: [{ relation: "split_from", clusterId }] });
        await client.query(`INSERT INTO reconciliation_lineage_events(operation_id,relation,predecessor_cluster_id,successor_cluster_id,survivor_cluster_id,actor_topomare_user_id,reason,citation_ids)
          VALUES($1,'split_from',$2,$3,$2,$4,$5,$6)`, [input.requestId, clusterId, created.subjectId, actor.topomareUserId, input.reason, input.citationIds]);
        results.push(created);
      }
      results.splice(partition.survivorGroupIndex, 0, await refreshCluster(client, clusterId, { expectedRevision: original.revision, reason: input.reason, actor, identityReviewRequired: false }));
      return { survivorClusterId: clusterId, clusters: results };
    });
  }
  async override(actor: WorkspaceActor, clusterId: string, raw: unknown): Promise<ReviewSubject> {
    const input = FieldOverrideSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `cluster.override:${clusterId}`, input, async (client) => {
      const current = await loadSubject(client, clusterId); requireRevision(current.revision, input.expectedRevision);
      if (current.stale) throw new EvidenceReviewError(409, "stale_revision", "Refresh the cluster against current evidence before overriding");
      const payload = ClusterPayloadSchema.parse(current.payload);
      if (payload.state !== "active") throw new EvidenceReviewError(409, "cluster_merged", "Merged cluster cannot be overridden");
      if (payload.safetySensitive && !input.safetyAcknowledged) throw new EvidenceReviewError(400, "safety_acknowledgement_required", "Access and hazard overrides require explicit acknowledgement");
      if (new Set(input.changes.map((change) => change.field)).size !== input.changes.length) throw new EvidenceReviewError(400, "duplicate_override_field", "Only one override per field is allowed");
      for (const change of input.changes) {
        await assertEvidenceCitations(client, change.citationIds, current.sourceDocumentIds);
        const resolution = payload.resolutions.find((value) => value.field === change.field);
        if (!resolution) throw new EvidenceReviewError(400, "unknown_observation_field", "Overrides require an existing evidenced field");
        if (evidenceHash(resolution.value ?? null) === evidenceHash(change.value) && resolution.status === "resolved") throw new EvidenceReviewError(400, "override_requires_change", "An override must change the selected value or resolve a conflict");
        Object.assign(resolution, { status: "resolved", basis: "human_override", value: change.value, reason: input.reason,
          citationIds: [...new Set([...resolution.citationIds, ...change.citationIds])], selectedObservationIds: [], policyVersionIds: [] });
        payload.selectedValues[change.field] = change.value;
      }
      return appendSubjectRevision(client, clusterId, { expectedRevision: current.revision, payload, dependencies: current.dependencies,
        sourceDocumentIds: current.sourceDocumentIds, citationIds: [...new Set([...current.citationIds, ...input.changes.flatMap((change) => change.citationIds)])], reason: input.reason, actor });
    });
  }
  async identity(actor: WorkspaceActor, candidateId: string, raw: unknown): Promise<Record<string, unknown>> {
    const input = CandidateIdentityUpdateSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `candidate.identity:${candidateId}`, input, async (client) => {
      const candidate = (await candidates(client, [candidateId], true))[0]!;
      const latest = (await client.query("SELECT revision FROM candidate_identity_contexts WHERE candidate_id=$1 ORDER BY revision DESC LIMIT 1", [candidateId])).rows[0];
      requireRevision(latest ? Number(latest.revision) : 0, input.expectedRevision);
      await assertEvidenceCitations(client, input.identity.citationIds, [candidate.sourceDocumentId]);
      const row = evidenceRow((await client.query(`INSERT INTO candidate_identity_contexts(candidate_id,revision,identity_json,origin,reason,actor_topomare_user_id)
        VALUES($1,$2,$3::jsonb,'human_corrected',$4,$5) RETURNING id,revision`, [candidateId, input.expectedRevision + 1, JSON.stringify(input.identity), input.reason, actor.topomareUserId])).rows);
      return { ...row, candidateId, identity: input.identity };
    });
  }
  async match(actor: WorkspaceActor, raw: unknown): Promise<Record<string, unknown>> {
    const input = MatchBatchSchema.parse(raw);
    return evidenceOperation(this.pool, actor, "reconciliation.match", input, (client) => this.matchWithinTransaction(client, input));
  }
  async matchWithinTransaction(client: EvidenceClient, input: z.infer<typeof MatchBatchSchema>): Promise<Record<string, unknown>> {
      const rows = (await client.query(`SELECT c.id::text FROM candidate_entities c JOIN ingestion_runs r ON r.id=c.ingestion_run_id
        WHERE c.source_document_id=ANY($1::uuid[]) AND r.status='completed'
        AND r.id=(SELECT id FROM ingestion_runs WHERE source_document_id=c.source_document_id AND status='completed' ORDER BY created_at DESC,id DESC LIMIT 1)
        ORDER BY c.id LIMIT 1001`, [input.sourceDocumentIds])).rows;
      if (rows.length > 1000) throw new EvidenceReviewError(400, "matching_batch_limit", "Narrow the source batch to at most 1000 current candidates");
      const ready = (await client.query(`SELECT r.id FROM ingestion_runs r WHERE r.id=ANY(SELECT DISTINCT ingestion_run_id FROM candidate_entities WHERE id=ANY($1::uuid[]))
        AND NOT rockingest_page_adjudications_complete(r.id)`, [rows.map((row) => row.id)])).rows;
      if (ready.length) throw new EvidenceReviewError(409, "ocr_adjudications_pending", "Reconciliation waits for every source page OCR adjudication");
      return this.matchCandidateContext(client, { ...input, candidateIds: rows.map((row) => String(row.id)) });
  }
  /** The coordinator supplies a complete indexed context, including every competing candidate. */
  async matchCandidateContext(client: EvidenceClient, input: {
    requestId: string; sourceDocumentIds: string[]; candidateIds: string[]; previousCandidateIds?: string[]; applyUniqueMatches: boolean
  }): Promise<Record<string, unknown>> {
      if (input.candidateIds.length + (input.previousCandidateIds?.length ?? 0) > 1000) throw new EvidenceReviewError(400, "matching_context_limit", "One complete identity context is bounded to 1000 candidates");
      const records = await candidates(client, input.candidateIds, true);
      const invalid = (await client.query(`SELECT c.id FROM candidate_entities c JOIN ingestion_runs r ON r.id=c.ingestion_run_id WHERE c.id=ANY($1::uuid[]) AND
        (r.id<>(SELECT id FROM ingestion_runs WHERE source_document_id=c.source_document_id AND status='completed' ORDER BY created_at DESC,id DESC LIMIT 1)
         OR NOT rockingest_page_adjudications_complete(r.id)) LIMIT 1`, [input.candidateIds])).rows;
      if (invalid.length) throw new EvidenceReviewError(409, "source_generation_changed", "The complete source generation must be current and OCR-adjudicated");
      const matches: Array<IdentityMatch & { matchId: string; identitySha256: string }> = [];
      for (const match of matchCandidates(records)) {
        const left = records.find((candidate) => candidate.id === match.leftCandidateId)!;
        const right = records.find((candidate) => candidate.id === match.rightCandidateId)!;
        const identitySha256 = identityFingerprint(left, right);
        const human = (await client.query(`SELECT status,detail_json FROM reconciliation_match_decisions WHERE actor_topomare_user_id IS NOT NULL
          AND ((left_candidate_id=$1 AND right_candidate_id=$2) OR (left_candidate_id=$2 AND right_candidate_id=$1)) ORDER BY sequence DESC LIMIT 1`, [left.id, right.id])).rows[0];
        if (human && (human.detail_json as Record<string, unknown>).identitySha256 === identitySha256) {
          match.status = human.status === "human_match" ? "unique_match" : "no_match"; match.basis = String(human.status);
        }
        const row = evidenceRow((await client.query(`INSERT INTO reconciliation_match_decisions(operation_id,left_candidate_id,right_candidate_id,status,basis,detail_json)
          VALUES($1,$2,$3,$4,$5,$6::jsonb) RETURNING id`, [input.requestId, left.id, right.id, match.status, match.basis, JSON.stringify({ ...match, identitySha256 })])).rows);
        matches.push({ ...match, matchId: String(row.id), identitySha256 });
      }
      const applied = input.applyUniqueMatches ? await applyMatchingGroups(client, records, matches, input.requestId, input.previousCandidateIds) : { clusters: [], reviewNeeded: [] };
      return { matches, ...applied, sourceDocumentIds: input.sourceDocumentIds };
  }
  async reviewMatch(actor: WorkspaceActor, matchId: string, raw: unknown): Promise<Record<string, unknown>> {
    const input = MatchDecisionReviewSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `reconciliation.match_review:${matchId}`, input, async (client) => {
      const prior = evidenceRow((await client.query("SELECT * FROM reconciliation_match_decisions WHERE id=$1", [matchId])).rows);
      const pair = await candidates(client, [String(prior.left_candidate_id), String(prior.right_candidate_id)]);
      const superseded = (await client.query(`SELECT c.id FROM candidate_entities c WHERE c.id=ANY($1::uuid[]) AND c.ingestion_run_id<>
        (SELECT id FROM ingestion_runs WHERE source_document_id=c.source_document_id AND status='completed' ORDER BY created_at DESC,id DESC LIMIT 1) LIMIT 1`,
      [pair.map((candidate) => candidate.id)])).rows;
      if (superseded.length) throw new EvidenceReviewError(409, "stale_revision", "This match refers to a superseded source extraction");
      const left = pair.find((candidate) => candidate.id === prior.left_candidate_id)!; const right = pair.find((candidate) => candidate.id === prior.right_candidate_id)!;
      if (identityFingerprint(left, right) !== input.expectedIdentitySha256) throw new EvidenceReviewError(409, "stale_revision", "Candidate identity evidence changed since this match was reviewed");
      await assertEvidenceCitations(client, input.citationIds, [left.sourceDocumentId, right.sourceDocumentId]);
      const actual = (await client.query("SELECT candidate_id,cluster_id::text FROM current_reconciliation_memberships WHERE candidate_id=ANY($1::uuid[])", [[left.id, right.id]])).rows;
      const clusterIds = [...new Set(actual.map((row) => String(row.cluster_id)))];
      if (input.clusters.length !== clusterIds.length || input.clusters.some((cluster) => !clusterIds.includes(cluster.clusterId))) throw new EvidenceReviewError(409, "stale_revision", "Match review must bind every current cluster revision");
      const subjects: ReviewSubject[] = [];
      for (const cluster of input.clusters) {
        const subject = await loadSubject(client, cluster.clusterId); requireRevision(subject.revision, cluster.expectedRevision); subjects.push(subject);
      }
      const id = randomUUID();
      await client.query(`INSERT INTO reconciliation_match_decisions(id,operation_id,left_candidate_id,right_candidate_id,status,basis,detail_json,actor_topomare_user_id)
        VALUES($1,$2,$3,$4,$5,'human_review',$6::jsonb,$7)`, [id, input.requestId, left.id, right.id, input.decision === "same" ? "human_match" : "human_distinct",
        JSON.stringify({ identitySha256: input.expectedIdentitySha256, reason: input.reason, citationIds: input.citationIds, reviewedMatchId: matchId }), actor.topomareUserId]);
      const sameCluster = actual.length === 2 && clusterIds.length === 1;
      const requiredAction = input.decision === "same" ? sameCluster ? null : clusterIds.length ? "merge" : "create_cluster" : sameCluster ? "split" : null;
      const revised: ReviewSubject[] = [];
      if (!requiredAction) for (const subject of subjects) {
        const memberIds = await currentMembers(client, subject.subjectId);
        const pending = (await client.query(`SELECT 1 FROM (SELECT DISTINCT ON(least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id)) status
          FROM reconciliation_match_decisions WHERE left_candidate_id=ANY($1::uuid[]) OR right_candidate_id=ANY($1::uuid[])
          ORDER BY least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id),sequence DESC) d WHERE status='needs_match_review' LIMIT 1`, [memberIds])).rows.length > 0;
        revised.push(await refreshCluster(client, subject.subjectId, { expectedRevision: subject.revision, reason: input.reason, actor, identityReviewRequired: pending }));
      }
      return { matchId: id, decision: input.decision, requiredAction, clusters: revised };
    });
  }
  async backfill(actor: WorkspaceActor, raw: unknown): Promise<Record<string, unknown>> {
    const input = BackfillSchema.parse(raw);
    return evidenceOperation(this.pool, actor, "reconciliation.backfill", input, async (client) => {
      const rows = (await client.query(`SELECT c.id::text FROM candidate_entities c JOIN ingestion_runs r ON r.id=c.ingestion_run_id
        WHERE r.status='completed' AND ($1::uuid IS NULL OR c.id>$1) AND NOT EXISTS(SELECT 1 FROM current_reconciliation_memberships m WHERE m.candidate_id=c.id)
        AND NOT EXISTS(SELECT 1 FROM catalog_proposal_snapshots s WHERE s.candidate_entity_id=c.id)
        AND NOT EXISTS(SELECT 1 FROM codex_candidate_decision_proposals p WHERE p.candidate_entity_id=c.id AND p.status='applied')
        AND r.id=(SELECT id FROM ingestion_runs WHERE source_document_id=c.source_document_id AND status='completed' ORDER BY created_at DESC,id DESC LIMIT 1)
        AND rockingest_page_adjudications_complete(r.id)
        AND($3::uuid[] IS NULL OR c.source_document_id=ANY($3::uuid[]))
        ORDER BY c.id LIMIT $2`, [input.afterCandidateId ?? null, input.limit, input.sourceDocumentIds ?? null])).rows;
      const clusters: ReviewSubject[] = [];
      for (const row of rows) clusters.push(await createCluster(client, { candidateIds: [String(row.id)], requestId: input.requestId,
        reason: "Bounded backfill of unsealed and unsubmitted historical evidence", confirmAmbiguousIdentity: false }));
      return { clusters, nextAfterCandidateId: rows.length === input.limit ? rows[rows.length - 1]!.id : null };
    });
  }
  async sourceWork(actor: WorkspaceActor, raw: unknown): Promise<Record<string, unknown>> {
    const input = SourceWorkCreateSchema.parse(raw);
    return evidenceOperation(this.pool, actor, "source_work.create", input, async (client) => evidenceRow((await client.query(`INSERT INTO source_works(title,publisher,authors_json,created_by_topomare_user_id)
      VALUES($1,$2,$3::jsonb,$4) RETURNING id,title,publisher,authors_json AS authors,created_at AS "createdAt"`, [input.title, input.publisher ?? null, JSON.stringify(input.authors), actor.topomareUserId])).rows));
  }
  async edition(actor: WorkspaceActor, documentId: string, raw: unknown): Promise<Record<string, unknown>> {
    const input = EditionAssertionSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `source.edition:${documentId}`, input, async (client) => {
      const latest = (await client.query("SELECT revision FROM source_edition_assertions WHERE source_document_id=$1 ORDER BY revision DESC LIMIT 1", [documentId])).rows[0];
      requireRevision(latest ? Number(latest.revision) : 0, input.expectedRevision);
      await assertEvidenceCitations(client, input.citationIds, [documentId]);
      if (input.relationship?.sourceDocumentId === documentId) throw new EvidenceReviewError(400, "invalid_edition_relationship", "An edition cannot relate to itself");
      if (input.relationship) evidenceRow((await client.query("SELECT id FROM source_documents WHERE id=$1", [input.relationship.sourceDocumentId])).rows);
      return evidenceRow((await client.query(`INSERT INTO source_edition_assertions(source_document_id,revision,source_work_id,edition_label,date_value,date_precision,relationship_json,reason,citation_ids,confirmed_by_topomare_user_id)
        VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10) RETURNING id,source_document_id AS "sourceDocumentId",revision,source_work_id AS "sourceWorkId",edition_label AS "editionLabel",date_value AS "dateValue",date_precision AS "datePrecision"`,
      [documentId, input.expectedRevision + 1, input.sourceWorkId, input.editionLabel, input.date?.value ?? null, input.date?.precision ?? null,
        input.relationship ? JSON.stringify(input.relationship) : null, input.reason, input.citationIds, actor.topomareUserId])).rows);
    });
  }
  async priorityPolicy(actor: WorkspaceActor, raw: unknown): Promise<Record<string, unknown>> {
    const input = PriorityPolicySchema.parse(raw);
    return evidenceOperation(this.pool, actor, "priority_policy.version", input, async (client) => {
      const latest = (await client.query("SELECT version FROM source_priority_policy_versions WHERE policy_id=$1 ORDER BY version DESC LIMIT 1", [input.policyId])).rows[0];
      requireRevision(latest ? Number(latest.version) : 0, input.expectedVersion);
      const works = (await client.query("SELECT id FROM source_works WHERE id=ANY($1::uuid[])", [input.sourceWorkIds])).rows;
      if (works.length !== input.sourceWorkIds.length) throw new EvidenceReviewError(400, "source_work_not_found", "Priority policy contains an unknown source work");
      return evidenceRow((await client.query(`INSERT INTO source_priority_policy_versions(policy_id,version,active,location_path,entity_type,field_name,source_work_ids,reason,configured_by_topomare_user_id)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id,policy_id AS "policyId",version,active,location_path AS "locationPath",entity_type AS "entityType",field_name AS field,source_work_ids AS "sourceWorkIds"`,
      [input.policyId, input.expectedVersion + 1, input.active, input.locationPath, input.entityType, input.field, input.sourceWorkIds, input.reason, actor.topomareUserId])).rows);
    });
  }
}

export const reconciliationInternals = { candidates, inferredIdentity, identityFingerprint, activePolicies, currentMembers, protectedCluster, clusterPayload, createCluster, refreshCluster, BackfillSchema };
