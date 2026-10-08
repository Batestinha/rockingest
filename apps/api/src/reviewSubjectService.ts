import { randomUUID } from "node:crypto";
import {
  SubjectCreateSchema, SubjectRevisionInputSchema, SubjectStampSchema,
  type ReviewDependency, type ReviewSubject, type ReviewSubjectKind, type ReviewSubjectStamp,
  type SubjectRevisionInput
} from "@topomare/rockingest-core";
import {
  EvidenceReviewError, assertEvidenceCitations, evidenceDate, evidenceHash, evidenceOperation, evidenceRow, requireRevision,
  type EvidenceClient, type EvidencePool
} from "./evidenceReviewStore.js";
import { validateSubjectPayload } from "./evidenceSubjectValidation.js";
import { preserveVisualSourceLocators } from "./visualInterpretationAssets.js";
import type { WorkspaceActor } from "./workspaceAuthorization.js";

interface EvidenceContext { sources: Record<string, unknown>[]; policyVersions: string[]; pendingIdentityReviews?: Record<string, unknown>[] }
interface ReviewTraversal { remaining: number; cache: Map<string, ReviewSubject> }
async function currentEvidenceContext(client: EvidenceClient, sourceIds: readonly string[], kind: ReviewSubjectKind): Promise<EvidenceContext> {
  const sources = (await client.query(`SELECT d.id::text AS id,
    (SELECT a.id::text FROM source_edition_assertions a WHERE a.source_document_id=d.id ORDER BY a.revision DESC LIMIT 1) AS "editionAssertionId",
    (SELECT r.id::text FROM ingestion_runs r WHERE r.source_document_id=d.id ORDER BY r.created_at DESC,r.id DESC LIMIT 1) AS "latestRunId",
    (SELECT jsonb_build_object('count',count(*),'latest',max(c.created_at)::text) FROM candidate_entities c WHERE c.source_document_id=d.id) AS candidates,
    (SELECT jsonb_build_object('count',count(*),'latest',max(a.created_at)::text) FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id WHERE r.source_document_id=d.id) AS artifacts,
    (SELECT jsonb_build_object('count',count(*),'latest',max(i.created_at)::text) FROM candidate_identity_contexts i JOIN candidate_entities c ON c.id=i.candidate_id WHERE c.source_document_id=d.id) AS identities
    FROM source_documents d WHERE d.id=ANY($1::uuid[]) ORDER BY d.id`, [[...new Set(sourceIds)].sort()])).rows;
  if (sources.length !== new Set(sourceIds).size) throw new EvidenceReviewError(400, "source_not_found", "A contributing source document does not exist");
  const relevantSources = sources.map((source) => kind === "topo_asset" ? { id: source.id }
    : kind === "reconciliation" ? { id: source.id, editionAssertionId: source.editionAssertionId, latestRunId: source.latestRunId, candidates: source.candidates, identities: source.identities }
    : { id: source.id, editionAssertionId: source.editionAssertionId, latestRunId: source.latestRunId });
  const policyVersions = kind === "reconciliation" ? (await client.query(`SELECT id::text FROM (SELECT DISTINCT ON(policy_id) id,policy_id,active
    FROM source_priority_policy_versions ORDER BY policy_id,version DESC) p WHERE active ORDER BY policy_id`)).rows.map((row) => String(row.id))
    : [];
  const pendingIdentityReviews = kind === "reconciliation" ? (await client.query(`SELECT left_candidate_id::text AS "leftCandidateId",right_candidate_id::text AS "rightCandidateId",
    detail_json->>'identitySha256' AS "identitySha256" FROM(SELECT DISTINCT ON(least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id)) *
    FROM reconciliation_match_decisions WHERE left_candidate_id=ANY(SELECT id FROM candidate_entities WHERE source_document_id=ANY($1::uuid[]))
      OR right_candidate_id=ANY(SELECT id FROM candidate_entities WHERE source_document_id=ANY($1::uuid[]))
    ORDER BY least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id),sequence DESC) m
    WHERE status='needs_match_review' ORDER BY left_candidate_id,right_candidate_id LIMIT 5001`, [[...sourceIds]])).rows : undefined;
  if (pendingIdentityReviews && pendingIdentityReviews.length > 5000) throw new EvidenceReviewError(400, "identity_review_limit", "Source identity review exceeds the bounded 5000-pair context");
  return { sources: relevantSources, policyVersions, ...(pendingIdentityReviews ? { pendingIdentityReviews } : {}) };
}
function dependencyHash(context: EvidenceContext, dependencies: readonly ReviewDependency[]): string {
  return evidenceHash({ context, dependencies: [...dependencies].sort((a, b) => a.subjectId.localeCompare(b.subjectId)) });
}
function stampFromRow(row: Record<string, unknown> | undefined): ReviewSubjectStamp | null {
  if (!row) return null;
  return { id: String(row.id), reviewerId: String(row.reviewer_topomare_user_id), revision: Number(row.revision),
    dependencySha256: String(row.dependencies_sha256), decision: row.decision as "approve" | "return",
    safetyAcknowledged: Boolean(row.safety_acknowledged), reason: String(row.reason), citationIds: row.citation_ids as string[], createdAt: evidenceDate(row.created_at) };
}
async function checkDependencies(client: EvidenceClient, subjectId: string, dependencies: readonly ReviewDependency[], seen: Set<string>, traversal: ReviewTraversal = { remaining: 1000, cache: new Map() }): Promise<string[]> {
  const issues: string[] = [];
  if (dependencies.length > 500 || new Set(dependencies.map((dependency) => dependency.subjectId)).size !== dependencies.length) {
    throw new EvidenceReviewError(400, "invalid_dependencies", "Review dependencies must be unique and bounded");
  }
  for (const dependency of dependencies) {
    if (dependency.subjectId === subjectId || seen.has(dependency.subjectId)) throw new EvidenceReviewError(400, "dependency_cycle", "Review dependencies must not form a cycle");
    if (seen.size >= 20) throw new EvidenceReviewError(400, "dependency_depth", "Review dependency depth exceeds 20");
    const nested = await loadSubject(client, dependency.subjectId, new Set([...seen, subjectId]), traversal);
    if (nested.revision !== dependency.revision || nested.stale) issues.push(`dependency_revision:${dependency.subjectId}`);
    if (dependency.stampId && (!nested.stamp || nested.stamp.id !== dependency.stampId || nested.stamp.decision !== "approve" ||
        nested.stamp.revision !== dependency.revision || nested.stamp.dependencySha256 !== nested.dependencySha256)) issues.push(`dependency_stamp:${dependency.subjectId}`);
  }
  return issues;
}

