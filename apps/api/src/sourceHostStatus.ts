import {open} from 'node:fs/promises';

export function projectSourceHostStatus(value:unknown,now=Date.now()):{state:'idle'|'busy'|'paused'|'unknown';observedAt:string|null}{
  const row=value as Record<string,unknown>|null;
  const at=typeof row?.observedAt==='string'?Date.parse(row.observedAt):NaN;
  if(row?.schemaVersion!=='topomare.workload-summary.v1'||row.availability!=='current'||!Number.isFinite(at)||now-at>120000||at>now+30000)
    return {state:'unknown',observedAt:null};
  const state=row.state==='idle'||row.state==='quiet'?'idle':row.state==='busy'||row.state==='working'||row.state==='waiting_for_capacity'?'busy':
    row.state==='paused'?'paused':'unknown';
  return {state,observedAt:new Date(at).toISOString()};
}
export async function sourceHostStatus(){
  try{
    const file=await open('/run/topomare/workload-summary/status.json','r');
    try{const bytes=Buffer.alloc(65537),{bytesRead}=await file.read(bytes,0,bytes.length,0);
      if(bytesRead>65536)return projectSourceHostStatus(null);
      return projectSourceHostStatus(JSON.parse(bytes.subarray(0,bytesRead).toString('utf8')));
    }finally{await file.close();}
  }catch{return projectSourceHostStatus(null);}
}
