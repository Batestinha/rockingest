import {open} from 'node:fs/promises';
import {z} from 'zod';
import type {EvidenceClient} from './evidenceReviewStore.js';

const Capacity=z.object({availableMiB:z.number().nonnegative(),requiredMiB:z.number().nonnegative(),
  workerMiB:z.number().nonnegative(),hostReserveMiB:z.number().nonnegative(),
  unusedActiveReservationMiB:z.number().nonnegative()}).strict();
const Job=z.object({job:z.string(),serviceClass:z.enum(['foreground','background']),queuedAt:z.string().datetime({offset:true}),
  code:z.string(),retryAt:z.string().datetime({offset:true}).nullable(),starved:z.boolean().optional(),capacity:Capacity.optional()}).strict();
const Window=z.tuple([z.number().finite().nonnegative(),z.number().finite().nonnegative()]).refine(([a,b])=>b>a);
const Snapshot=z.object({schemaVersion:z.literal('topomare.work-admission.v1'),observedAt:z.string().datetime({offset:true}),jobs:z.array(Job).max(100),
  activeJobs:z.array(z.string()).max(100).optional(),
  capacityBlockedJobs:z.array(z.string()).max(100).optional(),
  capacityWindows:z.record(z.string(),z.array(Window).max(2048)).refine(value=>Object.keys(value).length<=100).optional()}).strict();
type CapacityWindow=[number,number];
function mergedWindows(rows:CapacityWindow[],until:number):CapacityWindow[]{
  const output:CapacityWindow[]=[];
  for(const [start,end] of rows.filter(([,end])=>end<=until).sort((a,b)=>a[0]-b[0])){
    const last=output.at(-1);
    if(last&&start<=last[1])last[1]=Math.max(last[1],end);else output.push([start,end]);
  }
  return output;
}
function intersectWindows(left:CapacityWindow[],right:CapacityWindow[]):CapacityWindow[]{
  const output:CapacityWindow[]=[];let i=0,j=0;
  while(i<left.length&&j<right.length){
    const [a,b]=left[i]!,[c,d]=right[j]!;
    if(Math.min(b,d)>Math.max(a,c))output.push([Math.max(a,c),Math.min(b,d)]);
    if(b<=d)i++;else j++;
  }
  return output;
}
function snapshot(value:unknown,now:number){
  const result=Snapshot.safeParse(value);
  if(!result.success||now-Date.parse(result.data.observedAt)>120000||Date.parse(result.data.observedAt)>now+30000)return null;
  return result.data;
}
export function projectSourceAdmission(value:unknown,jobs:Record<string,string>,now=Date.now()){
  const result=snapshot(value,now);
  if(!result)return [];
  return result.jobs.filter(row=>Object.hasOwn(jobs,row.job)).map(row=>({stage:jobs[row.job]!,job:row.job,
    reason:row.code,queuedAt:row.queuedAt,retryAt:row.retryAt,starved:row.starved??false,capacity:row.capacity??null}));
}
export function projectSourceCapacityWindows(value:unknown,jobs:Record<string,string>,now=Date.now()):Record<string,CapacityWindow[]>{
  const result=snapshot(value,now);
  if(!result?.capacityWindows||!result.activeJobs)return {};
  const observed=Date.parse(result.observedAt);
  return stageWindows(result.capacityWindows,jobs,Math.min(observed,now));
}
function stageWindows(windows:Record<string,CapacityWindow[]>,jobs:Record<string,string>,until:number){
  const stages=new Map<string,string[]>();
  // The source determines which clocks are eligible. A current host queue entry
  // can disappear between quanta; that must not erase previously measured waits.
  for(const [job,stage] of Object.entries(jobs))stages.set(stage,[...(stages.get(stage)??[]),job]);
  const output:Record<string,CapacityWindow[]>={};
  for(const [stage,roles] of stages){
    let common:CapacityWindow[]|null=null;
    for(const role of roles){
      const observed=mergedWindows(windows[role]??[],until);
      // Every currently relevant worker must have been unable to proceed.
      // Missing history is uncertainty, never credit against the stall clock.
      common=common===null?observed:intersectWindows(common,observed);
    }
    output[stage]=common??[];
  }
  return output;
}
async function readAdmission(){
  try{
    const file=await open('/run/topomare/workload-summary/admission-details.json','r');
    try{
      const maximum=2*1024*1024,metadata=await file.stat();
      if(!metadata.isFile()||metadata.size>maximum)return null;
      const bytes=Buffer.alloc(metadata.size+1),{bytesRead}=await file.read(bytes,0,bytes.length,0);
      if(bytesRead>metadata.size)return null;
      return snapshot(JSON.parse(bytes.subarray(0,bytesRead).toString('utf8')),Date.now());
    }finally{await file.close();}
  }catch{return null;}
}

/** Read only root-published observations; API requests cannot supply clock credit. */
export async function retainSourceAdmission(client:EvidenceClient){
  const value=await readAdmission();if(!value?.capacityWindows)return;
  const until=Math.min(Date.now(),Date.parse(value.observedAt));
  const windows=Object.fromEntries(Object.entries(value.capacityWindows)
    .filter(([job])=>/^rockingest-[a-z0-9-]{1,53}$/u.test(job))
    .map(([job,rows])=>[job,mergedWindows(rows,until)]));
  await client.query('SELECT rockingest_record_capacity_waits($1)',[windows]);
}

export async function sourceAdmission(jobs:Record<string,string>,capacityJobs=jobs,
  accounting?:{client:EvidenceClient;since:number}){
  const value=await readAdmission();
  const windows:Record<string,CapacityWindow[]>=Object.fromEntries(Object.entries(value?.capacityWindows??{})
    .map(([job,rows])=>[job,mergedWindows(rows,Math.min(Date.now(),Date.parse(value!.observedAt)))]));
  if(accounting&&Number.isFinite(accounting.since)&&Object.keys(capacityJobs).length){
    const rows=(await accounting.client.query(`SELECT job,lower(measured)::text AS start,upper(measured)::text AS finish
      FROM workflow_capacity_accounting CROSS JOIN LATERAL unnest(windows) AS measured
      WHERE job=ANY($1::text[]) AND upper(measured)>$2::bigint`,[Object.keys(capacityJobs),Math.floor(accounting.since)])).rows;
    for(const row of rows)(windows[String(row.job)]??=[]).push([Number(row.start),Number(row.finish)]);
  }
  return {waits:projectSourceAdmission(value,jobs),capacityWindows:stageWindows(windows,capacityJobs,Date.now())};
}