export async function loadSubject(client: EvidenceClient, subjectId: string, seen = new Set<string>(), traversal: ReviewTraversal = { remaining: 1000, cache: new Map() }): Promise<ReviewSubject> {
  const cached = traversal.cache.get(subjectId); if (cached) return cached;
  if (traversal.remaining <= 0) throw new EvidenceReviewError(400, "dependency_graph_limit", "Review dependency traversal exceeds 1000 unique subjects");
  traversal.remaining -= 1;
  const row = evidenceRow((await client.query(`SELECT s.subject_kind,r.* FROM review_subjects s JOIN review_subject_revisions r ON r.subject_id=s.id
    WHERE s.id=$1 ORDER BY r.revision DESC LIMIT 1`, [subjectId])).rows);
  const sourceDocumentIds = row.source_document_ids as string[];
  const dependencies = row.dependencies_json as ReviewDependency[];
  const context = await currentEvidenceContext(client, sourceDocumentIds, row.subject_kind as ReviewSubjectKind);
  const currentHash = dependencyHash(context, dependencies);
  const staleReasons = currentHash !== row.dependency_sha256 ? ["source_edition_policy_or_evidence_changed"] : [];
  staleReasons.push(...await checkDependencies(client, subjectId, dependencies, seen, traversal));
  const validation = await validateSubjectPayload(client, { subjectId, subjectKind: row.subject_kind as ReviewSubjectKind,
    payload: row.payload_json as Record<string, unknown>, dependencies, sourceDocumentIds, citationIds: row.citation_ids as string[] });
  const stamp = stampFromRow((await client.query("SELECT * FROM review_subject_stamps WHERE subject_id=$1 ORDER BY sequence DESC LIMIT 1", [subjectId])).rows[0]);
  const result: ReviewSubject = { subjectId, subjectKind: row.subject_kind as ReviewSubjectKind, revision: Number(row.revision), payload: validation.payload,
    dependencies, sourceDocumentIds, citationIds: row.citation_ids as string[], dependencySha256: String(row.dependency_sha256),
    stale: staleReasons.length > 0, staleReasons, publicationIssues: validation.publicationIssues, stamp, createdAt: evidenceDate(row.created_at) };
  traversal.cache.set(subjectId, result);
  return result;
}

