import { randomUUID } from "node:crypto";
import { normalizeIdentityName, type IdentityCandidate } from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceHash, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import { ReconciliationService, reconciliationInternals } from "./reconciliationService.js";
import { loadSubject } from "./reviewSubjectService.js";
import { collectBibliographyEvidence } from "./sourceBibliography.js";
import { sourceReviewGeneration } from "./sourceReviewGeneration.js";
import { z } from "zod";

export function candidateMatchingContext(candidate: IdentityCandidate): Record<string, unknown> {
  return { entityType: candidate.entityType, hierarchy: candidate.identity.hierarchy.map((part) => ({
    kind: normalizeIdentityName(part.kind), name: normalizeIdentityName(part.name)
  })), section: normalizeIdentityName(candidate.identity.section ?? ""), subsection: normalizeIdentityName(candidate.identity.subsection ?? "") };
}

async function indexSourceStep(client: EvidenceClient, source: Record<string, unknown>): Promise<Record<string, unknown>> {
  const sourceId = String(source.source_document_id); const runId = String(source.ingestion_run_id); const fingerprint = String(source.input_sha256);
  let state = (await client.query("SELECT * FROM reconciliation_source_index_state WHERE source_document_id=$1", [sourceId])).rows[0];
  if (!state || state.source_input_sha256 !== fingerprint) {
    await client.query(`INSERT INTO reconciliation_source_index_state(source_document_id,ingestion_run_id,source_input_sha256)
      VALUES($1,$2,$3) ON CONFLICT(source_document_id) DO UPDATE SET ingestion_run_id=excluded.ingestion_run_id,
      source_input_sha256=excluded.source_input_sha256,after_candidate_id=NULL,indexing_complete=false,after_context_sha256=NULL,updated_at=clock_timestamp()`, [sourceId, runId, fingerprint]);
    state = undefined;
  }
  const rows = (await client.query(`SELECT c.id,c.ingestion_run_id FROM candidate_entities c WHERE c.source_document_id=$1 AND
    (c.ingestion_run_id=$2 OR EXISTS(SELECT 1 FROM current_reconciliation_memberships m WHERE m.candidate_id=c.id))
    AND($3::uuid IS NULL OR c.id>$3) ORDER BY c.id LIMIT 101`, [sourceId, runId, state?.after_candidate_id ?? null])).rows;
  const records = await reconciliationInternals.candidates(client, rows.slice(0, 100).map((row) => String(row.id)));
  for (const candidate of records) {
    const context = candidateMatchingContext(candidate);
    const identity = { id: candidate.id, sourceDocumentId: candidate.sourceDocumentId, entityType: candidate.entityType, name: candidate.name, identity: candidate.identity };
    await client.query(`INSERT INTO reconciliation_candidate_match_inputs(candidate_id,source_document_id,ingestion_run_id,source_input_sha256,
      identity_sha256,context_sha256,context_json,identity_json,current_generation) VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9)
      ON CONFLICT(candidate_id,source_input_sha256) DO NOTHING`, [candidate.id, sourceId, candidate.ingestionRunId, fingerprint,
      evidenceHash(identity), evidenceHash(context), JSON.stringify(context), JSON.stringify(identity), candidate.ingestionRunId === runId]);
  }
  const complete = rows.length <= 100;
  await client.query(`UPDATE reconciliation_source_index_state SET after_candidate_id=$2,indexing_complete=$3,updated_at=clock_timestamp()
    WHERE source_document_id=$1`, [sourceId, rows.slice(0, 100).at(-1)?.id ?? state?.after_candidate_id ?? null, complete]);
  if (complete) await collectBibliographyEvidence(client, runId);
  return { status: "indexing", ingestionRunId: runId, sourceDocumentId: sourceId, indexedCandidates: records.length, indexingComplete: complete };
}

