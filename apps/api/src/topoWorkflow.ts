import type {Pool} from 'pg';
import {enqueueTopoRecords,materializeTopoJob} from './topoRecordStore.js';
import {WorkflowClaim,transition,workflowOutput} from './workflow.js';

/** Native admitted work: image validation and topo materialization are heavy. */
export async function executeTopoWorkflow(pool:Pool,claim:WorkflowClaim):Promise<void>{
  await workflowOutput(pool,claim,async client=>{
    if(claim.task.kind==='source.topo_plan'){
      const job=await enqueueTopoRecords(client,String(claim.task.input.sourceDocumentId));
      if(!job)throw new Error('topo_work_registration_missing');
      await claim.finish(client,{topoJobId:String(job.id)});return;
    }
    if(claim.task.kind!=='topo.finalize')throw new Error('invalid_topo_workflow_kind');
    const job=(await client.query(`SELECT j.* FROM topo_record_jobs j JOIN topo_workflow_phases phase ON phase.job_id=j.id
      WHERE j.id=$1 AND phase.finalize_task_id=$2 AND j.state='passes_complete' FOR UPDATE OF j`,
      [claim.task.input.jobId,claim.task.id])).rows[0];
    if(!job)throw new Error('topo_phase_binding_missing');
    await client.query('SELECT id FROM source_documents WHERE id=$1 FOR UPDATE',[job.source_document_id]);
    await client.query("UPDATE topo_record_jobs SET state='finalizing',updated_at=now() WHERE id=$1",[job.id]);
    const revision=await materializeTopoJob(client,job);
    if(revision){await claim.finish(client,{topoJobId:String(job.id),revisionId:revision});return;}
    const phase=Number(claim.task.input.phase)+1;
    const input={...claim.task.input,phase};
    const recovery=(await client.query('SELECT input_json FROM topo_record_jobs WHERE id=$1',[job.id])).rows[0].input_json;
    const passes=await transition(client,'enqueue',{runId:claim.task.run_id,key:`topo:${job.id}:${phase}:passes`,
      kind:'topo.passes',executor:'rockingest-topo-records',serviceClass:'background',input,dependencies:[claim.task.id],
      retryAt:new Date(Date.now()+(phase>1?300_000:0)).toISOString(),reason:'topo_verification_discrepancy',
      interruptionClass:phase>1?'defective':'working'});
    const finalize=await transition(client,'enqueue',{runId:claim.task.run_id,key:`topo:${job.id}:${phase}:finalize`,
      kind:'topo.finalize',executor:'rockingest-candidate-review',serviceClass:'background',input,dependencies:[passes.id]});
    await client.query('INSERT INTO topo_workflow_phases(job_id,phase,pass_task_id,finalize_task_id) VALUES($1,$2,$3,$4)',
      [job.id,phase,passes.id,finalize.id]);
    await claim.finish(client,{topoJobId:String(job.id),discrepancyPhaseRegistered:phase,
      issues:recovery.verificationIssues,retryPlan:recovery.retryPlan});
  });
}