/** Used by publication and any dependent Final Stamp. Never substitutes a different approval on retry. */
export async function assertCurrentSubjectStamp(client: EvidenceClient, subjectId: string, stampId: string): Promise<ReviewSubject & { stamp: ReviewSubjectStamp }> {
  const subject = await loadSubject(client, subjectId);
  if (subject.stale || !subject.stamp || subject.stamp.id !== stampId || subject.stamp.revision !== subject.revision ||
      subject.stamp.decision !== "approve" || subject.stamp.dependencySha256 !== subject.dependencySha256) {
    throw new EvidenceReviewError(409, "stale_revision", "The selected Final Stamp or its source dependencies are no longer current");
  }
  if (subject.publicationIssues.length) throw new EvidenceReviewError(409, "subject_not_publishable", `Reviewed subject has unresolved issues: ${subject.publicationIssues.join(", ")}`);
  return subject as ReviewSubject & { stamp: ReviewSubjectStamp };
}

export async function createSubject(client: EvidenceClient, input: {
  subjectId?: string; subjectKind: ReviewSubjectKind; payload: Record<string, unknown>; dependencies: ReviewDependency[];
  sourceDocumentIds: string[]; citationIds: string[]; reason: string; actor?: WorkspaceActor
}): Promise<ReviewSubject> {
  const subjectId = input.subjectId ?? randomUUID();
  await client.query("INSERT INTO review_subjects(id,subject_kind) VALUES($1,$2)", [subjectId, input.subjectKind]);
  return appendSubjectRevision(client, subjectId, { ...input, expectedRevision: 0 });
}

