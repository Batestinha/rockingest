import type {SourceProgress} from '@topomare/rockingest-core';

export interface StageTask {
  run_id:string;stage:string;state:string;runnable:boolean;blocked_reason:string|null;
  eligible_at:unknown;last_progress_at:unknown;available_at:unknown;
}
const time=(value:unknown):number=>value instanceof Date?value.getTime():typeof value==='string'?Date.parse(value):NaN;
const external=(reason:string|null)=>Boolean(reason&&[
  'automation_paused','web_monitor_paused','agent_assignment_unavailable','agent_auth_unavailable',
  'agent_account_cooldown','connection_check_required',
].includes(reason));

/** A stage clock follows committed output, never dispatches or heartbeats.
 * Ready work elsewhere in the same stage must not inherit an external wait.
 * Dependencies and measured capacity waits are distinct from useful progress.
 */
export function workflowStageIssues(tasks:StageTask[],options:{now?:number;resumedAt?:unknown;
  capacityWindows?:Record<string,[number,number][]>;paused?:boolean}={}):SourceProgress['issues']{
  if(options.paused)return [];
  const now=options.now??Date.now(),resumed=time(options.resumedAt);
  const groups=new Map<string,StageTask[]>();
  for(const task of tasks){
    const key=task.run_id+':'+task.stage;
    groups.set(key,[...groups.get(key)??[],task]);
  }
  const issues:SourceProgress['issues']=[];
  for(const group of groups.values()){
    const pending=group.filter(task=>task.state!=='completed'&&!external(task.blocked_reason)&&
      task.blocked_reason!=='prerequisites_pending'&&
      (task.state==='running'||task.runnable||['retrying','defective'].includes(task.state)&&time(task.available_at)<=now));
    if(!pending.length)continue;
    const eligible=pending.map(task=>time(task.eligible_at)).filter(Number.isFinite);
    if(!eligible.length)continue;
    const checkpoints=group.map(task=>time(task.last_progress_at)).filter(Number.isFinite);
    const since=Math.max(Math.min(...eligible),...checkpoints,Number.isFinite(resumed)?resumed:0);
    let excluded=0,end=since;
    for(const [a,b] of [...options.capacityWindows?.[group[0]!.stage]??[]].sort((a,b)=>a[0]-b[0])){
      if(!Number.isFinite(a)||!Number.isFinite(b)||b>now||b<=a)continue;
      const start=Math.max(since,end,a),until=Math.min(now,b);
      excluded+=Math.max(0,until-start);end=Math.max(end,until);
    }
    const elapsed=Math.max(0,now-since-excluded);
    if(elapsed<15*60*1000)continue;
    issues.push({kind:'defect',stage:group[0]!.stage,code:'durable_progress_stalled',count:1,retryAt:null,
      message:`No completed work in this stage for ${Math.floor(elapsed/60000)} minutes${excluded?' excluding measured resource waits':''}; automatic recovery is overdue`});
  }
  return issues;
}
