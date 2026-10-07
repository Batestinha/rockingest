import { z } from "zod";
import { ReviewedClusterTargetSchema, SourceAssetReviewPayloadSchema, TopoFeatureSchema, type ReviewSubject } from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceRow, registerEvidenceCitation, type EvidenceClient } from "./evidenceReviewStore.js";
import { assertCurrentSubjectStamp } from "./reviewSubjectService.js";

const Id = z.string().uuid();
const Digest = z.string().regex(/^[a-f0-9]{64}$/);
const MatchHypothesisSchema = z.object({
  schemaVersion: z.literal("topo_match_hypothesis_v1"), sourceDocumentId: Id, sourcePageId: Id.nullable(), ingestionRunId: Id,
  assetId: Id, topoArtifactId: Id, sourceInputSha256: Digest, sourceStateSha256: Digest.nullable().optional(),
  matches: z.array(z.object({ featureId: z.string().min(1).max(4000), status: z.enum(["proposed", "needs_match_review"]),
    candidateIds: z.array(Id).max(20000), sourceCandidateId: Id.optional(),
    basis: z.enum(["exact_source_label", "exact_normalized_name", "anchored_neighbor_name"]).optional(),
    reconciliationTarget: ReviewedClusterTargetSchema.optional() }).strict()).max(250)
}).strict();

/** Suggestions remain immutable machine evidence. Only the reviewer can select a mapped target. */
export async function prepareTopoMatchImport(client: EvidenceClient, artifact: Record<string, unknown>, asset: ReviewSubject) {
  const hypothesis = MatchHypothesisSchema.parse(artifact.payload);
  const raster = SourceAssetReviewPayloadSchema.parse(asset.payload);
  if (!hypothesis.sourceStateSha256) throw new EvidenceReviewError(409, "topo_match_state_required", "Rerun source-local topo matching after the current source index is available");
  const currentRun = (await client.query("SELECT id FROM ingestion_runs WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1", [hypothesis.sourceDocumentId])).rows[0];
  const sourceState = (await client.query("SELECT input_sha256 FROM current_reconciliation_source_inputs WHERE source_document_id=$1 AND ingestion_run_id=$2", [hypothesis.sourceDocumentId, hypothesis.ingestionRunId])).rows[0];
  if (currentRun?.id !== hypothesis.ingestionRunId || sourceState?.input_sha256 !== hypothesis.sourceStateSha256) throw new EvidenceReviewError(409, "stale_revision", "Source identities or bibliography changed; rerun topo matching before import");
  if (artifact.ingestion_run_id !== hypothesis.ingestionRunId || artifact.source_page_id !== hypothesis.sourcePageId ||
      artifact.source_document_id !== hypothesis.sourceDocumentId || raster.assetId !== hypothesis.assetId || !asset.sourceDocumentIds.includes(hypothesis.sourceDocumentId)) {
    throw new EvidenceReviewError(400, "topo_match_source_mismatch", "Topo matching must bind the exact source run, page and stamped raster");
  }
  const topo = evidenceRow((await client.query("SELECT * FROM extraction_artifacts WHERE id=$1 AND artifact_type='topo_hypothesis_v1'", [hypothesis.topoArtifactId])).rows);
  const rawTopo = z.object({ assetId: Id, features: z.array(z.record(z.unknown())).max(250) }).passthrough().parse(topo.payload);
  if (topo.ingestion_run_id !== hypothesis.ingestionRunId || topo.source_page_id !== hypothesis.sourcePageId || rawTopo.assetId !== raster.assetId) throw new EvidenceReviewError(400, "topo_match_geometry_mismatch", "Match suggestions must reference the exact immutable source topo geometry");
  const featureIds = new Set(rawTopo.features.map((feature) => feature.id));
  if (featureIds.size !== rawTopo.features.length || hypothesis.matches.length !== featureIds.size || new Set(hypothesis.matches.map((match) => match.featureId)).size !== featureIds.size || hypothesis.matches.some((match) => !featureIds.has(match.featureId))) {
    throw new EvidenceReviewError(400, "topo_match_feature_mismatch", "Every source topo feature must retain its matching result");
  }
  const candidateIds = [...new Set(hypothesis.matches.flatMap((match) => match.candidateIds))];
  if (candidateIds.length > 20000) throw new EvidenceReviewError(400, "topo_match_candidate_limit", "Topo matching exceeds the bounded source candidate context");
  const candidates = (await client.query("SELECT id FROM candidate_entities WHERE id=ANY($1::uuid[]) AND source_document_id=$2 AND ingestion_run_id=$3", [candidateIds, hypothesis.sourceDocumentId, hypothesis.ingestionRunId])).rows;
  if (candidates.length !== candidateIds.length) throw new EvidenceReviewError(400, "topo_match_candidate_source_mismatch", "Every proposed route candidate must belong to this exact source run");
  const checked = new Set<string>();
  for (const match of hypothesis.matches) {
    if ((match.status === "proposed" && (!match.sourceCandidateId || match.candidateIds.length !== 1)) ||
        (match.sourceCandidateId && !match.candidateIds.includes(match.sourceCandidateId)) ||
        (match.status === "needs_match_review" && (match.sourceCandidateId || match.reconciliationTarget))) {
      throw new EvidenceReviewError(400, "topo_match_ambiguous_target", "Ambiguous source matches cannot carry a selected route proposal");
    }
    const target = match.reconciliationTarget;
    if (!target) continue;
    const membership = (await client.query("SELECT cluster_id FROM current_reconciliation_memberships WHERE candidate_id=$1", [match.sourceCandidateId])).rows[0];
    if (membership?.cluster_id !== target.clusterId) throw new EvidenceReviewError(409, "stale_revision", "The source route's reconciliation membership changed; rerun topo matching");
    const key = `${target.clusterId}:${target.clusterRevision}:${target.clusterStampId}`;
    if (!checked.has(key)) {
      const cluster = await assertCurrentSubjectStamp(client, target.clusterId, target.clusterStampId);
      if (cluster.subjectKind !== "reconciliation" || cluster.revision !== target.clusterRevision) throw new EvidenceReviewError(409, "stale_revision", "The proposed route's reviewed reconciliation revision changed");
      checked.add(key);
    }
  }
  const topoCitation = await registerEvidenceCitation(client, { sourceDocumentId: hypothesis.sourceDocumentId, sourcePageId: hypothesis.sourcePageId,
    extractionArtifactId: hypothesis.topoArtifactId, citation: { sourceLocator: { artifactType: "topo_hypothesis_v1", extractorName: topo.extractor_name, extractorVersion: topo.extractor_version }, assetSha256: raster.sha256 } });
  const matchCitation = await registerEvidenceCitation(client, { sourceDocumentId: hypothesis.sourceDocumentId, sourcePageId: hypothesis.sourcePageId,
    extractionArtifactId: String(artifact.id), citation: { sourceLocator: { artifactType: "topo_match_hypothesis_v1", sourceInputSha256: hypothesis.sourceInputSha256, sourceStateSha256: hypothesis.sourceStateSha256 } } });
  const citationIds = [topoCitation, matchCitation];
  const features = rawTopo.features.map((feature) => {
    const { target: _proposedTarget, ...raw } = feature;
    return TopoFeatureSchema.parse({ ...raw, citationIds, disposition: "unresolved" });
  });
  return { features, citationIds, matchHypothesisArtifactId: String(artifact.id) };
}