export async function appendSubjectRevision(client: EvidenceClient, subjectId: string, input: {
  expectedRevision: number; payload: Record<string, unknown>; dependencies: ReviewDependency[];
  sourceDocumentIds: string[]; citationIds: string[]; reason: string; actor?: WorkspaceActor
}): Promise<ReviewSubject> {
  const subject = evidenceRow((await client.query("SELECT subject_kind FROM review_subjects WHERE id=$1", [subjectId])).rows);
  const current = (await client.query("SELECT revision,payload_json FROM review_subject_revisions WHERE subject_id=$1 ORDER BY revision DESC LIMIT 1", [subjectId])).rows[0];
  requireRevision(current ? Number(current.revision) : 0, input.expectedRevision);
  await assertEvidenceCitations(client, input.citationIds, input.sourceDocumentIds);
  const staleDependencies = await checkDependencies(client, subjectId, input.dependencies, new Set());
  if (staleDependencies.length) throw new EvidenceReviewError(409, "stale_revision", `Referenced evidence changed: ${staleDependencies.join(", ")}`);
  const validation = await validateSubjectPayload(client, { ...input, subjectId, subjectKind: subject.subject_kind as ReviewSubjectKind });
  if (current && ["topo_mapping", "access_map", "legend", "place_observation"].includes(String(subject.subject_kind))) {
    const key = subject.subject_kind === "legend" ? "symbols" : subject.subject_kind === "place_observation" ? "observations" : "features";
    const originalItems = ((current.payload_json as Record<string, unknown>)[key] ?? []) as Array<{ id: string }>;
    const revisedItems = (validation.payload[key] ?? []) as Array<{ id: string }>;
    const ids = new Set(revisedItems.map((item) => item.id));
    if (originalItems.some((item) => !ids.has(item.id))) throw new EvidenceReviewError(400, "item_disposition_required", "Detected items must remain in review history with an explicit rejected, accepted or unresolved disposition");
    if (["legend", "place_observation"].includes(String(subject.subject_kind))) preserveVisualSourceLocators(current.payload_json as Record<string, unknown>, validation.payload);
  }
  const context = await currentEvidenceContext(client, input.sourceDocumentIds, subject.subject_kind as ReviewSubjectKind);
  await client.query(`INSERT INTO review_subject_revisions(subject_id,revision,payload_json,dependencies_json,source_document_ids,citation_ids,
    evidence_context_json,dependency_sha256,origin,actor_topomare_user_id,reason) VALUES($1,$2,$3::jsonb,$4::jsonb,$5,$6,$7::jsonb,$8,$9,$10,$11)`,
  [subjectId, input.expectedRevision + 1, JSON.stringify(validation.payload), JSON.stringify(input.dependencies), [...new Set(input.sourceDocumentIds)].sort(),
    [...new Set(input.citationIds)].sort(), JSON.stringify(context), dependencyHash(context, input.dependencies), input.actor ? "human" : "machine",
    input.actor?.topomareUserId ?? null, input.reason]);
  if (input.expectedRevision > 0) {
    const items = (await client.query(`SELECT b.item_id,b.disposition,i.item_kind,i.payload_json FROM place_interpretation_revision_items b
      JOIN place_evidence_items i ON i.id=b.item_id WHERE b.subject_id=$1 AND b.revision=$2`, [subjectId, input.expectedRevision])).rows;
    const coordinate = items.find((item) => item.item_id === validation.payload.coordinateObservationId);
    const originalQrId = coordinate ? (coordinate.payload_json as Record<string, unknown>).originalQrEvidenceItemId : null;
    for (const item of items) {
      const raw = item.payload_json as Record<string, unknown>;
      const values = (validation.payload.features ?? validation.payload.observations ?? validation.payload.symbols ?? []) as Array<{ id: string; disposition: string }>;
      const selected = item.item_kind === "legend" ? values : values.filter((value) => value.id === raw.id);
      const dispositions = selected.map((value) => value.disposition === "mapped" ? "accepted" : value.disposition);
      const disposition = validation.payload.coordinateObservationId === item.item_id || originalQrId === item.item_id ? String(validation.payload.disposition)
        : !dispositions.length ? String(item.disposition) : dispositions.includes("unresolved") ? "unresolved" : dispositions.includes("accepted") ? "accepted" : "rejected";
      await client.query("INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,$4)",
        [subjectId, input.expectedRevision + 1, item.item_id, disposition]);
    }
  }
  return loadSubject(client, subjectId);
}

export async function stampSubjectInTransaction(client: EvidenceClient, actor: WorkspaceActor, subjectId: string,
  input: Omit<ReturnType<typeof SubjectStampSchema.parse>, 'requestId'>): Promise<ReviewSubject> {
      const subject = await loadSubject(client, subjectId);
      requireRevision(subject.revision, input.expectedRevision);
      if (subject.stale || input.expectedDependencySha256 !== subject.dependencySha256) throw new EvidenceReviewError(409, "stale_revision", "Source evidence, policy or reviewed dependencies changed");
      if (input.citationIds.length) await assertEvidenceCitations(client, input.citationIds, subject.sourceDocumentIds);
      if (input.decision === "approve") {
        const validation = await validateSubjectPayload(client, subject);
        if (validation.stampIssues.length) throw new EvidenceReviewError(409, "unresolved_review", `Final Stamp blocked: ${validation.stampIssues.join(", ")}`);
        if (validation.safetySensitive && !input.safetyAcknowledged)
          throw new EvidenceReviewError(409, "safety_acknowledgement_required", "Safety-sensitive evidence requires explicit human acknowledgement");
        // Every explicitly stamped dependency must be publication-ready; unresolved referenced subjects cannot be endorsed transitively.
        for (const dependency of subject.dependencies) if (dependency.stampId) await assertCurrentSubjectStamp(client, dependency.subjectId, dependency.stampId);
      }
      await client.query(`INSERT INTO review_subject_stamps(subject_id,revision,dependencies_sha256,reviewer_topomare_user_id,decision,reason,citation_ids,safety_acknowledged)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8)`, [subjectId, subject.revision, subject.dependencySha256, actor.topomareUserId, input.decision, input.reason, input.citationIds, input.safetyAcknowledged]);
      return loadSubject(client, subjectId);
}

