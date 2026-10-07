import { randomUUID } from "node:crypto";
import { z } from "zod";
import { AccessMapPayloadSchema, GeoreferenceJobCreateSchema, SourceAssetReviewPayloadSchema, type ReviewDependency, type ReviewSubject } from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceHash, evidenceOperation, evidenceRow, registerEvidenceCitation, requireRevision, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import { appendSubjectRevision, assertCurrentSubjectStamp, createSubject, loadSubject } from "./reviewSubjectService.js";
import { inspectSourceCoordinate } from "./sourceCoordinateEvidence.js";
import { prepareTopoMatchImport } from "./topoMatchEvidence.js";
import { prepareQrCaptureImport } from "./qrCaptureEvidence.js";
import { matchingVisualAssetDependencies } from "./visualInterpretationAssets.js";
import type { WorkspaceActor } from "./workspaceAuthorization.js";

const ArtifactImportSchema = z.object({ requestId: z.string().uuid(), assetSubjectId: z.string().uuid().optional(), assetStampId: z.string().uuid().optional() }).strict();
const JobImportSchema = z.object({ requestId: z.string().uuid(), expectedRevision: z.number().int().positive() }).strict();
const GeographicFeaturesSchema = z.object({ requestId: z.string().uuid(), expectedRevision: z.number().int().positive(), mapStampId: z.string().uuid(),
  featureIds: z.array(z.string().trim().min(1).max(4000)).min(1).max(250) }).strict();
const CoordinateInterpretationSchema = z.object({ requestId: z.string().uuid(), kind: z.enum(["parking", "trailhead", "access", "hazard"]),
  label: z.string().trim().min(1).max(4000), reason: z.string().trim().min(1).max(4000) }).strict();
