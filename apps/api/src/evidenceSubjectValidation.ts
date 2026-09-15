import {
  AccessMapPayloadSchema, ClusterPayloadSchema, GeographicFeaturePayloadSchema, LegendPayloadSchema,
  PlaceObservationPayloadSchema, SourceAssetReviewPayloadSchema, TopoMappingPayloadSchema,
  canonicalEvidenceJson, explicitCoordinateErrorMeters, georeferenceAcceptanceIssues, insideConvexHull, placeObservationIssues,
  type GeoreferencePayload, type ReviewDependency, type ReviewSubjectKind
} from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceRow, type EvidenceClient } from "./evidenceReviewStore.js";
import { inspectSourceCoordinate } from "./sourceCoordinateEvidence.js";
import { matchingVisualAssetDependencies, visualProvenances } from "./visualInterpretationAssets.js";

export interface SubjectValidation { payload: Record<string, unknown>; publicationIssues: string[]; stampIssues: string[]; safetySensitive: boolean }
function invalid(code: string, message: string): never { throw new EvidenceReviewError(400, code, message); }
function requireDependency(dependencies: readonly ReviewDependency[], subjectId: string, stampId: string, revision?: number): void {
  if (!dependencies.some((dep) => dep.subjectId === subjectId && dep.stampId === stampId && (revision === undefined || dep.revision === revision))) {
    invalid("missing_review_dependency", "The exact source, legend or target revision and stamp must be included in dependencies");
  }
}
async function assertDependencyKind(client: EvidenceClient, id: string, kind: ReviewSubjectKind): Promise<void> {
  const row = evidenceRow((await client.query("SELECT subject_kind FROM review_subjects WHERE id=$1", [id])).rows);
  if (row.subject_kind !== kind) invalid("invalid_review_dependency", `Expected a ${kind} review subject`);
}
async function validateProvenance(client: EvidenceClient, value: Record<string, unknown>, sourceDocumentIds: readonly string[]): Promise<void> {
  if (!sourceDocumentIds.includes(String(value.sourceDocumentId))) invalid("provenance_source_mismatch", "Observation source is outside this subject");
  const edition = (await client.query(`SELECT id FROM source_edition_assertions WHERE id=$1 AND source_document_id=$2 AND source_work_id=$3`,
    [value.editionAssertionId, value.sourceDocumentId, value.sourceWorkId])).rows;
  if (!edition.length) invalid("provenance_edition_mismatch", "Observation edition must be a confirmed assertion for its source work and document");
  if (value.origin !== "human_corrected" && !value.extractionArtifactId) invalid("missing_extraction_provenance", "Machine observations require an immutable extraction artifact");
  if (value.extractionArtifactId) {
    const row = (await client.query(`SELECT a.id FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id
      WHERE a.id=$1 AND r.source_document_id=$2`, [value.extractionArtifactId, value.sourceDocumentId])).rows;
    if (!row.length) invalid("provenance_artifact_mismatch", "The extraction artifact belongs to a different source document");
  }
  if (value.sourcePageId) {
    const page = (await client.query("SELECT id FROM source_pages WHERE id=$1 AND source_document_id=$2", [value.sourcePageId, value.sourceDocumentId])).rows;
    if (!page.length) invalid("provenance_page_mismatch", "The source page belongs to a different source document");
  }
  if (value.runtimeReviewId) {
    const review = (await client.query("SELECT id FROM llm_runtime_reviews WHERE id=$1 AND source_document_id=$2 AND ($3::uuid IS NULL OR source_page_id=$3)",
      [value.runtimeReviewId, value.sourceDocumentId, value.sourcePageId ?? null])).rows;
    if (!review.length) invalid("runtime_review_source_mismatch", "Visual interpretation review must belong to its cited source page");
    if (!value.regionId || !value.cropSha256 || !value.boundingBox || !value.sourcePageId) invalid("visual_region_required", "Visual interpretation must bind its exact source region and crop digest");
    const region = (await client.query(`SELECT region FROM extraction_artifacts a CROSS JOIN LATERAL jsonb_array_elements(a.payload->'regions') region
      WHERE a.source_page_id=$1 AND a.artifact_type='ocr_region_set_v2' AND region->>'regionId'=$2 AND region->>'cropSha256'=$3 LIMIT 1`,
    [value.sourcePageId, value.regionId, value.cropSha256])).rows[0]?.region as { boundingBox?: { x: number; y: number; width: number; height: number } } | undefined;
    const parent = region?.boundingBox; const child = value.boundingBox as number[];
    if (!parent || child[0]! < parent.x || child[1]! < parent.y || child[0]! + child[2]! > parent.x + parent.width + 1e-9 || child[1]! + child[3]! > parent.y + parent.height + 1e-9) {
      invalid("visual_region_mismatch", "Visual interpretation must stay inside its immutable cited crop region");
    }
  }
  if (value.assetId) {
    const asset = evidenceRow((await client.query(`SELECT e.sha256 FROM source_asset_evidence e WHERE e.source_asset_id=$1 AND e.source_document_id=$2`,
      [value.assetId, value.sourceDocumentId])).rows);
    if (value.cropSha256 && value.cropSha256 !== asset.sha256) invalid("provenance_crop_mismatch", "Crop digest differs from immutable asset evidence");
  }
}
async function georeferenceArtifact(client: EvidenceClient, value: GeoreferencePayload): Promise<Record<string, unknown>> {
  const row = evidenceRow((await client.query(`SELECT a.payload FROM extraction_artifacts a JOIN evidence_computation_jobs j ON j.artifact_id=a.id
    WHERE a.id=$1 AND a.artifact_type='affine_georeference_v1' AND j.state='succeeded'`, [value.computationArtifactId])).rows,
  "Completed georeferencing evidence does not exist");
  const artifact = row.payload as Record<string, unknown>;
  const recorded = artifact.georeferencing as Record<string, unknown>;
  const { computationArtifactId: _artifactId, state: _state, ...provided } = value;
  const { state: _recordedState, ...computed } = recorded;
  if (canonicalEvidenceJson(provided) !== canonicalEvidenceJson(computed)) invalid("georeference_artifact_mismatch", "Alignment metrics must be the exact bounded worker output");
  return artifact;
}