export class ReviewSubjectService {
  constructor(private readonly pool: EvidencePool) {}
  async create(actor: WorkspaceActor, raw: unknown): Promise<ReviewSubject> {
    const input = SubjectCreateSchema.parse(raw);
    if (["candidate", "reconciliation"].includes(input.subjectKind)) throw new EvidenceReviewError(400, "specialized_subject_workflow", "Use the candidate or reconciliation workflow for this subject kind");
    return evidenceOperation(this.pool, actor, "subject.create", input, (client) => createSubject(client, { ...input, actor }));
  }
  async revise(actor: WorkspaceActor, subjectId: string, raw: unknown): Promise<ReviewSubject> {
    const input = SubjectRevisionInputSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `subject.revise:${subjectId}`, input, async (client) => {
      const kind = evidenceRow((await client.query("SELECT subject_kind FROM review_subjects WHERE id=$1", [subjectId])).rows).subject_kind;
      if (["candidate", "reconciliation"].includes(String(kind))) throw new EvidenceReviewError(400, "specialized_subject_workflow", "Use the candidate or reconciliation workflow for this subject kind");
      return appendSubjectRevision(client, subjectId, { ...input, actor });
    });
  }
  async stamp(actor: WorkspaceActor, subjectId: string, raw: unknown): Promise<ReviewSubject> {
    const input = SubjectStampSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `subject.stamp:${subjectId}`, input, async (client) => {
      return stampSubjectInTransaction(client, actor, subjectId, input);
    });
  }
  async get(subjectId: string): Promise<ReviewSubject> {
    const client = await this.pool.connect(); try { return await loadSubject(client, subjectId); } finally { client.release(); }
  }
  async history(subjectId: string, limit = 50, offset = 0): Promise<Record<string, unknown>> {
    const client = await this.pool.connect();
    try {
      const revisions = (await client.query(`SELECT subject_id AS "subjectId",revision,dependencies_json AS dependencies,
        source_document_ids AS "sourceDocumentIds",citation_ids AS "citationIds",dependency_sha256 AS "dependencySha256",origin,reason,created_at AS "createdAt"
        FROM review_subject_revisions WHERE subject_id=$1 ORDER BY revision DESC LIMIT $2 OFFSET $3`, [subjectId, limit, offset])).rows;
      const stamps = (await client.query("SELECT * FROM review_subject_stamps WHERE subject_id=$1 ORDER BY sequence DESC LIMIT $2 OFFSET $3", [subjectId, limit, offset])).rows.map(stampFromRow);
      return { revisions, stamps, limit, offset };
    } finally { client.release(); }
  }
  async revision(subjectId: string, revision: number): Promise<Record<string, unknown>> {
    const client = await this.pool.connect();
    try { return evidenceRow((await client.query(`SELECT subject_id AS "subjectId",revision,payload_json AS payload,dependencies_json AS dependencies,
      source_document_ids AS "sourceDocumentIds",citation_ids AS "citationIds",dependency_sha256 AS "dependencySha256",origin,reason,created_at AS "createdAt"
      FROM review_subject_revisions WHERE subject_id=$1 AND revision=$2`, [subjectId, revision])).rows); }
    finally { client.release(); }
  }
}

export const reviewSubjectInternals = { currentEvidenceContext, dependencyHash, checkDependencies };
