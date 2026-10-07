import type { FastifyInstance } from "fastify";
import { z } from "zod";
import { ReviewSubjectKindSchema } from "@topomare/rockingest-core";
import { pool } from "../db.js";
import { evidenceRow } from "../evidenceReviewStore.js";
import { PlaceEvidenceService } from "../placeEvidenceService.js";
import { listPlaceEvidenceItems } from "../placeEvidenceReads.js";
import { ReviewSubjectService } from "../reviewSubjectService.js";
import { compareSubjectPlaceObservations } from "../placeObservationComparisons.js";
import { EvidencePaginationSchema, evidenceActor, evidenceHandler, evidenceId } from "./reconciliation.js";

export async function registerPlaceEvidenceRoutes(app: FastifyInstance): Promise<void> {
  const subjects = new ReviewSubjectService(pool); const evidence = new PlaceEvidenceService(pool);
  const prefix = "/api/internal/evidence";
  app.get(`${prefix}/subjects`, evidenceHandler(async (request) => {
    const { limit, offset, subjectKind, sourceDocumentId } = EvidencePaginationSchema.extend({ subjectKind: ReviewSubjectKindSchema.optional(), sourceDocumentId: z.string().uuid().optional() }).parse(request.query);
    const rows = (await pool.query(`SELECT s.id AS "subjectId",s.subject_kind AS "subjectKind",r.revision,
      jsonb_build_object('schemaVersion',r.payload_json->'schemaVersion','state',r.payload_json->'state','assetSubjectId',r.payload_json->'assetSubjectId',
        'label',left(CASE s.subject_kind WHEN 'geographic_feature' THEN r.payload_json->>'label'
          WHEN 'topo_asset' THEN coalesce(nullif(r.payload_json#>>'{usageDeclaration,description}',''),r.payload_json->>'assetId')
          WHEN 'legend' THEN concat_ws(' · ',nullif(r.payload_json->>'section',''),r.payload_json->>'sourceWorkId')
          WHEN 'place_observation' THEN concat_ws(' · ',nullif(r.payload_json#>>'{observations,0,subjectName}',''),r.payload_json#>>'{observations,0,sourceWording}')
          ELSE coalesce(r.payload_json#>>'{selectedValues,name}',r.payload_json->>'assetSubjectId',s.subject_kind) END,240),
        'selectedValues',r.payload_json->'selectedValues','featureCount',jsonb_array_length(COALESCE(r.payload_json->'features','[]'::jsonb)),
        'observationCount',jsonb_array_length(COALESCE(r.payload_json->'observations','[]'::jsonb))) AS summary,
      r.source_document_ids AS "sourceDocumentIds",r.citation_ids AS "citationIds",r.dependency_sha256 AS "dependencySha256",r.created_at AS "createdAt"
      FROM review_subjects s JOIN LATERAL(SELECT * FROM review_subject_revisions WHERE subject_id=s.id ORDER BY revision DESC LIMIT 1) r ON true
      WHERE ($1::text IS NULL OR s.subject_kind=$1) AND ($2::uuid IS NULL OR $2=ANY(r.source_document_ids))
      ORDER BY s.created_at DESC,s.id LIMIT $3 OFFSET $4`, [subjectKind ?? null, sourceDocumentId ?? null, limit, offset])).rows;
    return { subjects: rows, limit, offset };
  }));
  app.post(`${prefix}/subjects`, { bodyLimit: 64 * 1024 * 1024 }, evidenceHandler(async (request) => subjects.create(evidenceActor(request), request.body)));
  app.get(`${prefix}/subjects/:id`, evidenceHandler(async (request) => {
    const subject = await subjects.get(evidenceId(request));
    const citations = (await pool.query("SELECT id,citation_json AS citation FROM evidence_citations WHERE id=ANY($1::text[])", [subject.citationIds])).rows;
    return { ...subject, citations };
  }));
  app.get(`${prefix}/subjects/:id/history`, evidenceHandler(async (request) => {
    const { limit, offset } = EvidencePaginationSchema.parse(request.query); return subjects.history(evidenceId(request), limit, offset);
  }));
  app.get(`${prefix}/subjects/:id/comparisons`, evidenceHandler(async (request) => {
    const client = await pool.connect();
    try { return await compareSubjectPlaceObservations(client, evidenceId(request), request.query); } finally { client.release(); }
  }));
  app.get(`${prefix}/subjects/:id/revisions/:revision`, evidenceHandler(async (request) => {
    const { id, revision } = z.object({ id: z.string().uuid(), revision: z.coerce.number().int().positive() }).parse(request.params);
    return subjects.revision(id, revision);
  }));
  app.post(`${prefix}/subjects/:id/revisions`, { bodyLimit: 64 * 1024 * 1024 }, evidenceHandler(async (request) => subjects.revise(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/subjects/:id/stamps`, evidenceHandler(async (request) => subjects.stamp(evidenceActor(request), evidenceId(request), request.body)));
  app.get(`${prefix}/artifacts`, evidenceHandler(async (request) => {
    const { limit, offset, sourceDocumentId } = EvidencePaginationSchema.extend({ sourceDocumentId: z.string().uuid() }).parse(request.query);
    return { artifacts: (await pool.query(`SELECT a.id,a.artifact_type AS "artifactType",a.source_page_id AS "sourcePageId",a.extractor_name AS "extractorName",a.extractor_version AS "extractorVersion",a.created_at AS "createdAt"
      FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id WHERE r.source_document_id=$1
      AND a.artifact_type IN ('topo_hypothesis_v1','topo_match_hypothesis_v1','access_map_hypothesis_v1','guidebook_observations_v1','legend_hypotheses_v1','visual_readings_v1','coordinate_observations_v1','qr_observations_v1','qr_capture_observation_v1','printed_coordinates_v1','affine_georeference_v1')
      ORDER BY a.created_at DESC,a.id LIMIT $2 OFFSET $3`, [sourceDocumentId, limit, offset])).rows, limit, offset };
  }));
  app.post(`${prefix}/artifacts/:id/import`, evidenceHandler(async (request) => evidence.importArtifact(evidenceActor(request), evidenceId(request), request.body)));
  app.get(`${prefix}/artifacts/:id`, evidenceHandler(async (request) => evidenceRow((await pool.query(`SELECT id,artifact_type AS "artifactType",source_page_id AS "sourcePageId",payload
    FROM extraction_artifacts WHERE id=$1 AND artifact_type IN('topo_hypothesis_v1','topo_match_hypothesis_v1','access_map_hypothesis_v1','guidebook_observations_v1','legend_hypotheses_v1','visual_readings_v1','coordinate_observations_v1','qr_observations_v1','qr_capture_observation_v1','printed_coordinates_v1','affine_georeference_v1')`, [evidenceId(request)])).rows)));
  app.get(`${prefix}/items`, evidenceHandler(async (request) => {
    const { limit, offset, sourceDocumentId } = EvidencePaginationSchema.extend({ sourceDocumentId: z.string().uuid() }).parse(request.query);
    return listPlaceEvidenceItems(pool, sourceDocumentId, limit, offset);
  }));
  app.post(`${prefix}/items/:id/coordinate-interpretation`, evidenceHandler(async (request) => evidence.createCoordinateInterpretation(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/items/:id/dismiss`, evidenceHandler(async (request) => evidence.dismissItem(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/subjects/:id/geographic-features`, evidenceHandler(async (request) => evidence.createGeographicFeatures(evidenceActor(request), evidenceId(request), request.body)));
  app.post(`${prefix}/subjects/:id/georeference-jobs`, evidenceHandler(async (request) => evidence.createGeoreferenceJob(evidenceActor(request), evidenceId(request), request.body)));
  app.get(`${prefix}/subjects/:id/georeference-jobs`, evidenceHandler(async (request) => {
    const { limit, offset } = EvidencePaginationSchema.parse(request.query);
    return { jobs: (await pool.query(`SELECT id,expected_revision AS "expectedRevision",request_json AS request,state,error_code AS "errorCode",artifact_id AS "artifactId",attempt_count AS "attemptCount",created_at AS "createdAt",completed_at AS "completedAt"
      FROM evidence_computation_jobs WHERE subject_id=$1 ORDER BY created_at DESC,id LIMIT $2 OFFSET $3`, [evidenceId(request), limit, offset])).rows, limit, offset };
  }));
  app.post(`${prefix}/subjects/:id/georeference-jobs/:jobId/import`, evidenceHandler(async (request) => {
    const { id, jobId } = z.object({ id: z.string().uuid(), jobId: z.string().uuid() }).parse(request.params);
    return evidence.importGeoreferenceJob(evidenceActor(request), id, jobId, request.body);
  }));
}
