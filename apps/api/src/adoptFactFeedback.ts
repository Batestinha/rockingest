import {pool} from './db.js';
import type {Pool} from 'pg';
import {boundFactWorkspace} from './factWorkspace.js';
import {resolveFeedback} from './factFeedback.js';
import {sourceDetail} from './routes/sourceQueue.js';
let running=false;
/** Preserve old human refusals while routing their pending work through the new consumer. */
export async function adoptLegacyFactFeedbackOnce(database:Pick<Pool,'connect'>=pool){
  if(running)return;running=true;
  const client=await database.connect().catch(error=>{running=false;throw error;});
  try{
    await client.query('BEGIN');
    if(!(await client.query("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-fact-feedback-adoption')) AS locked")).rows[0]?.locked){await client.query('ROLLBACK');return;}
    const legacy=(await client.query(`SELECT d.*,c.source_document_id FROM source_page_decisions d
      JOIN source_cycles c ON c.id=d.cycle_id WHERE d.decision='sent_back' AND c.state='active'
      AND EXISTS(SELECT 1 FROM codex_jobs j WHERE j.resource_type='source_page_decision' AND j.resource_id=d.id AND j.state IN('queued','rate_limited','failed'))
      AND NOT EXISTS(SELECT 1 FROM source_refusal_diagnoses r WHERE r.decision_id=d.id)
      AND NOT EXISTS(SELECT 1 FROM fact_feedback_batches b WHERE b.legacy_decision_id=d.id)
      ORDER BY d.created_at LIMIT 1`)).rows[0];
    if(!legacy){await client.query('COMMIT');return;}
    await client.query('SELECT id FROM source_documents WHERE id=$1 FOR UPDATE',[legacy.source_document_id]);
    const detail=await sourceDetail(client,String(legacy.source_document_id));
    const page=detail.pages.find(p=>p.id===legacy.source_page_id);
    const workspace=await boundFactWorkspace(client,String(legacy.source_document_id));
    const current=workspace.runId===legacy.cycle_id&&page?.evidenceSha256===legacy.evidence_sha256&&page?.proposedOutputSha256===legacy.proposed_output_sha256;
    {
      const decisions=current?workspace.subjects.flatMap(subject=>subject.facts.filter(fact=>fact.citation.pageId===legacy.source_page_id&&fact.decision!=='approved')
        .map(fact=>({subjectKey:subject.key,field:fact.field,factSha256:fact.factSha256,evidenceSha256:fact.citation.evidenceSha256,decision:'rejected' as const,note:''}))):[];
      // Old prompts had no mention semantics; preserve them literally.
      const snapshot=resolveFeedback(workspace,{requestId:String(legacy.request_id),runId:workspace.runId!,decisions});
      const batch=(await client.query(`INSERT INTO fact_feedback_batches(source_id,source_document_id,ingestion_run_id,reviewer_user_id,
        request_id,review_revision,prompt,targets,mentions,legacy_decision_id) VALUES($1,$1,$2,$3,$4,$5,$6,$7::jsonb,'[]',$8) RETURNING id`,
        [legacy.source_document_id,legacy.cycle_id,legacy.actor_user_id,legacy.request_id,workspace.reviewRevision??legacy.evidence_sha256,legacy.feedback_prompt,JSON.stringify(snapshot.targets),legacy.id])).rows[0]!;
      if(snapshot.targets.length)await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json) VALUES('targeted_repair','fact_feedback',$1,$2::jsonb)`,
        [batch.id,JSON.stringify({task:'repair_fact_feedback',ingestionRunId:workspace.runId})]);
    }
    await client.query('COMMIT');
  }catch(error){await client.query('ROLLBACK');throw error;}finally{client.release();running=false;}
}