/** One bounded machine step; defaults keep automatic reconciliation disabled and in shadow. */
export async function advanceReconciliationOnce(pool: EvidencePool): Promise<Record<string, unknown>> {
  const client = await pool.connect();
  try {
    const settings = (await client.query("SELECT key,value_json FROM runtime_settings WHERE key=ANY($1::text[])",
      [["reconciliation.automaticMatchingEnabled", "reconciliation.shadowModeEnabled"]])).rows;
    const enabled = settings.find((row) => row.key === "reconciliation.automaticMatchingEnabled")?.value_json === true;
    const shadow = settings.find((row) => row.key === "reconciliation.shadowModeEnabled")?.value_json !== false;
    if (!enabled) return { status: "disabled", shadowMode: shadow };
    await client.query("BEGIN");
    await client.query("SET LOCAL statement_timeout='45s'");
    const lock = (await client.query("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-evidence-review')) AS acquired")).rows[0];
    if (!lock?.acquired) { await client.query("ROLLBACK"); return { status: "busy", shadowMode: shadow }; }
    const cursor = (await client.query("SELECT last_run_id FROM reconciliation_coordinator_state WHERE singleton")).rows[0]?.last_run_id ?? null;
    // Finish every current source index before comparing any context. An incompletely indexed
    // document could contain a competing candidate and must never be treated as absent.
    const dirty = (await client.query(`SELECT s.* FROM current_reconciliation_source_inputs s LEFT JOIN reconciliation_source_index_state i USING(source_document_id)
      WHERE i.source_document_id IS NULL OR i.source_input_sha256<>s.input_sha256 OR NOT i.indexing_complete
      ORDER BY s.ingestion_run_id LIMIT 1`)).rows[0];
    if (dirty) { const result = await indexSourceStep(client, dirty); await client.query("COMMIT"); return { ...result, shadowMode: shadow }; }
    const nextRunSql = `SELECT s.* FROM current_reconciliation_source_inputs s WHERE
      ($1::uuid IS NULL OR s.ingestion_run_id>$1) ORDER BY s.ingestion_run_id LIMIT 1`;
    let run = (await client.query(nextRunSql, [cursor])).rows[0];
    if (!run && cursor) run = (await client.query(nextRunSql, [null])).rows[0];
    if (!run) { await client.query("COMMIT"); return { status: "idle", shadowMode: shadow }; }
    const runId = String(run.ingestion_run_id); const sourceId = String(run.source_document_id);
    await client.query("UPDATE reconciliation_coordinator_state SET last_run_id=$1,updated_at=clock_timestamp() WHERE singleton", [runId]);
    const state = (await client.query("SELECT after_context_sha256 FROM reconciliation_source_index_state WHERE source_document_id=$1", [sourceId])).rows[0];
    const contextSql = `SELECT context_sha256,context_json FROM reconciliation_candidate_match_inputs WHERE source_document_id=$1 AND source_input_sha256=$2
      AND current_generation AND($3::text IS NULL OR context_sha256>$3) ORDER BY context_sha256 LIMIT 1`;
    let context = (await client.query(contextSql, [sourceId, run.input_sha256, state?.after_context_sha256 ?? null])).rows[0];
    if (!context && state?.after_context_sha256) context = (await client.query(contextSql, [sourceId, run.input_sha256, null])).rows[0];
    if (!context) { await client.query("COMMIT"); return { status: "idle", ingestionRunId: runId, shadowMode: shadow }; }
    await client.query("UPDATE reconciliation_source_index_state SET after_context_sha256=$2,updated_at=clock_timestamp() WHERE source_document_id=$1", [sourceId, context.context_sha256]);
    const indexed = (await client.query(`SELECT i.candidate_id,i.source_document_id,i.source_input_sha256,i.current_generation FROM reconciliation_candidate_match_inputs i
      JOIN current_reconciliation_source_inputs s ON s.source_document_id=i.source_document_id AND s.input_sha256=i.source_input_sha256
      WHERE i.context_sha256=$1 ORDER BY i.candidate_id LIMIT 1001`, [context.context_sha256])).rows;
    const sourceDocumentIds = [...new Set(indexed.map((row) => String(row.source_document_id)))].sort();
    const humanSequence = (await client.query(`SELECT coalesce(max(sequence),0)::text AS sequence FROM reconciliation_match_decisions WHERE actor_topomare_user_id IS NOT NULL
      AND(left_candidate_id=ANY($1::uuid[]) OR right_candidate_id=ANY($1::uuid[]))`, [indexed.map((row) => row.candidate_id)])).rows[0]?.sequence;
    const fingerprint = evidenceHash({ contextSha256: context.context_sha256, inputs: indexed.map((row) => [row.candidate_id, row.source_input_sha256]), humanSequence });
    const prior = (await client.query(`SELECT id FROM reconciliation_run_receipts WHERE ingestion_run_id=$1 AND context_sha256=$2 AND input_sha256=$3 AND shadow_mode=$4`,
      [runId, context.context_sha256, fingerprint, shadow])).rows[0];
    if (prior) { await client.query("COMMIT"); return { status: "unchanged", ingestionRunId: runId, context: context.context_json, shadowMode: shadow }; }
    const service = new ReconciliationService(pool);
    let result: Record<string, unknown>;
    // A savepoint retains a visible bounded failure receipt while rolling back partial candidate evidence.
    await client.query("SAVEPOINT reconcile_source");
    try {
      if (indexed.length > 1000) throw new EvidenceReviewError(400, "matching_context_limit", "This complete hierarchy context exceeds 1000 candidates; narrow its source hierarchy before automatic matching");
      result = await service.matchCandidateContext(client, { requestId: randomUUID(), sourceDocumentIds,
        candidateIds: indexed.filter((row) => row.current_generation).map((row) => String(row.candidate_id)),
        previousCandidateIds: indexed.filter((row) => !row.current_generation).map((row) => String(row.candidate_id)), applyUniqueMatches: !shadow });
      await client.query("RELEASE SAVEPOINT reconcile_source");
    } catch (error) {
      await client.query("ROLLBACK TO SAVEPOINT reconcile_source");
      if (!(error instanceof EvidenceReviewError)) throw error;
      result = { blocked: true, code: error.code, message: error.message };
    }
    await client.query(`INSERT INTO reconciliation_run_receipts(ingestion_run_id,context_sha256,context_json,input_sha256,shadow_mode,result_json)
      VALUES($1,$2,$3::jsonb,$4,$5,$6::jsonb)`, [runId, context.context_sha256, JSON.stringify(context.context_json), fingerprint, shadow, JSON.stringify(result)]);
    await client.query("COMMIT");
    return { status: result.blocked ? "blocked" : shadow ? "shadow_evaluated" : "reconciled", ingestionRunId: runId, context: context.context_json, shadowMode: shadow, result };
  } catch (error) { await client.query("ROLLBACK").catch(() => undefined); throw error; }
  finally { client.release(); }
}