export async function validateSubjectPayload(client: EvidenceClient, input: {
  subjectId: string; subjectKind: ReviewSubjectKind; payload: Record<string, unknown>;
  dependencies: ReviewDependency[]; sourceDocumentIds: string[]; citationIds: string[]
}): Promise<SubjectValidation> {
  const issues: string[] = []; const stampIssues: string[] = [];
  let payload: Record<string, unknown>; let safetySensitive = false;
  if (input.subjectKind === "reconciliation") {
    const parsed = ClusterPayloadSchema.parse(input.payload); payload = parsed;
    if (parsed.state !== "active") issues.push("cluster_merged");
    if (parsed.identityReviewRequired) issues.push("identity_review_required");
    const pending = (await client.query(`SELECT 1 FROM(SELECT DISTINCT ON(least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id)) status
      FROM reconciliation_match_decisions WHERE left_candidate_id=ANY($1::uuid[]) OR right_candidate_id=ANY($1::uuid[])
      ORDER BY least(left_candidate_id,right_candidate_id),greatest(left_candidate_id,right_candidate_id),sequence DESC) m WHERE status='needs_match_review' LIMIT 1`,
    [parsed.memberCandidateIds])).rows;
    if (pending.length && !issues.includes("identity_review_required")) issues.push("identity_review_required");
    if (!parsed.memberCandidateIds.length) issues.push("empty_cluster");
    const incompleteOcr = (await client.query(`SELECT 1 FROM candidate_entities c WHERE c.id=ANY($1::uuid[])
      AND NOT rockingest_page_adjudications_complete(c.ingestion_run_id) LIMIT 1`, [parsed.memberCandidateIds])).rows;
    if (incompleteOcr.length) issues.push("ocr_adjudications_pending");
    if (parsed.resolutions.some((resolution) => resolution.status === "unresolved")) issues.push("unresolved_field_conflict");
    safetySensitive = parsed.safetySensitive;
    stampIssues.push(...issues);
  } else if (input.subjectKind === "topo_asset") {
    const parsed = SourceAssetReviewPayloadSchema.parse(input.payload); payload = parsed;
    const asset = evidenceRow((await client.query(`SELECT e.*, a.media_type FROM source_asset_evidence e
      JOIN source_assets a ON a.id=e.source_asset_id WHERE e.id=$1 AND e.source_asset_id=$2`, [parsed.evidenceId, parsed.assetId])).rows);
    if (!input.sourceDocumentIds.includes(String(asset.source_document_id)) || asset.sha256 !== parsed.sha256 ||
        Number(asset.byte_size) !== parsed.byteSize || Number(asset.width) !== parsed.width || Number(asset.height) !== parsed.height ||
        Number(asset.orientation_degrees) !== parsed.orientationDegrees || asset.media_type !== parsed.mimeType ||
        canonicalEvidenceJson(asset.source_to_crop) !== canonicalEvidenceJson(parsed.sourceToCrop) ||
        canonicalEvidenceJson(asset.source_locator) !== canonicalEvidenceJson(parsed.sourceLocator)) {
      invalid("asset_evidence_mismatch", "Asset review must bind the exact immutable source bytes, crop and locator");
    }
    const attestation = (await client.query(`SELECT id FROM source_asset_pixel_attestations WHERE source_asset_id=$1 AND sha256=$2
      AND canonical_pixel_sha256=$3 AND pixel_decoder_sha256=$4 AND width=$5 AND height=$6 AND mime_type=$7 AND byte_size=$8`,
    [parsed.assetId, parsed.sha256, parsed.canonicalPixelSha256, parsed.pixelDecoderSha256, parsed.width, parsed.height, parsed.mimeType, parsed.byteSize])).rows;
    if (!attestation.length) invalid("pixel_attestation_required", "Asset Stamp requires a verified canonical pixel attestation");
  } else if (input.subjectKind === "topo_mapping") {
    const parsed = TopoMappingPayloadSchema.parse(input.payload); payload = parsed;
    if (parsed.matchHypothesisArtifactId) {
      const match = evidenceRow((await client.query(`SELECT a.payload,r.source_document_id FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id
        WHERE a.id=$1 AND a.artifact_type='topo_match_hypothesis_v1'`, [parsed.matchHypothesisArtifactId])).rows);
      const image = evidenceRow((await client.query("SELECT payload_json FROM review_subject_revisions WHERE subject_id=$1 ORDER BY revision DESC LIMIT 1", [parsed.assetSubjectId])).rows);
      const matchValue = match.payload as Record<string, unknown>;
      if (!input.sourceDocumentIds.includes(String(match.source_document_id)) || matchValue.assetId !== (image.payload_json as Record<string, unknown>).assetId ||
          !(await client.query("SELECT 1 FROM evidence_citations WHERE id=ANY($1::text[]) AND extraction_artifact_id=$2 LIMIT 1", [input.citationIds, parsed.matchHypothesisArtifactId])).rows.length) {
        invalid("topo_match_evidence_mismatch", "Matching proposals must remain cited against the exact source topo raster");
      }
    }
    requireDependency(input.dependencies, parsed.assetSubjectId, parsed.assetStampId);
    await assertDependencyKind(client, parsed.assetSubjectId, "topo_asset");
    for (const feature of parsed.features) {
      if (feature.disposition === "unresolved") issues.push("unresolved_topo_feature");
      if (feature.target) {
        requireDependency(input.dependencies, feature.target.clusterId, feature.target.clusterStampId, feature.target.clusterRevision);
        const target = evidenceRow((await client.query("SELECT entity_type FROM reconciliation_clusters WHERE id=$1", [feature.target.clusterId])).rows);
        if (!["boulder_problem", "sport_route", "multipitch_route", "pitch"].includes(String(target.entity_type))) invalid("invalid_topo_target", "Topo lines must refer to climbing route, problem or pitch clusters");
      }
    }
  } else if (input.subjectKind === "access_map") {
    const parsed = AccessMapPayloadSchema.parse(input.payload); payload = parsed;
    requireDependency(input.dependencies, parsed.assetSubjectId, parsed.assetStampId);
    await assertDependencyKind(client, parsed.assetSubjectId, "topo_asset");
    for (const feature of parsed.features) {
      if (feature.disposition === "unresolved") issues.push("unresolved_map_feature");
      if (feature.disposition === "accepted" && feature.kind === "depicted_boundary" && !feature.meaningConfirmed && parsed.state === "georeference_accepted") issues.push("boundary_meaning_unconfirmed");
      if (feature.kind === "access" || feature.kind === "hazard") safetySensitive = true;
      if (feature.target) {
        requireDependency(input.dependencies, feature.target.clusterId, feature.target.clusterStampId, feature.target.clusterRevision);
        await assertDependencyKind(client, feature.target.clusterId, "reconciliation");
      }
    }
    if (parsed.georeferencing) {
      const artifact = await georeferenceArtifact(client, parsed.georeferencing);
      if (artifact.subjectId !== input.subjectId) invalid("georeference_subject_mismatch", "Alignment computation belongs to another map");
      const basisRow = evidenceRow((await client.query("SELECT payload_json FROM review_subject_revisions WHERE subject_id=$1 AND revision=$2", [input.subjectId, Number(artifact.expectedRevision)])).rows);
      const basis = AccessMapPayloadSchema.parse(basisRow.payload_json);
      if (basis.assetSubjectId !== parsed.assetSubjectId || basis.assetStampId !== parsed.assetStampId || parsed.features.some((feature) => {
        if (feature.disposition !== "accepted") return false;
        const original = basis.features.find((item) => item.id === feature.id);
        return !original || canonicalEvidenceJson(original.imageGeometry) !== canonicalEvidenceJson(feature.imageGeometry);
      })) invalid("georeference_geometry_changed", "Map raster or accepted image geometry changed since computation; recompute alignment evidence");
      if (parsed.state === "georeference_accepted") {
        const failures = georeferenceAcceptanceIssues(parsed.georeferencing);
        if (failures.length) invalid("georeference_accuracy_gate", `Geographic acceptance failed: ${failures.join(", ")}`);
        const computed = Array.isArray(artifact.geographicFeatures) ? artifact.geographicFeatures as Array<{ featureId?: string }> : [];
        if (parsed.features.some((feature) => feature.disposition === "accepted" && !computed.some((item) => item.featureId === feature.id))) {
          invalid("georeference_feature_missing", "Every accepted map feature must have bounded worker geometry; recompute after accepting additional features");
        }
      } else issues.push("georeference_not_accepted");
      const assetRow = evidenceRow((await client.query("SELECT payload_json FROM review_subject_revisions WHERE subject_id=$1 ORDER BY revision DESC LIMIT 1", [parsed.assetSubjectId])).rows);
      const assetPayload = SourceAssetReviewPayloadSchema.parse(assetRow.payload_json);
      for (const feature of parsed.features.filter((item) => item.disposition === "accepted")) {
        const geometry = feature.imageGeometry;
        const points = geometry.type === "Point" ? [geometry.coordinates] : geometry.type === "LineString" ? geometry.coordinates : geometry.coordinates.flat();
        if (parsed.state === "georeference_accepted" && points.some(([x, y]) => !insideConvexHull([x * assetPayload.width, y * assetPayload.height], parsed.georeferencing!.validityExtent))) {
          invalid("unsupported_extrapolation", "Accepted geographic features must stay within the verified map extent");
        }
      }
    }
  } else if (input.subjectKind === "legend") {
    const parsed = LegendPayloadSchema.parse(input.payload); payload = parsed;
    await validateProvenance(client, parsed.provenance, input.sourceDocumentIds);
    if (parsed.sourceWorkId !== parsed.provenance.sourceWorkId || parsed.editionAssertionId !== parsed.provenance.editionAssertionId) invalid("legend_scope_mismatch", "Legend scope must match its source edition");
    if (new Set(parsed.symbols.map((symbol) => symbol.id)).size !== parsed.symbols.length) invalid("duplicate_symbol_id", "Legend symbol IDs must be unique");
    if (parsed.symbols.some((symbol) => symbol.disposition === "unresolved")) issues.push("unresolved_legend_symbol");
    for (const symbol of parsed.symbols) if (symbol.scale && symbol.scale.max <= symbol.scale.min) invalid("invalid_legend_scale", "Legend scale maximum must exceed its minimum");
  } else if (input.subjectKind === "place_observation") {
    const parsed = PlaceObservationPayloadSchema.parse(input.payload); payload = parsed;
    for (const item of parsed.observations) {
      await validateProvenance(client, item.provenance, input.sourceDocumentIds);
      issues.push(...placeObservationIssues(item));
      if (item.kind === "attribute" && ["access", "hazard", "landing"].includes(item.attribute)) safetySensitive = true;
      if (item.target) {
        requireDependency(input.dependencies, item.target.clusterId, item.target.clusterStampId, item.target.clusterRevision);
        await assertDependencyKind(client, item.target.clusterId, "reconciliation");
      }
      if (item.legend) {
        requireDependency(input.dependencies, item.legend.subjectId, item.legend.stampId, item.legend.revision);
        await assertDependencyKind(client, item.legend.subjectId, "legend");
        const legend = LegendPayloadSchema.parse(evidenceRow((await client.query("SELECT payload_json FROM review_subject_revisions WHERE subject_id=$1 AND revision=$2", [item.legend.subjectId, item.legend.revision])).rows).payload_json);
        if (legend.sourceWorkId !== item.provenance.sourceWorkId || legend.editionAssertionId !== item.provenance.editionAssertionId ||
            (legend.section && legend.section !== item.provenance.section)) invalid("legend_edition_mismatch", "Legend meaning cannot be reused outside its declared edition and section");
        const symbol = legend.symbols.find((entry) => entry.id === item.legend!.symbolId && entry.disposition === "accepted");
        if (!symbol) invalid("unconfirmed_legend_symbol", "Observation requires an accepted symbol in its reviewed legend");
        if ((item.kind === "pictogram" || (item.kind === "attribute" && typeof item.value === "boolean")) &&
          (symbol.truthValue ?? "unknown") !== String(item.value)) invalid("pictogram_meaning_mismatch", "Boolean interpretation must follow the source legend; absence is unknown");
        if (item.kind === "rating" && symbol.scale && (symbol.scale.max !== item.denominator || symbol.scale.direction !== item.direction)) invalid("rating_scale_mismatch", "Rating must preserve the source legend scale and direction");
      }
    }
  } else if (input.subjectKind === "geographic_feature") {
    const parsed = GeographicFeaturePayloadSchema.parse(input.payload); payload = parsed;
    await validateProvenance(client, parsed.provenance, input.sourceDocumentIds);
    if (parsed.disposition === "unresolved") issues.push("unresolved_geographic_feature");
    safetySensitive = ["access", "hazard"].includes(parsed.kind);
    if (parsed.target) {
      requireDependency(input.dependencies, parsed.target.clusterId, parsed.target.clusterStampId, parsed.target.clusterRevision);
      const target = evidenceRow((await client.query("SELECT entity_type FROM reconciliation_clusters WHERE id=$1", [parsed.target.clusterId])).rows);
      if (!["area", "crag", "sector", "wall", "boulder"].includes(String(target.entity_type))) invalid("geographic_target_not_place", "A geographic feature target identifies its reviewed parent place");
    }
    if (parsed.origin === "explicit_source_coordinates") {
      const observation = evidenceRow((await client.query("SELECT payload_json,source_document_id,item_kind FROM place_evidence_items WHERE id=$1 AND item_kind IN ('coordinate','qr')", [parsed.coordinateObservationId])).rows);
      const coordinate = inspectSourceCoordinate(String(observation.item_kind), observation.payload_json as Record<string, unknown>);
      if (observation.source_document_id !== parsed.provenance.sourceDocumentId || !coordinate.eligible || canonicalEvidenceJson(coordinate.coordinates) !== canonicalEvidenceJson(parsed.geometry.coordinates)) {
        invalid("coordinate_evidence_mismatch", "A source point requires explicit destination coordinates with known datum and unambiguous axes");
      }
      if (parsed.disposition !== "rejected" && !parsed.verifiedExplicitCoordinates) issues.push("explicit_coordinate_verification_required");
      if (parsed.verifiedExplicitCoordinates && parsed.explicitVerification && parsed.geometry.type === "Point") {
        const requiredUncertainty = explicitCoordinateErrorMeters(parsed.geometry.coordinates, parsed.explicitVerification.coordinates) +
          parsed.explicitVerification.sourcePrecisionMeters + parsed.explicitVerification.uncertaintyMeters;
        if (parsed.uncertaintyMeters === null || requiredUncertainty > parsed.uncertaintyMeters || requiredUncertainty > 10) invalid("explicit_coordinate_accuracy_gate", "Independent point error and conservative uncertainty exceed the declared 10-metre bound");
      }
    } else {
      requireDependency(input.dependencies, parsed.mapSubjectId!, parsed.mapStampId!, parsed.mapRevision!);
      await assertDependencyKind(client, parsed.mapSubjectId!, "access_map");
      const map = AccessMapPayloadSchema.parse(evidenceRow((await client.query("SELECT payload_json FROM review_subject_revisions WHERE subject_id=$1 AND revision=$2", [parsed.mapSubjectId, parsed.mapRevision])).rows).payload_json);
      if (map.state !== "georeference_accepted" || !map.georeferencing) invalid("map_georeference_required", "Map-derived geography requires accepted geographic alignment");
      const artifact = await georeferenceArtifact(client, map.georeferencing);
      const computed = (artifact.geographicFeatures as Array<Record<string, unknown>> | undefined)?.find((item) => item.featureId === parsed.mapFeatureId);
      const mapFeature = map.features.find((item) => item.id === parsed.mapFeatureId && item.disposition === "accepted");
      if (!computed || !mapFeature || canonicalEvidenceJson(computed.geometry) !== canonicalEvidenceJson(parsed.geometry) ||
          parsed.uncertaintyMeters === null || Number(computed.uncertaintyMeters) > parsed.uncertaintyMeters) invalid("geographic_geometry_mismatch", "Geographic geometry must match the exact worker transformation of the reviewed map feature");
      if (parsed.kind === "boundary" && (mapFeature.kind !== "depicted_boundary" || !mapFeature.meaningConfirmed)) invalid("boundary_meaning_unconfirmed", "A depicted grouping is not a geographic boundary without explicit interpretation");
    }
  } else invalid("legacy_subject_read_only", "Legacy candidate stamps remain in their original review workflow");

  if (["legend", "place_observation"].includes(input.subjectKind)) {
    const assets = await matchingVisualAssetDependencies(client, visualProvenances(payload), input.dependencies);
    if (!assets.complete) {
      issues.push("visual_asset_stamp_required");
      stampIssues.push("visual_asset_stamp_required");
    }
  }
  const inspectCitations = (value: unknown): void => {
    if (Array.isArray(value)) { value.forEach(inspectCitations); return; }
    if (!value || typeof value !== "object") return;
    for (const [key, nested] of Object.entries(value)) {
      if (key === "citationIds" && Array.isArray(nested) && nested.some((id) => !input.citationIds.includes(String(id)))) invalid("unbound_payload_citation", "All payload citations must be bound by the subject revision");
      inspectCitations(nested);
    }
  };
  inspectCitations(payload);
  return { payload, publicationIssues: [...new Set(issues)], stampIssues: [...new Set(stampIssues)], safetySensitive };
}
