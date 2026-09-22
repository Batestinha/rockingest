import { randomUUID } from 'node:crypto';
import { readFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { atomicJson } from '../../scripts/lib/release-journal.mjs';

// The caller holds the OS heavy-work lock. Scheduling stays enabled: admission
// observes that lock, so a killed release cannot leave a stopped timer behind.
export async function withMaintenance({ directory, intent, scheduler, recover }, work) {
  await mkdir(directory,{recursive:true,mode:0o700});
  const current=path.join(directory,'current.json');
  const previous=await readFile(current,'utf8').then(JSON.parse).catch(error=>{
    if(error.code==='ENOENT')return null;throw error;
  });
  if(previous?.state==='running') {
    await recover(previous);
    await atomicJson(path.join(directory,`${previous.id}.json`),{...previous,state:'interrupted',finishedAt:new Date().toISOString()});
  }
  const enabled=await scheduler.enabled();
  if(enabled)await scheduler.start();
  const record={schemaVersion:'rockingest.maintenance-run.v1',id:randomUUID(),intent,
    state:'running',schedulerEnabled:enabled,startedAt:new Date().toISOString()};
  await atomicJson(current,record);
  let state='failed';
  try {
    const result=await work();state='succeeded';return result;
  } finally {
    // Also applies to failed checks, cancellation and admission deferrals.
    if(enabled)await scheduler.start();
    const receipt={...record,state,finishedAt:new Date().toISOString()};
    await atomicJson(path.join(directory,`${record.id}.json`),receipt);
    await atomicJson(current,receipt);
  }
}
