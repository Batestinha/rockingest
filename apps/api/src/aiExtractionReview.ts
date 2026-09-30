import {evidenceHash,type EvidenceClient} from './evidenceReviewStore.js';

// Shared by current exports, historical exports, approval and workspace status.
// A negative but valid AI assessment is correction work, not a runtime failure.
export async function aiExtractionReviewReadiness(client:EvidenceClient,runId:string|null) {
  if(!runId)return {blockers:['AI Extraction Review has no source run'],reviewSetSha256:null};
  const completion=(await client.query('SELECT rockingest_review_completion($1) AS value',[runId])).rows[0]?.value as {complete:boolean;reviewed:number;expected:number|null;pages:number}|undefined;
  const blockers:string[]=[];
  if(!completion?.complete)blockers.push(`AI Extraction Review is incomplete (${completion?.reviewed??0}/${completion?.expected??completion?.pages??0} pages)`);
  const findings=(await client.query(`SELECT f.*,r.source_page_id FROM llm_runtime_review_findings f
    JOIN llm_runtime_reviews r ON r.id=f.review_id WHERE r.ingestion_run_id=$1 AND f.status='pending'
      AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest
        WHERE latest.ingestion_run_id=r.ingestion_run_id AND latest.source_page_id=r.source_page_id
        ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1) ORDER BY f.id`,[runId])).rows;
  const resolutions=(await client.query(`SELECT * FROM document_issue_resolutions
    WHERE ingestion_run_id=$1 ORDER BY created_at,id`,[runId])).rows;
  const unresolved=findings.filter(finding=>!resolutions.some(resolution=>
    resolution.issue_id===finding.id&&resolution.issue_sha256===evidenceHash(finding)));
  if(unresolved.length)blockers.push(`${unresolved.length} AI Extraction Review findings require source-bound correction`);
  return {blockers,reviewSetSha256:evidenceHash({completion,findings,resolutions})};
}
