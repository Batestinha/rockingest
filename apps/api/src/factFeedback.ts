import {factReference,promptMentions,type FactWorkspace,type FactDecisionInputSchema} from '@topomare/rockingest-core';
import type {z} from 'zod';
import {evidenceHash,EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';

export function resolveFeedback(workspace:FactWorkspace,input:z.infer<typeof FactDecisionInputSchema>){
  const prompt=input.feedback?.prompt??'';
  if(input.feedback&&input.feedback.reviewRevision!==workspace.reviewRevision)
    throw new EvidenceReviewError(409,'stale_fact_references','The fact references changed. Refresh while keeping your feedback draft.');
  const tokens=promptMentions(prompt);
  if(input.feedback&&evidenceHash([...tokens].sort())!==evidenceHash([...new Set(input.feedback.mentions)].sort()))
    throw new EvidenceReviewError(400,'invalid_fact_mentions','Resolve all fact mentions before submitting.');
  const snapshot=(subject:FactWorkspace['subjects'][number],fact:typeof subject.facts[number])=>({
    subjectKey:subject.key,subjectName:subject.name,subjectKind:subject.kind,rowNumber:subject.rowNumber,
    field:fact.field,value:fact.value,factSha256:fact.factSha256,citation:fact.citation,
    sourceLocations:fact.sourceLocations??[],removed:fact.removed});
  const mentions=tokens.map(token=>{
    const ref=factReference(workspace,token);
    if(!ref)throw new EvidenceReviewError(400,'invalid_fact_mention',`${token} does not identify a row or populated cell.`);
    return {token,subjectKey:ref.subject.key,subjectName:ref.subject.name,subjectKind:ref.subject.kind,
      rowNumber:ref.subject.rowNumber,section:ref.subject.section,field:ref.field,
      facts:ref.facts.map(fact=>snapshot(ref.subject,fact))};
  });
  if(Buffer.byteLength(JSON.stringify(mentions))>96000)
    throw new EvidenceReviewError(400,'fact_feedback_context_too_large','Mention fewer rows or specific cells so Rockingest can inspect their evidence together.');
  const keys=new Set(input.decisions.filter(d=>d.decision==='rejected').map(d=>`${d.subjectKey}/${d.field}`));
  const targets=workspace.subjects.flatMap(subject=>subject.facts.filter(fact=>keys.has(fact.key)).map(fact=>snapshot(subject,fact)));
  return {prompt,mentions,targets};
}
export async function enqueueFactFeedback(client:EvidenceClient,workspace:FactWorkspace,input:z.infer<typeof FactDecisionInputSchema>,actor:string){
  const feedback=resolveFeedback(workspace,input);
  if(!feedback.targets.length)return null;
  const batch=(await client.query(`INSERT INTO fact_feedback_batches(source_id,source_document_id,ingestion_run_id,
    reviewer_user_id,request_id,review_revision,prompt,targets,mentions) VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb)
    RETURNING id`,[workspace.sourceId,workspace.documentId,workspace.runId,actor,input.requestId,workspace.reviewRevision,
    feedback.prompt,JSON.stringify(feedback.targets),JSON.stringify(feedback.mentions)])).rows[0]!;
  await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
    VALUES('targeted_repair','fact_feedback',$1,$2::jsonb)`,[batch.id,JSON.stringify({task:'repair_fact_feedback',ingestionRunId:workspace.runId})]);
  return String(batch.id);
}
