import {open} from 'node:fs/promises';
import {z} from 'zod';

const Capacity=z.object({availableMiB:z.number().nonnegative(),requiredMiB:z.number().nonnegative(),
  workerMiB:z.number().nonnegative(),hostReserveMiB:z.number().nonnegative(),
  unusedActiveReservationMiB:z.number().nonnegative()}).strict();
const Job=z.object({job:z.string(),serviceClass:z.enum(['foreground','background']),queuedAt:z.string().datetime({offset:true}),
  code:z.string(),retryAt:z.string().datetime({offset:true}).nullable(),starved:z.boolean().optional(),capacity:Capacity.optional()}).strict();
const Snapshot=z.object({schemaVersion:z.literal('topomare.work-admission.v1'),observedAt:z.string().datetime({offset:true}),jobs:z.array(Job).max(100)}).strict();
export function projectSourceAdmission(value:unknown,jobs:Record<string,string>,now=Date.now()){
  const result=Snapshot.safeParse(value);
  if(!result.success||now-Date.parse(result.data.observedAt)>120000||Date.parse(result.data.observedAt)>now+30000)return [];
  return result.data.jobs.filter(row=>Object.hasOwn(jobs,row.job)).map(row=>({stage:jobs[row.job]!,job:row.job,
    reason:row.code,queuedAt:row.queuedAt,retryAt:row.retryAt,starved:row.starved??false,capacity:row.capacity??null}));
}
export async function sourceAdmission(jobs:Record<string,string>){
  try{
    const file=await open('/run/topomare/workload-summary/admission-details.json','r');
    try{
      const bytes=Buffer.alloc(65537),{bytesRead}=await file.read(bytes,0,bytes.length,0);
      return bytesRead>65536?[]:projectSourceAdmission(JSON.parse(bytes.subarray(0,bytesRead).toString('utf8')),jobs);
    }finally{await file.close();}
  }catch{return [];}
}
