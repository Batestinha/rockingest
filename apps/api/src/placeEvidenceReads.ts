import { z } from "zod";
import type { EvidenceClient } from "./evidenceReviewStore.js";
import { inspectSourceCoordinate } from "./sourceCoordinateEvidence.js";

export interface PlaceEvidenceInterpretationSummary {
  subjectId: string;
  subjectKind: string;
  revision: number;
  disposition: "accepted" | "rejected" | "unresolved";
}
export interface PlaceEvidenceItemSummary {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  sourcePageId: string | null;
  extractionArtifactId: string | null;
  citationIds: string[];
  interpretations: PlaceEvidenceInterpretationSummary[];
  interpretationsTruncated: boolean;
  coordinateInterpretation: { eligible: boolean; issueCode: string | null };
}

/** Navigation summaries describe the latest revision; open the subject for exact stamp/staleness checks. */
export async function listPlaceEvidenceItems(client: EvidenceClient, sourceDocumentId: string, limit = 50, offset = 0) {
  const input = z.object({ sourceDocumentId: z.string().uuid(), limit: z.number().int().min(1).max(100), offset: z.number().int().nonnegative() })
    .parse({ sourceDocumentId, limit, offset });
  const rows = (await client.query(`SELECT i.id,i.item_kind AS kind,i.payload_json AS payload,i.source_page_id AS "sourcePageId",
    i.extraction_artifact_id AS "extractionArtifactId",i.citation_ids AS "citationIds",COALESCE(linked.interpretations,'[]'::jsonb) AS interpretations
    FROM(SELECT * FROM place_evidence_items WHERE source_document_id=$1 ORDER BY created_at DESC,id LIMIT $2 OFFSET $3) i
    LEFT JOIN LATERAL(SELECT jsonb_agg(current_link.summary ORDER BY current_link.created_at DESC,current_link.subject_id) AS interpretations FROM(
      SELECT b.subject_id,b.created_at,jsonb_build_object('subjectId',b.subject_id,'subjectKind',s.subject_kind,'revision',b.revision,'disposition',b.disposition) AS summary
      FROM place_interpretation_revision_items b JOIN review_subjects s ON s.id=b.subject_id
      WHERE b.item_id=i.id AND NOT EXISTS(SELECT 1 FROM review_subject_revisions newer WHERE newer.subject_id=b.subject_id AND newer.revision>b.revision)
      ORDER BY b.created_at DESC,b.subject_id LIMIT 11) current_link) linked ON true
    ORDER BY i.created_at DESC,i.id`, [input.sourceDocumentId, input.limit, input.offset])).rows;
  const items: PlaceEvidenceItemSummary[] = rows.map((row) => {
    const interpretations = row.interpretations as PlaceEvidenceInterpretationSummary[];
    const coordinate = inspectSourceCoordinate(String(row.kind), row.payload as Record<string, unknown>);
    return { ...row, interpretations: interpretations.slice(0, 10), interpretationsTruncated: interpretations.length > 10,
      coordinateInterpretation: { eligible: coordinate.eligible, issueCode: coordinate.issueCode } } as PlaceEvidenceItemSummary;
  });
  return { items, limit: input.limit, offset: input.offset };
}
