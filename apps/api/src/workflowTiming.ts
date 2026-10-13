export interface ClockEvent {event:string;created_at:Date|string;evidence?:{outageId?:string}}
/** Only recorded suspension or actual service downtime stops the active clock.
 * Provider limits, resource waits, failures and retries remain active time.
 */
export function workflowPauseWindows(events:ClockEvent[],start:number,end:number):[number,number][]{
  const open=new Map<string,number>();const intervals:[number,number][]=[];
  for(const item of [...events].sort((a,b)=>new Date(a.created_at).getTime()-new Date(b.created_at).getTime())){
    const at=Math.max(start,Math.min(end,new Date(item.created_at).getTime()));
    const channel=item.event.startsWith('automation_')?'automation':item.event.startsWith('downtime_')
      ?'outage:'+item.evidence?.outageId:'source';
    if(['automation_paused','suspended','downtime_started'].includes(item.event)){
      if(!open.has(channel))open.set(channel,at);
    }else if(['automation_resumed','resumed','downtime_ended'].includes(item.event)){
      const began=open.get(channel);if(began!==undefined){intervals.push([began,at]);open.delete(channel);}
    }
  }
  for(const began of open.values())intervals.push([began,end]);
  return intervals;
}
export function workflowTiming(run:{accepted_at:Date|string;started_at:Date|string;completed_at:Date|string|null},
  events:ClockEvent[],now=new Date()){
  const start=new Date(run.started_at).getTime();const end=new Date(run.completed_at??now).getTime();
  const intervals=workflowPauseWindows(events,start,end);
  let excluded=0;let through=start;
  for(const [from,to] of intervals.sort((a,b)=>a[0]-b[0])){
    excluded+=Math.max(0,to-Math.max(from,through));through=Math.max(through,to);
  }
  const real=Math.max(0,end-start)/1000;
  return {originalRealSeconds:Math.max(0,end-new Date(run.accepted_at).getTime())/1000,
    runRealSeconds:real,runActiveSeconds:Math.max(0,real-excluded/1000),excludedSeconds:excluded/1000};
}