export interface SourceReviewReadiness {
  sourceDocumentId: string; totalSubjects: number; checkedSubjects: number; currentApproved: number;
  pending: number; stale: number; blocked: number; unclusteredCandidates: number; truncated: boolean; complete: boolean;
  currentApprovedPublishable: number; pendingPublication: number; submitted: number; publicationComplete: boolean;
  pendingEvidenceImports: number; uninterpretedEvidenceItems: number;
}
export interface SourceReviewReadinessCursor { generationSha256: string; afterSubjectId: string }
export interface SourceReviewReadinessPage {
  sources: SourceReviewReadiness[]; generationSha256: string; nextAfterSubjectId: string | null; restarted: boolean;
}
export function finishSourceReviewReadiness(summary: SourceReviewReadiness): SourceReviewReadiness {
  summary.truncated = summary.checkedSubjects !== summary.totalSubjects;
  summary.complete = !summary.truncated && summary.pending === 0 && summary.stale === 0 && summary.blocked === 0 && summary.unclusteredCandidates === 0 && summary.pendingEvidenceImports === 0 && summary.uninterpretedEvidenceItems === 0;
  summary.publicationComplete = summary.complete && summary.pendingPublication === 0;
  return summary;
}

/** A stable cursor visits at most 500 subject heads and yields between subjects
 * after four seconds. Before/after generations prevent combining different states. */
