import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { EvidenceReviewError, assertEvidenceCitations, evidenceOperation, evidenceRow, registerEvidenceCitation } from "../evidenceReviewStore.js";
import { ReconciliationService, reconciliationInternals } from "../reconciliationService.js";
import { ReviewSubjectService } from "../reviewSubjectService.js";
import { collectBibliographyEvidence } from "../sourceBibliography.js";
import { workspaceActorForRequest } from "../workspaceFacade.js";
import type { WorkspaceActor } from "../workspaceAuthorization.js";

export const EvidencePaginationSchema = z.object({ limit: z.coerce.number().int().min(1).max(100).default(50), offset: z.coerce.number().int().nonnegative().default(0) });
export function evidenceActor(request: FastifyRequest): WorkspaceActor {
  const actor = workspaceActorForRequest(request);
  if (!actor) throw new EvidenceReviewError(403, "workspace_identity_required", "Evidence actions require the authorized Platform browser session");
  return actor;
}
export function evidenceHandler(handler: (request: FastifyRequest, reply: FastifyReply) => Promise<unknown>) {
  return async (request: FastifyRequest, reply: FastifyReply): Promise<unknown> => {
    try { return await handler(request, reply); }
    catch (error) {
      if(error && typeof error==='object' && 'code' in error && ['40P01','40001','55P03'].includes(String(error.code)))
        return reply.code(409).send({error:'concurrent_review_change',message:'Evidence changed during review; reload and try again'});
      if (error instanceof EvidenceReviewError) return reply.code(error.statusCode).send({ error: error.code, message: error.message,...(error.details??{}) });
      if (error instanceof z.ZodError) return reply.code(400).send({ error: "invalid_evidence_request", issues: error.issues });
      throw error;
    }
  };
}
export function evidenceId(request: FastifyRequest): string { return z.object({ id: z.string().uuid() }).parse(request.params).id; }

