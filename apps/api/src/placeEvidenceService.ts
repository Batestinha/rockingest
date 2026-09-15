import { randomUUID } from "node:crypto";
import { z } from "zod";
import { AccessMapPayloadSchema, GeoreferenceJobCreateSchema, SourceAssetReviewPayloadSchema, type ReviewDependency, type ReviewSubject } from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceHash, evidenceOperation, evidenceRow, registerEvidenceCitation, requireRevision, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import { appendSubjectRevision, assertCurrentSubjectStamp, createSubject, loadSubject } from "./reviewSubjectService.js";
import type { WorkspaceActor } from "./workspaceAuthorization.js";

const ArtifactImportSchema = z.object({ requestId: z.string().uuid(), assetSubjectId: z.string().uuid().optional(), assetStampId: z.string().uuid().optional() }).strict();
const JobImportSchema = z.object({ requestId: z.string().uuid(), expectedRevision: z.number().int().positive() }).strict();
const rawRecord = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
async function persistItem(client: EvidenceClient, input: { sourceDocumentId: string; sourcePageId: string | null; assetId: string | null;
  artifactId: string; kind: string; value: Record<string, unknown>; citationIds: string[] }): Promise<string> {
  const hash = evidenceHash(input.value);
  const existing = (await client.query("SELECT id FROM place_evidence_items WHERE source_document_id=$1 AND item_kind=$2 AND payload_sha256=$3", [input.sourceDocumentId, input.kind, hash])).rows[0];
  if (existing) return String(existing.id);
  const row = evidenceRow((await client.query(`INSERT INTO place_evidence_items(source_document_id,source_page_id,source_asset_id,extraction_artifact_id,item_kind,schema_version,payload_json,payload_sha256,citation_ids,origin)
    VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10) RETURNING id`, [input.sourceDocumentId, input.sourcePageId, input.assetId, input.artifactId,
    input.kind, String(input.value.schemaVersion ?? "rockingest-source-observation.v1"), JSON.stringify(input.value), hash, input.citationIds,
    input.value.runtimeReviewId || rawRecord(input.value.provenance).runtimeReviewId || String(input.value.origin ?? rawRecord(input.value.provenance).origin ?? "").startsWith("codex_") ? "codex_proposed" : "deterministic"])).rows);
  return String(row.id);
}
export class PlaceEvidenceService {
  constructor(private readonly pool: EvidencePool) {}
  async importArtifact(actor: WorkspaceActor, artifactId: string, raw: unknown): Promise<Record<string, unknown>> {
    const input = ArtifactImportSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `artifact.import:${artifactId}`, input, async (client) => {
      const artifact = evidenceRow((await client.query(`SELECT a.*,r.source_document_id FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id WHERE a.id=$1`, [artifactId])).rows);
      const ready = (await client.query("SELECT rockingest_page_adjudications_complete($1) AS ready", [artifact.ingestion_run_id])).rows[0];
      if (!ready?.ready) throw new EvidenceReviewError(409, "ocr_adjudications_pending", "Evidence import waits for every source page OCR adjudication");
      const value = rawRecord(artifact.payload);
      const sourceDocumentId = String(artifact.source_document_id);
      const sourcePageId = artifact.source_page_id ? String(artifact.source_page_id) : null;
      if (value.sourceDocumentId && value.sourceDocumentId !== sourceDocumentId) throw new EvidenceReviewError(400, "artifact_source_mismatch", "Artifact source locator is inconsistent");
      const citationId = await registerEvidenceCitation(client, { sourceDocumentId, sourcePageId, extractionArtifactId: artifactId,
        citation: { sourceLocator: { artifactType: artifact.artifact_type, extractorName: artifact.extractor_name, extractorVersion: artifact.extractor_version },
          ...(value.assetSha256 ? { assetSha256: value.assetSha256 } : {}) } });
      const citationIds = [citationId];
      let asset: ReviewSubject | undefined;
      if (input.assetSubjectId || input.assetStampId) {
        if (!input.assetSubjectId || !input.assetStampId) throw new EvidenceReviewError(400, "asset_stamp_required", "Select both the source asset subject and its exact Asset Stamp");
        asset = await assertCurrentSubjectStamp(client, input.assetSubjectId, input.assetStampId);
        const assetPayload = SourceAssetReviewPayloadSchema.parse(asset.payload);
        if (!asset.sourceDocumentIds.includes(sourceDocumentId) || (value.assetSha256 && value.assetSha256 !== assetPayload.sha256)) throw new EvidenceReviewError(400, "artifact_asset_mismatch", "Hypothesis must bind the stamped source raster");
      }
      const assetId = asset ? String(asset.payload.assetId) : value.assetId ? String(value.assetId) : value.sourceAssetId ? String(value.sourceAssetId) : null;
      const bindings: Array<{ id: string; disposition: "accepted" | "rejected" | "unresolved" }> = [];
      let subject: ReviewSubject | null = null;
      const observationSubjects: ReviewSubject[] = [];
      const dependencies: ReviewDependency[] = asset ? [{ subjectId: asset.subjectId, revision: asset.revision, stampId: input.assetStampId! }] : [];
      const kind = String(artifact.artifact_type);
      if (["topo_hypothesis_v1", "access_map_hypothesis_v1"].includes(kind)) {
        const features = z.array(z.record(z.unknown())).max(250).parse(value.features).map((feature) => ({ ...feature, citationIds, disposition: "unresolved" }));
        if (kind === "access_map_hypothesis_v1") {
          for (const feature of features) bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId, kind: "map_feature", value: feature, citationIds }), disposition: "unresolved" });
          for (const qr of z.array(z.record(z.unknown())).max(250).parse(value.qrCodes ?? [])) {
            bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId, kind: "qr", value: qr, citationIds }), disposition: "unresolved" });
            const location = rawRecord(qr.location ?? qr.coordinate ?? qr.parsedPayload);
            if (Object.keys(location).length) bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId, kind: "coordinate", value: location, citationIds }), disposition: "unresolved" });
          }
        }
        if (asset) subject = await createSubject(client, { subjectKind: kind === "topo_hypothesis_v1" ? "topo_mapping" : "access_map",
          payload: { schemaVersion: kind === "topo_hypothesis_v1" ? "rockingest-topo-mapping.v1" : "rockingest-access-map.v1",
            assetSubjectId: asset.subjectId, assetStampId: input.assetStampId!, ...(kind === "access_map_hypothesis_v1" ? { state: "image_only" } : {}), features },
          dependencies, sourceDocumentIds: [sourceDocumentId], citationIds, reason: `Imported ${kind} candidate evidence` });
      } else if (["guidebook_observations_v1", "legend_hypotheses_v1"].includes(kind)) {
        const edition = (await client.query("SELECT id,source_work_id FROM source_edition_assertions WHERE source_document_id=$1 ORDER BY revision DESC LIMIT 1", [sourceDocumentId])).rows[0];
        const observations = z.array(z.record(z.unknown())).max(250).parse(value.observations ?? value.items ?? []);
        const ready: Record<string, unknown>[] = [];
        for (const observed of observations) {
          const itemKind = String(observed.kind);
          if (!["attribute", "rating", "pictogram", "chart", "legend"].includes(itemKind)) throw new EvidenceReviewError(400, "unknown_place_evidence_kind", "Guidebook observations require a supported typed item");
          bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId, kind: itemKind, value: observed, citationIds }), disposition: "unresolved" });
          if (!edition) continue;
          const { regionId: region, cropSha256: crop, boundingBox: bounds, runtimeReviewId: reviewId, origin: originValue, provenance: sourceProvenance, ...fields } = observed;
          const originalProvenance = rawRecord(sourceProvenance);
          const regionId = region ?? originalProvenance.regionId;
          const cropSha256 = crop ?? originalProvenance.cropSha256;
          const boundingBox = bounds ?? originalProvenance.boundingBox;
          const runtimeReviewId = reviewId ?? originalProvenance.runtimeReviewId;
          const origin = originValue ?? originalProvenance.origin;
          const box = rawRecord(boundingBox);
          const provenance = { sourceDocumentId,
            sourceWorkId: String(edition.source_work_id), editionAssertionId: String(edition.id), ...(sourcePageId ? { sourcePageId } : {}),
            ...(assetId ? { assetId } : {}), extractionArtifactId: artifactId, extractionVersion: String(artifact.extractor_version ?? "unknown"),
            origin: runtimeReviewId || String(origin ?? "").startsWith("codex_") ? "codex_proposed" : "deterministic", citationIds,
            ...(originalProvenance.section ? { section: originalProvenance.section } : {}),
            ...(runtimeReviewId ? { runtimeReviewId } : {}), ...(regionId ? { regionId } : {}), ...(cropSha256 ? { cropSha256 } : {}),
            ...(boundingBox ? { boundingBox: Array.isArray(boundingBox) ? boundingBox : [box.x, box.y, box.width, box.height] } : {}) };
          if (edition && itemKind === "legend") {
            const symbols = z.array(z.record(z.unknown())).min(1).max(250).parse(fields.symbols).map((symbol) => ({ ...symbol, citationIds, disposition: "unresolved" }));
            const created = await createSubject(client, { subjectKind: "legend", payload: { schemaVersion: "rockingest-legend.v1", sourceWorkId: edition.source_work_id,
              editionAssertionId: edition.id, ...(fields.section ? { section: fields.section } : {}), symbols, provenance }, dependencies: [], sourceDocumentIds: [sourceDocumentId], citationIds, reason: "Imported source-scoped legend interpretation proposal" });
            observationSubjects.push(created);
            await client.query(`INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,'unresolved')`, [created.subjectId, created.revision, bindings.at(-1)!.id]);
          } else if (edition) ready.push({ ...fields, subjectName: typeof fields.subjectName === "string" && fields.subjectName.trim() ? fields.subjectName : null,
            disposition: "unresolved", provenance, _itemId: bindings.at(-1)!.id });
        }
        for (const observed of ready) {
          const { _itemId, ...fields } = observed;
          const observedSubject = await createSubject(client, { subjectKind: "place_observation", payload: { schemaVersion: "rockingest-place-observations.v1", observations: [fields] },
            dependencies: [], sourceDocumentIds: [sourceDocumentId], citationIds, reason: "Imported source-attributed guidebook observation" });
          observationSubjects.push(observedSubject);
          await client.query(`INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,$4)`,
            [observedSubject.subjectId, observedSubject.revision, _itemId, "unresolved"]);
        }
      } else if (["coordinate_observations_v1", "qr_observations_v1", "printed_coordinates_v1"].includes(kind)) {
        const observations = z.array(z.record(z.unknown())).max(250).parse(value.observations ?? value.items ?? [value]);
        for (const item of observations) bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId,
          kind: kind === "qr_observations_v1" ? "qr" : "coordinate", value: item, citationIds }), disposition: "unresolved" });
      } else throw new EvidenceReviewError(400, "unsupported_artifact_import", "This artifact remains in its specialized extraction workflow");
      if (subject) for (const binding of bindings) await client.query(`INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,$4)`, [subject.subjectId, subject.revision, binding.id, binding.disposition]);
      return { subject, subjects: observationSubjects, itemIds: bindings.map((binding) => binding.id), citationIds, issues: subject || observationSubjects.length ? [] : [["guidebook_observations_v1", "legend_hypotheses_v1"].includes(kind) ? "edition_confirmation_required" : "asset_stamp_or_typed_review_required"] };
    });
  }
  async createGeoreferenceJob(actor: WorkspaceActor, subjectId: string, raw: unknown): Promise<Record<string, unknown>> {
    const input = GeoreferenceJobCreateSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `georeference.request:${subjectId}`, input, async (client) => {
      const subject = await loadSubject(client, subjectId); requireRevision(subject.revision, input.expectedRevision);
      if (subject.stale || subject.subjectKind !== "access_map") throw new EvidenceReviewError(409, "stale_revision", "Reload the current access-map revision before computing geographic alignment");
      const map = AccessMapPayloadSchema.parse(subject.payload);
      const asset = await assertCurrentSubjectStamp(client, map.assetSubjectId, map.assetStampId);
      const image = SourceAssetReviewPayloadSchema.parse(asset.payload);
      if (input.assetId !== image.assetId || input.anchors.some((anchor) => anchor.pixel[0] > image.width || anchor.pixel[1] > image.height)) throw new EvidenceReviewError(400, "anchor_asset_mismatch", "All anchors must lie within the map's exact source raster");
      if (input.anchors.length > 64) throw new EvidenceReviewError(400, "anchor_limit", "Geographic alignment is bounded to 64 anchors");
      if (input.anchors.filter((anchor) => anchor.role === "fit").length < 3 || input.anchors.filter((anchor) => anchor.role === "check").length < 1) throw new EvidenceReviewError(400, "independent_check_required", "Provide three fitting anchors and at least one independent check");
      const pending = (await client.query("SELECT id FROM evidence_computation_jobs WHERE subject_id=$1 AND state IN ('queued','running') LIMIT 1", [subjectId])).rows[0];
      if (pending) throw new EvidenceReviewError(409, "computation_pending", "This map already has a queued or running alignment computation");
      const request = { assetId: input.assetId, anchors: input.anchors, sourcePrecisionMeters: input.sourcePrecisionMeters };
      return evidenceRow((await client.query(`INSERT INTO evidence_computation_jobs(kind,subject_id,expected_revision,request_json,requested_by_user_id)
        VALUES('affine_georeference',$1,$2,$3::jsonb,$4) RETURNING id,subject_id AS "subjectId",expected_revision AS "expectedRevision",state,created_at AS "createdAt"`,
      [subjectId, input.expectedRevision, JSON.stringify(request), actor.topomareUserId])).rows);
    });
  }
  async importGeoreferenceJob(actor: WorkspaceActor, subjectId: string, jobId: string, raw: unknown): Promise<ReviewSubject> {
    const input = JobImportSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `georeference.import:${subjectId}:${jobId}`, input, async (client) => {
      const subject = await loadSubject(client, subjectId); requireRevision(subject.revision, input.expectedRevision);
      const job = evidenceRow((await client.query(`SELECT j.*,a.payload FROM evidence_computation_jobs j LEFT JOIN extraction_artifacts a ON a.id=j.artifact_id
        WHERE j.id=$1 AND j.subject_id=$2`, [jobId, subjectId])).rows);
      requireRevision(subject.revision, Number(job.expected_revision));
      if (job.state !== "succeeded" || !job.artifact_id) throw new EvidenceReviewError(409, "computation_not_ready", "Alignment computation has not completed successfully");
      const payload = AccessMapPayloadSchema.parse(subject.payload);
      const rawGeo = rawRecord(rawRecord(job.payload).georeferencing);
      const georeferencing = { ...rawGeo, state: "georeference_proposed", computationArtifactId: String(job.artifact_id) };
      return appendSubjectRevision(client, subjectId, { expectedRevision: subject.revision, payload: { ...payload, state: "georeference_proposed", georeferencing },
        dependencies: subject.dependencies, sourceDocumentIds: subject.sourceDocumentIds, citationIds: subject.citationIds, reason: "Imported bounded affine alignment for human review", actor });
    });
  }
}

export const placeEvidenceInternals = { persistItem, ArtifactImportSchema, JobImportSchema };
