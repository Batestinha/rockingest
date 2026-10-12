type Result = Record<string, unknown>;

/** Only the workflow's provider-deferral paths return a retry date. */
export function candidateFailureAction(code:string,nextRetryAt:string|null):'rate_limited'|'auth_degraded'|'failed' {
  if(code==='subscription_rate_limited')return 'rate_limited';
  return nextRetryAt!==null||code==='codex_auth_unavailable'?'auth_degraded':'failed';
}

export function candidateWorkerOutcome(result:Result):'deferred'|'idle'|'failed'|'progressed'|'completed' {
  const action=String(result.action);
  if(action==='failed')return 'failed';
  const progressed=typeof result.completedJobs==='number'&&Number.isSafeInteger(result.completedJobs)&&result.completedJobs>0;
  if(result.nextRetryAt||['paused','lease_busy','rate_limited','auth_degraded'].includes(action)||
    (action==='review_quantum_checkpoint'&&result.completedJobs===0))return progressed?'progressed':'deferred';
  if(['idle','no_longer_eligible','no_eligible_candidates'].includes(action))return 'idle';
  return result.more?'progressed':'completed';
}

export function candidateCallBudget(timeoutSeconds:number,quantumSeconds:number):number {
  if(!Number.isFinite(timeoutSeconds)||timeoutSeconds<1||!Number.isFinite(quantumSeconds)||quantumSeconds<120)
    throw new Error('Invalid candidate-review allocation budget');
  return Math.min(timeoutSeconds,690,quantumSeconds-90);
}

export function remainingCandidateBudget(deadline:number,now=performance.now()):number {
  const remaining=Math.floor((deadline-now)/1000);
  if(remaining<1)throw new Error('candidate_quantum_exhausted');
  return remaining;
}

/** Fast jobs share one allocation; a started slow call retains its original budget. */
export async function runCandidateQuantum(run:(deadline:number)=>Promise<Result>,budgetSeconds:number,
  now:()=>number=()=>performance.now()):Promise<Result> {
  const started=now(),deadline=started+budgetSeconds*1000;
  const headroom=Math.min(60,budgetSeconds/2)*1000;
  let completedJobs=0;
  while(completedJobs<32){
    if(completedJobs&&(now()-started>=Math.min(120,budgetSeconds)*1000||deadline-now()<headroom))
      return {action:'review_quantum_checkpoint',completedJobs,more:true};
    const result=await run(deadline),action=String(result.action);
    if(action==='idle')return completedJobs?{action:'review_jobs_completed',completedJobs}:result;
    if(result.nextRetryAt||['paused','lease_busy','rate_limited','auth_degraded','failed',
      'review_quantum_checkpoint'].includes(action))return {...result,completedJobs};
    completedJobs++;
  }
  return {action:'review_quantum_checkpoint',completedJobs,more:true};
}