const rawRecord = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
async function persistItem(client: EvidenceClient, input: { sourceDocumentId: string; sourcePageId: string | null; assetId: string | null;
  artifactId: string; kind: string; value: Record<string, unknown>; citationIds: string[] }): Promise<string> {
  // The identity digest binds the immutable locator as well as the untouched raw payload.
  // Older payload-only keys may be reused only for that same exact occurrence.
  const hash = evidenceHash({ schemaVersion: "rockingest-place-item-identity.v1", payload: input.value, sourceDocumentId: input.sourceDocumentId,
    sourcePageId: input.sourcePageId, assetId: input.assetId, extractionArtifactId: input.artifactId, itemKind: input.kind });
  const existing = (await client.query(`SELECT id FROM place_evidence_items WHERE source_document_id=$1 AND item_kind=$2 AND
    (payload_sha256=$3 OR(payload_sha256=$4 AND source_page_id IS NOT DISTINCT FROM $5::uuid AND source_asset_id IS NOT DISTINCT FROM $6::uuid AND extraction_artifact_id=$7)) LIMIT 1`,
  [input.sourceDocumentId, input.kind, hash, evidenceHash(input.value), input.sourcePageId, input.assetId, input.artifactId])).rows[0];
  if (existing) return String(existing.id);
  const row = evidenceRow((await client.query(`INSERT INTO place_evidence_items(source_document_id,source_page_id,source_asset_id,extraction_artifact_id,item_kind,schema_version,payload_json,payload_sha256,citation_ids,origin)
    VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10) RETURNING id`, [input.sourceDocumentId, input.sourcePageId, input.assetId, input.artifactId,
    input.kind, String(input.value.schemaVersion ?? "rockingest-source-observation.v1"), JSON.stringify(input.value), hash, input.citationIds,
    input.value.runtimeReviewId || rawRecord(input.value.provenance).runtimeReviewId || String(input.value.origin ?? rawRecord(input.value.provenance).origin ?? "").startsWith("codex_") ? "codex_proposed" : "deterministic"])).rows);
  return String(row.id);
}
async function interpretationItemIds(client: EvidenceClient, item: Record<string, unknown>): Promise<string[]> {
  const originalId = rawRecord(item.payload_json).originalQrEvidenceItemId;
  if (!originalId) return [String(item.id)];
  const parent = evidenceRow((await client.query("SELECT id FROM place_evidence_items WHERE id=$1 AND item_kind='qr' AND source_document_id=$2", [z.string().uuid().parse(originalId), item.source_document_id])).rows);
  return [String(item.id), String(parent.id)];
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
        if (!asset.sourceDocumentIds.includes(sourceDocumentId) || (value.assetId && value.assetId !== assetPayload.assetId) || (value.assetSha256 && value.assetSha256 !== assetPayload.sha256)) throw new EvidenceReviewError(400, "artifact_asset_mismatch", "Hypothesis must bind the stamped source raster");
      }
      const assetId = asset ? String(asset.payload.assetId) : value.assetId ? String(value.assetId) : value.sourceAssetId ? String(value.sourceAssetId) : null;
      const bindings: Array<{ id: string; disposition: "accepted" | "rejected" | "unresolved" }> = [];
      const separatelyReviewedItems = new Set<string>();
      let subject: ReviewSubject | null = null;
      const observationSubjects: ReviewSubject[] = [];
      const dependencies: ReviewDependency[] = asset ? [{ subjectId: asset.subjectId, revision: asset.revision, stampId: input.assetStampId! }] : [];
      const kind = String(artifact.artifact_type);
      if (kind === "qr_capture_observation_v1") {
        const captured = await prepareQrCaptureImport(client, artifact);
        citationIds.push(...captured.citationIds);
        const parentId = await persistItem(client, { sourceDocumentId, sourcePageId: captured.sourcePageId, assetId: captured.assetId,
          artifactId: captured.originalQrArtifactId, kind: "qr", value: captured.originalQr, citationIds: [captured.originalCitation] });
        const id = await persistItem(client, { sourceDocumentId, sourcePageId: captured.sourcePageId, assetId: captured.assetId, artifactId, kind: "coordinate",
          value: { ...captured.coordinate, originalQrEvidenceItemId: parentId }, citationIds: captured.citationIds });
        bindings.push({ id: parentId, disposition: "unresolved" }, { id, disposition: "unresolved" });
      } else if (kind === "topo_match_hypothesis_v1") {
        if (!asset) throw new EvidenceReviewError(400, "asset_stamp_required", "Select the exact source topo Asset Stamp before importing matching suggestions");
        const proposed = await prepareTopoMatchImport(client, artifact, asset);
        citationIds.push(...proposed.citationIds);
        subject = await createSubject(client, { subjectKind: "topo_mapping", payload: { schemaVersion: "rockingest-topo-mapping.v1",
          assetSubjectId: asset.subjectId, assetStampId: input.assetStampId!, matchHypothesisArtifactId: proposed.matchHypothesisArtifactId, features: proposed.features },
          dependencies, sourceDocumentIds: [sourceDocumentId], citationIds, reason: "Imported source-local route match suggestions for explicit human target selection" });
      } else if (["topo_hypothesis_v1", "access_map_hypothesis_v1"].includes(kind)) {
        const features = z.array(z.record(z.unknown())).max(250).parse(value.features).map((feature) => ({ ...feature, citationIds, disposition: "unresolved" }));
        if (kind === "access_map_hypothesis_v1") {
          for (const feature of features) bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId, kind: "map_feature", value: feature, citationIds }), disposition: "unresolved" });
          for (const qr of z.array(z.record(z.unknown())).max(250).parse(value.qrCodes ?? [])) {
            const id = await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId, kind: "qr", value: qr, citationIds });
            bindings.push({ id, disposition: "unresolved" }); separatelyReviewedItems.add(id);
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
          const { regionId: region, cropSha256: crop, boundingBox: bounds, runtimeReviewId: reviewId, origin: originValue, provenance: sourceProvenance, ...fields } = observed;
          const originalProvenance = rawRecord(sourceProvenance);
          const regionId = region ?? originalProvenance.regionId;
          const cropSha256 = crop ?? originalProvenance.cropSha256;
          const boundingBox = bounds ?? originalProvenance.boundingBox;
          const runtimeReviewId = reviewId ?? originalProvenance.runtimeReviewId;
          const origin = originValue ?? originalProvenance.origin;
          // The raw item locator comes from extraction, never from the reviewer's optional asset selection.
          const recordedAssetId = originalProvenance.assetId ?? value.assetId ?? value.sourceAssetId;
          bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId: recordedAssetId ? String(recordedAssetId) : null,
            artifactId, kind: itemKind, value: observed, citationIds }), disposition: "unresolved" });
          if (!edition) continue;
          let observedAssetId = recordedAssetId ? String(recordedAssetId) : undefined;
          if (!observedAssetId && cropSha256) {
            const crops = (await client.query(`SELECT source_asset_id FROM source_asset_evidence WHERE source_document_id=$1
              AND source_page_id IS NOT DISTINCT FROM $2::uuid AND ingestion_run_id=$3 AND sha256=$4 ORDER BY source_asset_id LIMIT 2`,
            [sourceDocumentId, sourcePageId, artifact.ingestion_run_id, cropSha256])).rows;
            if (crops.length === 1) observedAssetId = String(crops[0]!.source_asset_id);
          }
          const box = rawRecord(boundingBox);
          const provenance = { sourceDocumentId,
            sourceWorkId: String(edition.source_work_id), editionAssertionId: String(edition.id), ...(sourcePageId ? { sourcePageId } : {}),
            ...(observedAssetId ? { assetId: observedAssetId } : {}), extractionArtifactId: artifactId, extractionVersion: String(artifact.extractor_version ?? "unknown"),
            origin: runtimeReviewId || String(origin ?? "").startsWith("codex_") ? "codex_proposed" : "deterministic", citationIds,
            ...(originalProvenance.section ? { section: originalProvenance.section } : {}),
            ...(runtimeReviewId ? { runtimeReviewId } : {}), ...(regionId ? { regionId } : {}), ...(cropSha256 ? { cropSha256 } : {}),
            ...(boundingBox ? { boundingBox: Array.isArray(boundingBox) ? boundingBox : [box.x, box.y, box.width, box.height] } : {}) };
          const visualDependencies = (await matchingVisualAssetDependencies(client, [provenance], dependencies)).dependencies;
          if (edition && itemKind === "legend") {
            const symbols = z.array(z.record(z.unknown())).min(1).max(250).parse(fields.symbols).map((symbol) => ({ ...symbol, citationIds, disposition: "unresolved" }));
            const created = await createSubject(client, { subjectKind: "legend", payload: { schemaVersion: "rockingest-legend.v1", sourceWorkId: edition.source_work_id,
              editionAssertionId: edition.id, ...(fields.section ? { section: fields.section } : {}), symbols, provenance }, dependencies: visualDependencies, sourceDocumentIds: [sourceDocumentId], citationIds, reason: "Imported source-scoped legend interpretation proposal" });
            observationSubjects.push(created);
            await client.query(`INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,'unresolved')`, [created.subjectId, created.revision, bindings.at(-1)!.id]);
          } else if (edition) ready.push({ ...fields, subjectName: typeof fields.subjectName === "string" && fields.subjectName.trim() ? fields.subjectName : null,
            disposition: "unresolved", provenance, _itemId: bindings.at(-1)!.id, _dependencies: visualDependencies });
        }
        for (const observed of ready) {
          const { _itemId, _dependencies, ...fields } = observed;
          const observedSubject = await createSubject(client, { subjectKind: "place_observation", payload: { schemaVersion: "rockingest-place-observations.v1", observations: [fields] },
            dependencies: _dependencies as ReviewDependency[], sourceDocumentIds: [sourceDocumentId], citationIds, reason: "Imported source-attributed guidebook observation" });
          observationSubjects.push(observedSubject);
          await client.query(`INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,$4)`,
            [observedSubject.subjectId, observedSubject.revision, _itemId, "unresolved"]);
        }
      } else if (["coordinate_observations_v1", "qr_observations_v1", "printed_coordinates_v1"].includes(kind)) {
        const observations = z.array(z.record(z.unknown())).max(250).parse(value.observations ?? value.items ?? [value]);
        for (const item of observations) bindings.push({ id: await persistItem(client, { sourceDocumentId, sourcePageId, assetId, artifactId,
          kind: kind === "qr_observations_v1" ? "qr" : "coordinate", value: item, citationIds }), disposition: "unresolved" });
      } else throw new EvidenceReviewError(400, "unsupported_artifact_import", "This artifact remains in its specialized extraction workflow");
      if (subject) for (const binding of bindings) if (!separatelyReviewedItems.has(binding.id)) await client.query(`INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,$4)`, [subject.subjectId, subject.revision, binding.id, binding.disposition]);
      return { subject, subjects: observationSubjects, itemIds: bindings.map((binding) => binding.id), citationIds, issues: kind === "topo_match_hypothesis_v1" ? ["topo_matches_require_human_target_selection"] : subject || observationSubjects.length ? [] : [["guidebook_observations_v1", "legend_hypotheses_v1"].includes(kind) ? "edition_confirmation_required" : "asset_stamp_or_typed_review_required"] };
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
  async createGeographicFeatures(actor: WorkspaceActor, subjectId: string, raw: unknown): Promise<Record<string, unknown>> {
    const input = GeographicFeaturesSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `map.geographic_features:${subjectId}`, input, async (client) => {
      if (new Set(input.featureIds).size !== input.featureIds.length) throw new EvidenceReviewError(400, "duplicate_feature_selection", "Select each map feature once");
      const subject = await assertCurrentSubjectStamp(client, subjectId, input.mapStampId); requireRevision(subject.revision, input.expectedRevision);
      if (subject.subjectKind !== "access_map") throw new EvidenceReviewError(400, "invalid_subject_kind", "Geographic feature selection requires an access map");
      const map = AccessMapPayloadSchema.parse(subject.payload);
      if (map.state !== "georeference_accepted" || !map.georeferencing) throw new EvidenceReviewError(409, "map_georeference_required", "Review and stamp accepted map alignment before deriving geography");
      const asset = await assertCurrentSubjectStamp(client, map.assetSubjectId, map.assetStampId);
      const raster = SourceAssetReviewPayloadSchema.parse(asset.payload);
      const source = evidenceRow((await client.query("SELECT source_document_id,source_page_id FROM source_asset_evidence WHERE source_asset_id=$1 AND id=$2", [raster.assetId, raster.evidenceId])).rows);
      const edition = evidenceRow((await client.query("SELECT id,source_work_id FROM source_edition_assertions WHERE source_document_id=$1 ORDER BY revision DESC LIMIT 1", [source.source_document_id])).rows,
        "Confirm this map's source edition before deriving geographic observations");
      const artifact = evidenceRow((await client.query("SELECT payload,extractor_version FROM extraction_artifacts WHERE id=$1 AND artifact_type='affine_georeference_v1'", [map.georeferencing.computationArtifactId])).rows);
      const computed = rawRecord(artifact.payload).geographicFeatures as Array<{ featureId: string; geometry: Record<string, unknown>; uncertaintyMeters: number }>;
      const subjects: ReviewSubject[] = []; const issues: Array<{ featureId: string; code: string; message: string }> = [];
      const kinds: Record<string, string> = { parking: "parking", trailhead: "trailhead", approach: "approach", depicted_boundary: "boundary", access: "access", hazard: "hazard" };
      for (const id of input.featureIds) {
        const feature = map.features.find((item) => item.id === id && item.disposition === "accepted");
        if (!feature) throw new EvidenceReviewError(400, "map_feature_not_accepted", "Every selected feature must be accepted in this exact reviewed map revision");
        const geographic = computed?.find((item) => item.featureId === id);
        if (!geographic) throw new EvidenceReviewError(409, "georeference_feature_missing", "A selected feature has no immutable worker geometry");
        if (!kinds[feature.kind]) { issues.push({ featureId: id, code: "unsupported_geographic_meaning", message: "Road depictions and sector markers need a separately reviewed geographic meaning" }); continue; }
        if (feature.kind === "depicted_boundary" && !feature.meaningConfirmed) { issues.push({ featureId: id, code: "boundary_meaning_unconfirmed", message: "Confirm what the depicted boundary means before interpreting geographic extent" }); continue; }
        if (!feature.label.trim()) { issues.push({ featureId: id, code: "map_feature_label_required", message: "Review a descriptive feature label before creating its geographic interpretation" }); continue; }
        if (feature.target) {
          const target = evidenceRow((await client.query("SELECT entity_type FROM reconciliation_clusters WHERE id=$1", [feature.target.clusterId])).rows);
          if (!["area", "crag", "sector", "wall", "boulder"].includes(String(target.entity_type))) {
            issues.push({ featureId: id, code: "geographic_target_not_place", message: "Select a reviewed parent place for this geographic feature" }); continue;
          }
        }
        subjects.push(await createSubject(client, { subjectKind: "geographic_feature", payload: {
          schemaVersion: "rockingest-geographic-feature.v1", kind: kinds[feature.kind], label: feature.label, origin: "accepted_map_transform", crs: "EPSG:4326", axisOrder: "longitude_latitude",
          geometry: geographic.geometry, uncertaintyMeters: geographic.uncertaintyMeters, mapSubjectId: subjectId, mapRevision: subject.revision, mapStampId: input.mapStampId,
          mapFeatureId: id, verifiedExplicitCoordinates: false, disposition: "unresolved", ...(feature.target ? { target: feature.target } : {}),
          provenance: { sourceDocumentId: source.source_document_id, sourceWorkId: edition.source_work_id, editionAssertionId: edition.id,
            ...(source.source_page_id ? { sourcePageId: source.source_page_id } : {}), assetId: raster.assetId, extractionArtifactId: map.georeferencing.computationArtifactId,
            extractionVersion: String(artifact.extractor_version ?? "unknown"), origin: "deterministic", citationIds: feature.citationIds } },
        dependencies: [{ subjectId, revision: subject.revision, stampId: input.mapStampId }, ...(feature.target ? [{ subjectId: feature.target.clusterId, revision: feature.target.clusterRevision, stampId: feature.target.clusterStampId }] : [])],
        sourceDocumentIds: subject.sourceDocumentIds, citationIds: subject.citationIds, reason: "Explicitly selected exact transformed map feature for separate human interpretation" }));
      }
      return { subjects, issues, mapSubjectId: subjectId, mapRevision: subject.revision, mapStampId: input.mapStampId };
    });
  }
  async createCoordinateInterpretation(actor: WorkspaceActor, itemId: string, raw: unknown): Promise<ReviewSubject> {
    const input = CoordinateInterpretationSchema.parse(raw);
    return evidenceOperation(this.pool, actor, `coordinate.interpretation:${itemId}`, input, async (client) => {
      const item = evidenceRow((await client.query("SELECT * FROM place_evidence_items WHERE id=$1 AND item_kind IN ('coordinate','qr')", [itemId])).rows);
      if ((await client.query("SELECT 1 FROM place_interpretation_revision_items WHERE item_id=$1 LIMIT 1", [itemId])).rows.length) throw new EvidenceReviewError(409, "evidence_already_interpreted", "Review the existing linked interpretation instead of adding a competing coordinate draft");
      const coordinate = inspectSourceCoordinate(String(item.item_kind), rawRecord(item.payload_json));
      if (!coordinate.eligible) throw new EvidenceReviewError(400, coordinate.issueCode!, "A source point requires decoded explicit destination coordinates with known datum and unambiguous axes");
      const edition = evidenceRow((await client.query("SELECT id,source_work_id FROM source_edition_assertions WHERE source_document_id=$1 ORDER BY revision DESC LIMIT 1", [item.source_document_id])).rows,
        "Confirm the coordinate observation's source edition before interpretation");
      const created = await createSubject(client, { subjectKind: "geographic_feature", payload: {
        schemaVersion: "rockingest-geographic-feature.v1", kind: input.kind, label: input.label, origin: "explicit_source_coordinates", crs: "EPSG:4326", axisOrder: "longitude_latitude",
        geometry: { type: "Point", coordinates: coordinate.coordinates }, uncertaintyMeters: coordinate.uncertaintyMeters, coordinateObservationId: itemId, verifiedExplicitCoordinates: false, disposition: "unresolved",
        provenance: { sourceDocumentId: item.source_document_id, sourceWorkId: edition.source_work_id, editionAssertionId: edition.id,
          ...(item.source_page_id ? { sourcePageId: item.source_page_id } : {}), ...(item.source_asset_id ? { assetId: item.source_asset_id } : {}),
          ...(item.extraction_artifact_id ? { extractionArtifactId: item.extraction_artifact_id } : {}), extractionVersion: "coordinate-interpretation.v1", origin: "human_corrected", citationIds: item.citation_ids } },
      dependencies: [], sourceDocumentIds: [String(item.source_document_id)], citationIds: item.citation_ids as string[], reason: input.reason, actor });
      for (const linkedId of await interpretationItemIds(client, item)) await client.query("INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,'unresolved')", [created.subjectId, created.revision, linkedId]);
      return created;
    });
  }
  async dismissItem(actor: WorkspaceActor, itemId: string, raw: unknown): Promise<ReviewSubject> {
    const input = z.object({ requestId: z.string().uuid(), reason: z.string().trim().min(1).max(4000) }).strict().parse(raw);
    return evidenceOperation(this.pool, actor, `evidence_item.dismiss:${itemId}`, input, async (client) => {
      const item = evidenceRow((await client.query("SELECT * FROM place_evidence_items WHERE id=$1", [itemId])).rows);
      if ((await client.query("SELECT 1 FROM place_interpretation_revision_items WHERE item_id=$1 LIMIT 1", [itemId])).rows.length) {
        throw new EvidenceReviewError(409, "evidence_already_interpreted", "Review the existing linked interpretation instead of adding a conflicting rejection");
      }
      const edition = evidenceRow((await client.query("SELECT id,source_work_id FROM source_edition_assertions WHERE source_document_id=$1 ORDER BY revision DESC LIMIT 1", [item.source_document_id])).rows,
        "Confirm the observation's source edition before recording its interpretation");
      const value = rawRecord(item.payload_json);
      const wording = String(value.sourceWording ?? value.rawPayload ?? value.text ?? JSON.stringify(value)).slice(0, 4000);
      const subject = await createSubject(client, { subjectKind: "place_observation", payload: { schemaVersion: "rockingest-place-observations.v1", observations: [{
        id: typeof value.id === "string" && value.id.trim() ? value.id : `evidence:${itemId}`, kind: "attribute", attribute: "other", value: null,
        subjectName: null, sourceWording: wording || "Empty source observation", disposition: "rejected", uncertainty: input.reason,
        provenance: { sourceDocumentId: item.source_document_id, sourceWorkId: edition.source_work_id, editionAssertionId: edition.id,
          ...(item.source_page_id ? { sourcePageId: item.source_page_id } : {}), ...(item.extraction_artifact_id ? { extractionArtifactId: item.extraction_artifact_id } : {}),
          extractionVersion: "evidence-disposition.v1", origin: "human_corrected", citationIds: item.citation_ids } }] },
      dependencies: [], sourceDocumentIds: [String(item.source_document_id)], citationIds: item.citation_ids as string[], reason: input.reason, actor });
      for (const linkedId of await interpretationItemIds(client, item)) await client.query("INSERT INTO place_interpretation_revision_items(subject_id,revision,item_id,disposition) VALUES($1,$2,$3,'rejected')", [subject.subjectId, subject.revision, linkedId]);
      return subject;
    });
  }
}

export const placeEvidenceInternals = { persistItem, ArtifactImportSchema, JobImportSchema };