export async function registerReconciliationRoutes(app: FastifyInstance): Promise<void> {
  const service = new ReconciliationService(pool); const subjects = new ReviewSubjectService(pool);
  const prefix = "/api/internal/reconciliation";
  app.get(`${prefix}/clusters`, evidenceHandler(async (request) => {
    const { limit, offset, sourceDocumentId } = EvidencePaginationSchema.extend({ sourceDocumentId: z.string().uuid().optional() }).parse(request.query);
    const rows = (await pool.query(`SELECT c.id AS "subjectId",'reconciliation'::text AS "subjectKind",c.entity_type AS "entityType",r.revision,
      r.payload_json->>'state' AS state,r.payload_json->'selectedValues' AS "selectedValues",(r.payload_json->>'identityReviewRequired')::boolean AS "identityReviewRequired",
      r.source_document_ids AS "sourceDocumentIds",r.created_at AS "createdAt",CASE WHEN s.decision='approve' THEN s.id END AS "stampId"
      FROM reconciliation_clusters c JOIN LATERAL(SELECT * FROM review_subject_revisions WHERE subject_id=c.id ORDER BY revision DESC LIMIT 1) r ON true
      LEFT JOIN LATERAL(SELECT id,decision FROM review_subject_stamps WHERE subject_id=c.id AND revision=r.revision ORDER BY sequence DESC LIMIT 1) s ON true
      WHERE ($1::uuid IS NULL OR $1=ANY(r.source_document_ids)) ORDER BY c.created_at DESC,c.id LIMIT $2 OFFSET $3`, [sourceDocumentId ?? null, limit, offset])).rows;
    return { clusters: rows, limit, offset };
  }));
  app.get(`${prefix}/clusters/:id`, evidenceHandler(async (request) => {
    const id = evidenceId(request); const subject = await subjects.get(id);
    if (subject.subjectKind !== "reconciliation") throw new EvidenceReviewError(404, "cluster_not_found", "Reconciliation cluster does not exist");
    const client = await pool.connect();
    try {
      const members = await reconciliationInternals.candidates(client, subject.payload.memberCandidateIds as string[]);
      const citations = (await client.query("SELECT id,citation_json AS citation FROM evidence_citations WHERE id=ANY($1::text[])", [subject.citationIds])).rows;
      const lineage = (await client.query("SELECT * FROM reconciliation_lineage_events WHERE predecessor_cluster_id=$1 OR successor_cluster_id=$1 ORDER BY created_at DESC LIMIT 100", [id])).rows;
      return { ...subject, members, citations, lineage, protectedHistory: await reconciliationInternals.protectedCluster(client, id) };
    } finally { client.release(); }
  }));
  app.post(`${prefix}/clusters`, evidenceHandler(async (request) => service.create(evidenceActor(request), request.body)));
  app.post(`${prefix}/merge`, evidenceHandler(async (request) => service.merge(evidenceActor(request), request.body)));
  app.post(`${prefix}/clusters/:id/split`, evidenceHandler(async (request) => service.split(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/clusters/:id/refresh`, evidenceHandler(async (request) => service.refresh(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/clusters/:id/override`, evidenceHandler(async (request) => service.override(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/candidates/:id/identity`, evidenceHandler(async (request) => service.identity(evidenceActor(request), evidenceId(request), request.body)));
  app.get(`${prefix}/candidates/:id/identity`, evidenceHandler(async (request) => {
    const candidate = (await reconciliationInternals.candidates(pool, [evidenceId(request)]))[0]!;
    return { candidate, citations: candidate.citations };
  }));
  app.post(`${prefix}/match`, evidenceHandler(async (request) => service.match(evidenceActor(request), request.body)));
  app.get(`${prefix}/matches`, evidenceHandler(async (request) => {
    const { limit, offset, sourceDocumentId } = EvidencePaginationSchema.extend({ sourceDocumentId: z.string().uuid().optional() }).parse(request.query);
    return { matches: (await pool.query(`SELECT * FROM (SELECT DISTINCT ON(least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id))
      id AS "matchId",left_candidate_id AS "leftCandidateId",right_candidate_id AS "rightCandidateId",status,basis,detail_json AS detail,created_at AS "createdAt",sequence
      FROM reconciliation_match_decisions ORDER BY least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id),sequence DESC) d
      WHERE ($3::uuid IS NULL OR EXISTS (SELECT 1 FROM candidate_entities c WHERE c.source_document_id=$3
        AND c.id IN (d."leftCandidateId",d."rightCandidateId")))
      ORDER BY sequence DESC LIMIT $1 OFFSET $2`, [limit, offset, sourceDocumentId ?? null])).rows, limit, offset };
  }));
  app.get(`${prefix}/runs`, evidenceHandler(async (request) => {
    const { limit, offset, sourceDocumentId } = EvidencePaginationSchema.extend({ sourceDocumentId: z.string().uuid().optional() }).parse(request.query);
    const runs = (await pool.query(`SELECT q.id,q.ingestion_run_id AS "ingestionRunId",r.source_document_id AS "sourceDocumentId",q.context_json AS context,
      q.shadow_mode AS "shadowMode",q.input_sha256 AS "inputSha256",q.created_at AS "createdAt",coalesce((q.result_json->>'blocked')::boolean,false) AS blocked,
      q.result_json->>'code' AS code,q.result_json->>'message' AS message,coalesce(jsonb_array_length(q.result_json->'clusters'),0) AS "clusterCount",
      coalesce(jsonb_array_length(q.result_json->'matches'),0) AS "matchCount",q.result_json->'reviewNeeded' AS "reviewNeeded"
      FROM reconciliation_run_receipts q JOIN ingestion_runs r ON r.id=q.ingestion_run_id WHERE($1::uuid IS NULL OR r.source_document_id=$1)
      ORDER BY q.created_at DESC,q.id LIMIT $2 OFFSET $3`, [sourceDocumentId ?? null, limit, offset])).rows;
    const indexing = (await pool.query(`SELECT count(*)::int AS "currentSources",count(*) FILTER(WHERE i.indexing_complete AND i.source_input_sha256=s.input_sha256)::int AS "readySources"
      FROM current_reconciliation_source_inputs s LEFT JOIN reconciliation_source_index_state i USING(source_document_id)
      WHERE($1::uuid IS NULL OR s.source_document_id=$1)`, [sourceDocumentId ?? null])).rows[0];
    return { runs, indexing, limit, offset };
  }));
  app.post(`${prefix}/matches/:id/review`, evidenceHandler(async (request) => service.reviewMatch(evidenceActor(request), evidenceId(request), request.body)));
  app.get(`${prefix}/matches/:id`, evidenceHandler(async (request) => {
    const id = evidenceId(request);
    const match = evidenceRow((await pool.query("SELECT * FROM reconciliation_match_decisions WHERE id=$1", [id])).rows);
    const candidates = await reconciliationInternals.candidates(pool, [String(match.left_candidate_id), String(match.right_candidate_id)]);
    const recordedIdentitySha256 = (match.detail_json as Record<string, unknown>).identitySha256;
    const currentIdentitySha256 = reconciliationInternals.identityFingerprint(candidates[0]!, candidates[1]!);
    const superseded = (await pool.query(`SELECT 1 FROM candidate_entities c WHERE c.id=ANY($1::uuid[]) AND c.ingestion_run_id<>
      (SELECT id FROM ingestion_runs WHERE source_document_id=c.source_document_id AND status='completed' ORDER BY created_at DESC,id DESC LIMIT 1) LIMIT 1`, [candidates.map((candidate) => candidate.id)])).rows.length > 0;
    const memberships = (await pool.query("SELECT candidate_id,cluster_id FROM current_reconciliation_memberships WHERE candidate_id=ANY($1::uuid[])", [candidates.map((candidate) => candidate.id)])).rows;
    const clusters = [];
    for (const clusterId of [...new Set(memberships.map((row) => String(row.cluster_id)))]) {
      const subject = await subjects.get(clusterId);
      clusters.push({ clusterId, revision: subject.revision, protectedHistory: await reconciliationInternals.protectedCluster(pool, clusterId),
        candidateIds: memberships.filter((row) => row.cluster_id === clusterId).map((row) => String(row.candidate_id)) });
    }
    const citationIds = [...new Set(candidates.flatMap((candidate) => candidate.citationIds))];
    const citations = (await pool.query("SELECT id,citation_json AS citation FROM evidence_citations WHERE id=ANY($1::text[])", [citationIds])).rows;
    return { matchId: id, status: match.status, basis: match.basis, detail: match.detail_json, candidates, citations, clusters,
      recordedIdentitySha256, currentIdentitySha256, stale: superseded || recordedIdentitySha256 !== currentIdentitySha256 };
  }));
  app.post(`${prefix}/backfill`, evidenceHandler(async (request) => service.backfill(evidenceActor(request), request.body)));
  app.get("/api/internal/source-works", evidenceHandler(async (request) => {
    const { limit, offset } = EvidencePaginationSchema.parse(request.query);
    return { sourceWorks: (await pool.query("SELECT id,title,publisher,authors_json AS authors,created_at AS \"createdAt\" FROM source_works ORDER BY created_at DESC,id LIMIT $1 OFFSET $2", [limit, offset])).rows, limit, offset };
  }));
  app.post("/api/internal/source-works", evidenceHandler(async (request) => service.sourceWork(evidenceActor(request), request.body)));
  app.get("/api/internal/source-works/documents", evidenceHandler(async (request) => {
    const { limit, offset } = EvidencePaginationSchema.parse(request.query);
    return { documents: (await pool.query(`SELECT id,original_filename AS "originalFilename",sha256,source_kind AS "sourceKind"
      FROM source_documents ORDER BY created_at DESC,id LIMIT $1 OFFSET $2`, [limit, offset])).rows, limit, offset };
  }));
  app.get("/api/internal/source-works/documents/:id", evidenceHandler(async (request) => {
    const id = evidenceId(request);
    const document = evidenceRow((await pool.query("SELECT id,original_filename AS \"originalFilename\",sha256,source_kind AS \"sourceKind\" FROM source_documents WHERE id=$1", [id])).rows);
    const assertions = (await pool.query("SELECT * FROM source_edition_assertions WHERE source_document_id=$1 ORDER BY revision DESC LIMIT 100", [id])).rows;
    const observations = (await pool.query("SELECT * FROM source_bibliography_observations WHERE source_document_id=$1 ORDER BY created_at DESC LIMIT 100", [id])).rows;
    const citations = (await pool.query("SELECT id,citation_json AS citation FROM evidence_citations WHERE source_document_id=$1 ORDER BY id LIMIT 100", [id])).rows;
    return { document, assertions, observations, citations };
  }));
  app.post("/api/internal/source-works/documents/:id/editions", evidenceHandler(async (request) => service.edition(evidenceActor(request), evidenceId(request), request.body)));
  app.post("/api/internal/source-works/documents/:id/extract-bibliography", evidenceHandler(async (request) => {
    const actor = evidenceActor(request); const documentId = evidenceId(request);
    const input = z.object({ requestId: z.string().uuid() }).strict().parse(request.body);
    return evidenceOperation(pool, actor, `source.bibliography.extract:${documentId}`, input, async (client) => {
      const run = evidenceRow((await client.query("SELECT id FROM ingestion_runs WHERE source_document_id=$1 AND status='completed' ORDER BY created_at DESC,id DESC LIMIT 1", [documentId])).rows);
      return { observations: await collectBibliographyEvidence(client, String(run.id)) };
    });
  }));
  app.post("/api/internal/source-works/documents/:id/citations", evidenceHandler(async (request) => {
    const actor = evidenceActor(request); const documentId = evidenceId(request);
    const input = z.object({ requestId: z.string().uuid(), sourcePageId: z.string().uuid().optional(), extractionArtifactId: z.string().uuid().optional(),
      citation: z.object({ sourceText: z.string().max(16000).optional(), sourceLocator: z.record(z.unknown()),
        boundingBox: z.object({ x: z.number().min(0).max(1),y: z.number().min(0).max(1),width: z.number().min(0).max(1),height: z.number().min(0).max(1) }).strict().optional() }).strict()
    }).strict().parse(request.body);
    return evidenceOperation(pool, actor, `source.citation:${documentId}`, input, async (client) => ({ citationId: await registerEvidenceCitation(client,
      { sourceDocumentId: documentId, citation: input.citation, ...(input.sourcePageId ? { sourcePageId: input.sourcePageId } : {}), ...(input.extractionArtifactId ? { extractionArtifactId: input.extractionArtifactId } : {}) }) }));
  }));
  app.post("/api/internal/source-works/documents/:id/bibliography", evidenceHandler(async (request) => {
    const actor = evidenceActor(request); const documentId = evidenceId(request);
    const input = z.object({ requestId: z.string().uuid(), payload: z.object({ title: z.string().min(1).max(4000), publisher: z.string().max(4000).optional(),
      authors: z.array(z.string().min(1).max(4000)).max(50).default([]), editionLabel: z.string().max(4000).optional(), dateText: z.string().max(1000).optional() }).strict(), citationIds: z.array(z.string().min(1).max(4000)).min(1).max(100) }).strict().parse(request.body);
    return evidenceOperation(pool, actor, `source.bibliography:${documentId}`, input, async (client) => {
      await assertEvidenceCitations(client, input.citationIds, [documentId]);
      return evidenceRow((await client.query(`INSERT INTO source_bibliography_observations(source_document_id,payload_json,citation_ids,origin)
        VALUES($1,$2::jsonb,$3,'human_corrected') RETURNING id`, [documentId, JSON.stringify(input.payload), input.citationIds])).rows);
    });
  }));
  app.get("/api/internal/priority-policies", evidenceHandler(async (request) => {
    const { limit, offset } = EvidencePaginationSchema.parse(request.query);
    return { policies: (await pool.query(`SELECT id,policy_id AS "policyId",version,active,location_path AS "locationPath",entity_type AS "entityType",field_name AS field,
      source_work_ids AS "sourceWorkIds",reason,created_at AS "createdAt" FROM source_priority_policy_versions ORDER BY created_at DESC,id LIMIT $1 OFFSET $2`, [limit, offset])).rows, limit, offset };
  }));
  app.post("/api/internal/priority-policies", evidenceHandler(async (request) => service.priorityPolicy(evidenceActor(request), request.body)));
}