export async function sourceReviewReadinessPage(client: EvidenceClient, sourceDocumentIds: string[], cursor?: SourceReviewReadinessCursor): Promise<SourceReviewReadinessPage> {
  z.array(z.string().uuid()).max(100).parse(sourceDocumentIds);
  if (cursor) z.object({ generationSha256: z.string().regex(/^[a-f0-9]{64}$/), afterSubjectId: z.string().uuid() }).strict().parse(cursor);
  const started = Date.now(); const generationSha256 = await sourceReviewGeneration(client);
  const restarted = Boolean(cursor && cursor.generationSha256 !== generationSha256);
  const afterSubjectId = restarted ? null : cursor?.afterSubjectId ?? null;
  const totals = (await client.query(`WITH heads AS(SELECT DISTINCT ON(subject_id) subject_id,source_document_ids,payload_json FROM review_subject_revisions ORDER BY subject_id,revision DESC),
    latest AS(SELECT h.* FROM heads h JOIN review_subjects s ON s.id=h.subject_id WHERE s.subject_kind<>'reconciliation' OR h.payload_json->>'state'='active')
    SELECT d.id,count(DISTINCT l.subject_id)::int AS total,
    (SELECT count(*)::int FROM candidate_entities c WHERE c.source_document_id=d.id
      AND c.ingestion_run_id=(SELECT r.id FROM ingestion_runs r WHERE r.source_document_id=d.id AND r.status='completed' ORDER BY r.created_at DESC,r.id DESC LIMIT 1)
      AND NOT EXISTS(SELECT 1 FROM current_reconciliation_memberships m WHERE m.candidate_id=c.id)
      AND NOT EXISTS(SELECT 1 FROM catalog_proposal_snapshots s WHERE s.candidate_entity_id=c.id)
      AND NOT EXISTS(SELECT 1 FROM codex_candidate_decision_proposals p WHERE p.candidate_entity_id=c.id AND p.status='applied')) AS unclustered,
    (SELECT count(*)::int FROM extraction_artifacts a WHERE a.ingestion_run_id=(SELECT r.id FROM ingestion_runs r WHERE r.source_document_id=d.id AND r.status='completed' ORDER BY r.created_at DESC,r.id DESC LIMIT 1)
      AND a.artifact_type IN('topo_hypothesis_v1','topo_match_hypothesis_v1','access_map_hypothesis_v1','guidebook_observations_v1','legend_hypotheses_v1','coordinate_observations_v1','qr_observations_v1','qr_capture_observation_v1','printed_coordinates_v1')
      AND (coalesce(jsonb_array_length(a.payload->'features'),0)>0 OR coalesce(jsonb_array_length(a.payload->'matches'),0)>0 OR coalesce(jsonb_array_length(a.payload->'items'),0)>0
        OR coalesce(jsonb_array_length(a.payload->'observations'),0)>0 OR coalesce(jsonb_array_length(a.payload->'qrCodes'),0)>0 OR a.payload ? 'coordinates')
      AND NOT EXISTS(SELECT 1 FROM place_evidence_items i WHERE i.extraction_artifact_id=a.id)
      AND NOT EXISTS(SELECT 1 FROM evidence_citations c JOIN review_subject_revisions r ON c.id=ANY(r.citation_ids) WHERE c.extraction_artifact_id=a.id)) AS pending_imports,
    (SELECT count(*)::int FROM place_evidence_items i LEFT JOIN extraction_artifacts a ON a.id=i.extraction_artifact_id WHERE i.source_document_id=d.id
      AND (a.id IS NULL OR a.ingestion_run_id=(SELECT r.id FROM ingestion_runs r WHERE r.source_document_id=d.id AND r.status='completed' ORDER BY r.created_at DESC,r.id DESC LIMIT 1))
      AND NOT EXISTS(SELECT 1 FROM place_interpretation_revision_items b WHERE b.item_id=i.id)) AS uninterpreted_items
    FROM source_documents d LEFT JOIN latest l ON d.id=ANY(l.source_document_ids) WHERE d.id=ANY($1::uuid[]) GROUP BY d.id`, [sourceDocumentIds])).rows;
  const summaries = new Map(totals.map((row) => [String(row.id), { sourceDocumentId: String(row.id), totalSubjects: Number(row.total), checkedSubjects: 0,
    currentApproved: 0, pending: 0, stale: 0, blocked: 0, unclusteredCandidates: Number(row.unclustered), truncated: false, complete: false,
    currentApprovedPublishable: 0, pendingPublication: 0, submitted: 0, publicationComplete: false,
    pendingEvidenceImports: Number(row.pending_imports), uninterpretedEvidenceItems: Number(row.uninterpreted_items) }]));
  const ids = (await client.query(`SELECT subject_id FROM(SELECT DISTINCT ON(subject_id) subject_id,source_document_ids,payload_json FROM review_subject_revisions ORDER BY subject_id,revision DESC) r
    JOIN review_subjects s ON s.id=r.subject_id WHERE source_document_ids && $1::uuid[] AND(s.subject_kind<>'reconciliation' OR r.payload_json->>'state'='active')
      AND($2::uuid IS NULL OR subject_id>$2) ORDER BY subject_id LIMIT 501`, [sourceDocumentIds, afterSubjectId])).rows;
  const receipts = (await client.query(`SELECT p.subject_id,p.final_stamp_id,r.central_state FROM catalog_subject_publication_snapshots p
    JOIN LATERAL(SELECT central_state FROM catalog_subject_publication_receipts WHERE snapshot_id=p.id ORDER BY created_at DESC,id DESC LIMIT 1) r ON true
    WHERE p.subject_id=ANY($1::uuid[])`, [ids.map((row) => row.subject_id)])).rows;
  const publicationKinds = new Set(["reconciliation", "topo_mapping", "access_map", "geographic_feature", "place_observation"]);
  let checked = 0;
  for (const row of ids.slice(0, 500)) {
    const subject = await loadSubject(client, String(row.subject_id));
    const currentStamp = subject.stamp?.decision === "approve" && subject.stamp.revision === subject.revision && subject.stamp.dependencySha256 === subject.dependencySha256;
    for (const sourceId of subject.sourceDocumentIds) {
      const summary = summaries.get(sourceId); if (!summary) continue;
      summary.checkedSubjects += 1;
      if (subject.stale) summary.stale += 1;
      else if (subject.publicationIssues.length) summary.blocked += 1;
      else if (currentStamp) summary.currentApproved += 1;
      else summary.pending += 1;
      const acceptedInterpretation = subject.subjectKind === "place_observation" ? (subject.payload.observations as Array<{ disposition: string }>).some((item) => item.disposition === "accepted")
        : subject.subjectKind === "geographic_feature" ? subject.payload.disposition === "accepted" : true;
      const supportedEntity = subject.subjectKind !== "reconciliation" || ["area", "crag", "sector", "wall", "boulder", "boulder_problem", "sport_route", "multipitch_route", "pitch"].includes(String(subject.payload.entityType));
      if (!subject.stale && !subject.publicationIssues.length && currentStamp && publicationKinds.has(subject.subjectKind) && acceptedInterpretation && supportedEntity) {
        summary.currentApprovedPublishable += 1;
        if (receipts.some((receipt) => receipt.subject_id === subject.subjectId && receipt.final_stamp_id === subject.stamp!.id && ["SUBMITTED", "IN_REVIEW", "ACCEPTED"].includes(String(receipt.central_state)))) summary.submitted += 1;
        else summary.pendingPublication += 1;
      }
    }
    checked += 1;
    if (Date.now() - started >= 4000) break;
  }
  if (generationSha256 !== await sourceReviewGeneration(client)) {
    throw new EvidenceReviewError(409, "readiness_generation_changed", "Source review evidence changed while readiness was being inspected");
  }
  return { sources: [...summaries.values()].map(finishSourceReviewReadiness), generationSha256, restarted,
    nextAfterSubjectId: checked < ids.length ? String(ids[checked - 1]!.subject_id) : null };
}

/** One conservative page for synchronous consumers; dashboards use the coalesced
 * continuation cache to finish sources larger than a single bounded page. */
export async function sourceReviewReadiness(client: EvidenceClient, sourceDocumentIds: string[]): Promise<SourceReviewReadiness[]> {
  return (await sourceReviewReadinessPage(client, sourceDocumentIds)).sources;
}
