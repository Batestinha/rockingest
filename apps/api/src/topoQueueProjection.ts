import {aiExtractionReviewReadiness} from './aiExtractionReview.js';
import type {EvidenceClient} from './evidenceReviewStore.js';
import {pageRecordsSha256} from './topoRecords.js';

type Row=Record<string,any>;
const active=['queued','running','passes_complete','finalizing'];
const visual=new Set(['visual_verification_required','image_unresolved','image_assessment_contradiction',
  'uncited_image_label','image_region_unassessed','image_pass_disagreement','model_image_region_mismatch']);

// Small stored-state projection. Approval/export endpoints still verify original bytes.
export function projectTopoSummary(job:Row|null,revision:Row|null,runId:string,sourceSha256:string) {
  if(!job&&!revision)return null;
  const current=Boolean(revision&&revision.ingestion_run_id===runId&&revision.source_sha256===sourceSha256&&
    (!job||job.id===revision.topo_job_id));
  const issues:Row[]=revision?.verification_receipt?.issues??[];
  const state=job&&active.includes(job.state)?'processing':job?.state==='failed'?'failed':
    !current?'needs_attention':issues.some(issue=>!visual.has(issue.code))?'needs_attention':
    revision?.approval_id&&revision.verification_receipt?.ready?'completed':'review';
  return {state,revisionId:revision?.id??null,revisionCurrent:current,
    reviewStatus:current&&revision?.approval_id?'approved':'pending',
    recordCount:revision?.records?.length??Number(revision?.record_count??0),
    routeRows:Number(revision?.verification_receipt?.counts?.routeRows??0),issueCount:issues.length,
    job:job?{id:job.id,state:job.state,completedPages:Number(job.completed_pages),
      totalPages:Number(job.total_pages),errorCode:job.error_code??null}:null};
}

export async function sourceTopoProjection(client:EvidenceClient,documentId:string,runId:string) {
  const job=(await client.query(`SELECT id,state,completed_pages,total_pages,error_code,
    ingestion_run_id FROM topo_record_jobs WHERE source_document_id=$1
    ORDER BY created_at DESC,id DESC LIMIT 1`,[documentId])).rows[0] as Row|undefined??null;
  const revision=(await client.query(`SELECT r.*,a.id AS approval_id FROM topo_record_revisions r
    LEFT JOIN topo_export_approvals a ON a.revision_id=r.id WHERE r.source_document_id=$1
    ORDER BY r.created_at DESC,r.id DESC LIMIT 1`,[documentId])).rows[0] as Row|undefined??null;
  if(!job&&!revision)return null;
  const source=(await client.query('SELECT sha256 FROM source_documents WHERE id=$1',[documentId])).rows[0];
  const summary=projectTopoSummary(job,revision,runId,String(source?.sha256));
  const aiReview=await aiExtractionReviewReadiness(client,runId);
  if(summary&&aiReview.blockers.length) {
    summary.state=summary.state==='processing'?'processing':'needs_attention';
    summary.reviewStatus='pending';
  }
  const units:Row[]=revision?.source_units??[],records:Row[]=revision?.records??[];
  const checks=(await client.query(`SELECT source_page_id,source_evidence_sha256,page_records_sha256,
    decision,reviewer_user_id FROM topo_page_visual_checks WHERE source_document_id=$1
    ORDER BY created_at DESC,id DESC`,[documentId])).rows;
  return {summary:summary!,revision,units,records,checks,
    pageCheck:(pageId:string)=>{
      if(!summary?.revisionCurrent)return null;
      const digest=pageRecordsSha256(units as any,records as any,pageId);
      return checks.find((check:Row)=>check.source_page_id===pageId&&
        check.source_evidence_sha256===revision?.source_evidence_sha256&&check.page_records_sha256===digest)??null;
    }};
}
