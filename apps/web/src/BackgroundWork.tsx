import {useCallback,useEffect,useRef,useState} from 'react';
import {Button,Empty,Popover,Progress,Typography} from 'antd';
import {z} from 'zod';
import {t} from './i18n.js';

/* The same look as the other applications' header chip (Rockexplorer BackgroundWorkChip), fed by this workspace's
 * /background-work: the engine's own tasks and whether the host is holding background work back for people. */
const Time=z.string().datetime({offset:true});
const TaskSchema=z.object({
  id:z.string().min(3).max(200),activity:z.string().min(1).max(80),title:z.string().min(1).max(240),
  state:z.string().max(40),startedAt:Time.nullable(),stage:z.string().max(100).nullable(),
  progress:z.object({completed:z.number().nonnegative(),total:z.number().positive(),unit:z.string().max(20)}).nullable(),
  path:z.string().max(512).nullable(),
}).passthrough();
const WorkSchema=z.object({
  schemaVersion:z.literal('topomare.background-work.v1'),
  interactive:z.object({state:z.enum(['interactive','idle','unknown'])}).passthrough(),
  tasks:z.array(TaskSchema).max(100),
  counts:z.object({running:z.number().int().nonnegative(),waiting:z.number().int().nonnegative(),attention:z.number().int().nonnegative()}),
}).passthrough();
type Work=z.infer<typeof WorkSchema>;type Task=z.infer<typeof TaskSchema>;

const VISIBLE_MS=30_000,OPEN_MS=10_000,MAX_BACKOFF_MS=300_000;
const ATTENTION=new Set(['failed','blocked','interrupted','expired','rolled_back']);
const WAITING=new Set(['waiting','retrying','paused','deferred','queued','rate_limited']);
const tone=(state:string)=>ATTENTION.has(state)?'attention':WAITING.has(state)?'waiting':state==='running'||state==='progressed'?'running':'done';
const ACTIVITIES:Record<string,string>={'content-review':'Reading and checking','guide-processing':'Guide processing',
  'automation':'Parser self-checks','web-captures':'Source capture'};
const STATES:Record<string,string>={running:'running',waiting:'waiting',retrying:'retrying',queued:'queued',rate_limited:'waiting for a model',
  blocked:'needs attention',failed:'failed',interrupted:'interrupted',paused:'paused',succeeded:'done'};
function ago(iso:string|null,now:number){
  if(!iso)return null;const minutes=Math.max(0,Math.round((now-Date.parse(iso))/60_000));
  if(minutes<1)return t('just now');if(minutes<60)return t('{0} min ago',minutes);
  const hours=Math.round(minutes/60);return hours<48?t('{0} h ago',hours):t('{0} days ago',Math.round(hours/24));
}

/** The workspace's background work, in its header. Polled every 30 s while visible, every 10 s while open, never in hidden tabs. */
export function BackgroundWork({endpoint}:{endpoint:string}){
  const [work,setWork]=useState<Work|null>(null);const [hidden,setHidden]=useState(false);const [open,setOpen]=useState(false);
  const failures=useRef(0),timer=useRef<ReturnType<typeof setTimeout>|undefined>(undefined),openRef=useRef(false);
  openRef.current=open;
  const schedule=useCallback((poll:()=>void)=>{
    if(timer.current)clearTimeout(timer.current);
    if(document.visibilityState==='hidden')return;
    const base=openRef.current?OPEN_MS:VISIBLE_MS,wait=failures.current?Math.min(MAX_BACKOFF_MS,base*2**failures.current):base;
    timer.current=setTimeout(poll,wait);
  },[]);
  const poll=useCallback(async()=>{
    try{
      const reply=await fetch(endpoint,{credentials:'same-origin',headers:{accept:'application/json'}});
      if(reply.status===401||reply.status===403){setHidden(true);return;}
      if(!reply.ok)throw Error(String(reply.status));
      const parsed=WorkSchema.safeParse(await reply.json());
      if(!parsed.success)throw Error('unreadable');
      failures.current=0;setHidden(false);setWork(parsed.data);
    }catch{failures.current=Math.min(failures.current+1,8);}
    schedule(()=>void poll());
  },[endpoint,schedule]);
  useEffect(()=>{
    void poll();
    const visibility=()=>{if(document.visibilityState==='visible')void poll();else if(timer.current)clearTimeout(timer.current);};
    document.addEventListener('visibilitychange',visibility);
    return()=>{document.removeEventListener('visibilitychange',visibility);if(timer.current)clearTimeout(timer.current);};
  },[poll]);
  useEffect(()=>{if(open)void poll();},[open,poll]);
  if(hidden||!work)return null;
  const now=Date.now(),running=work.counts.running,held=work.interactive.state==='interactive';
  const chipTone=work.counts.attention?'attention':running?'running':work.counts.waiting?'waiting':'idle';
  const groups=new Map<string,Task[]>();for(const task of work.tasks)groups.set(task.activity,[...(groups.get(task.activity)??[]),task]);
  const content=<div className="background-work" role="dialog" aria-label={t('Background work')}>
    {held?<Typography.Text type="secondary">{t('Held back while the apps are in use')}</Typography.Text>:null}
    {!work.tasks.length?<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={running||work.counts.waiting?
      t('{0} running, {1} waiting',running,work.counts.waiting):t('No background work')}/>:
      [...groups].map(([activity,tasks])=><section key={activity} className="background-work-group">
        <Typography.Text strong>{t(ACTIVITIES[activity]??activity)}</Typography.Text>
        {tasks.map(task=><div key={task.id} className="background-work-task">
          <div className="background-work-task-title">
            {task.path?<a href={task.path}>{task.title}</a>:<span>{task.title}</span>}
            <span className="background-chip" data-tone={tone(task.state)}>{t(STATES[task.state]??task.state)}</span></div>
          {task.stage?<Typography.Text type="secondary">{t(task.stage)}</Typography.Text>:null}
          {task.progress?<Progress size="small" percent={Math.round(100*task.progress.completed/task.progress.total)}/>:null}
          {task.startedAt?<Typography.Text type="secondary">{t('Started {0}',ago(task.startedAt,now)!)}</Typography.Text>:null}
        </div>)}
      </section>)}
  </div>;
  return <Popover trigger="click" placement="bottomRight" open={open} onOpenChange={setOpen} content={content} title={t('Background work')}>
    <Button type="text" className="background-work-button" aria-haspopup="dialog" aria-expanded={open}>
      <span className="background-chip" data-tone={chipTone}><span className="background-chip-dot" aria-hidden="true"/>
        {t('Background · {0} running',running)}</span>
    </Button>
  </Popover>;
}
