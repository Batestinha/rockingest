import { evidenceHash, type EvidenceClient } from "./evidenceReviewStore.js";

// These evidence tables reject UPDATE and DELETE. Counts therefore identify their
// committed generations, including dependencies outside the requested source set.
const appendOnlyTables = ["source_pages", "source_assets", "extraction_artifacts", "evidence_citations", "source_works",
  "source_edition_assertions", "source_priority_policy_versions", "candidate_identity_contexts", "review_subjects",
  "review_subject_revisions", "review_subject_stamps", "reconciliation_clusters", "reconciliation_membership_events",
  "reconciliation_field_observations", "reconciliation_match_decisions", "reconciliation_lineage_events", "source_asset_evidence",
  "source_asset_pixel_attestations", "ocr_adjudications", "place_evidence_items", "place_interpretation_revision_items",
  "catalog_proposal_snapshots", "catalog_subject_publication_snapshots", "catalog_subject_publication_receipts"] as const;
const mutableTables = ["source_documents", "ingestion_runs", "candidate_entities", "llm_runtime_reviews",
  "codex_candidate_decision_proposals", "evidence_computation_jobs"] as const;

/** Exact visible row versions avoid timestamp ties and delayed statistics. Operational
 * cursors and audits are excluded so polling cannot prevent a pass from completing.
 * Hash aggregation is chunked to keep each intermediate string bounded to 1000 rows. */
export async function sourceReviewGeneration(client: EvidenceClient): Promise<string> {
  const counts = appendOnlyTables.map((table) => `SELECT '${table}' AS relation,count(*)::text AS generation FROM ${table}`).join(" UNION ALL ");
  const versions = [...mutableTables.map((table) => `SELECT '${table}' AS relation,id,xmin::text AS version FROM ${table}`),
    "SELECT 'codex_jobs' AS relation,id,xmin::text AS version FROM codex_jobs WHERE workload='runtime_review'"].join(" UNION ALL ");
  const rows = (await client.query(`WITH counts AS(${counts}), versions AS(${versions}),
    numbered AS(SELECT relation,id,version,(row_number() OVER(PARTITION BY relation ORDER BY id)-1)/1000 AS chunk FROM versions),
    chunks AS(SELECT relation,chunk,encode(digest(string_agg(id::text||':'||version,'|' ORDER BY id),'sha256'),'hex') AS fingerprint
      FROM numbered GROUP BY relation,chunk),
    mutable AS(SELECT relation,encode(digest(string_agg(chunk::text||':'||fingerprint,'|' ORDER BY chunk),'sha256'),'hex') AS generation FROM chunks GROUP BY relation)
    SELECT relation,generation FROM counts UNION ALL SELECT relation,generation FROM mutable ORDER BY relation`)).rows;
  return evidenceHash(rows);
}
