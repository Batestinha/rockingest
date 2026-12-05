import {open} from 'node:fs/promises';

const path='/run/topomare/workload-summary/rockingest-native-clients.json';
const states=['no_change','current','candidate_required','qualifying','activating','blocked','frozen'] as const;
const providers=['openai','anthropic','google','xai'] as const;
const roles=['host','engine','auto_patch','source','pipeline'] as const;
type Signal={provider:string;role:string;code:string;model?:string};
type CatalogStatus={registeredAccounts:number;disabledAccounts:number;engineObserved:number;engineAliasesOnly:number;engineUnavailable:number;observedAt:string};
export type NativeClientStatus={state:string;checkedAt:string|null;reason:string;signals:Signal[];catalogStatus:CatalogStatus|null};

/** A host-owned status projection, never provider settings or credentials. */
export async function nativeClientStatus():Promise<NativeClientStatus>{
  const unavailable:NativeClientStatus={state:'unknown',checkedAt:null,reason:'native_client_update_status_unavailable',signals:[],catalogStatus:null};
  try{
    const fd=await open(path,'r');
    try{
      const stat=await fd.stat();
      if(!stat.isFile()||stat.size<1||stat.size>65536)return unavailable;
      const body=JSON.parse(await fd.readFile({encoding:'utf8'}));
      if(body?.contract!=='rockingest.native-client-update-status.v1'||
         !states.some(s=>s===body.state)||typeof body.checkedAt!=='string'||
         !Number.isFinite(Date.parse(body.checkedAt))||Date.parse(body.checkedAt)>Date.now()+180000||
         typeof body.reason!=='string'||!/^[a-z0-9_;:-]{1,240}$/.test(body.reason)||!Array.isArray(body.signals)||body.signals.length>512)
        return unavailable;
      const signals:Signal[]=body.signals.filter((row:unknown):row is Signal=>{
        if(!row||typeof row!=='object')return false;
        const s=row as Partial<Signal>;
        return providers.some(p=>p===s.provider)&&roles.some(r=>r===s.role)&&
          typeof s.code==='string'&&/^[A-Za-z0-9_-]{1,80}$/.test(s.code);
      }).map((signal:Signal)=>({provider:signal.provider,role:signal.role,code:signal.code,
        ...(typeof signal.model==='string'&&/^[A-Za-z0-9._:/-]{1,160}$/.test(signal.model)?{model:signal.model}:{})}));
      const c=body.catalogStatus;
      const counts=['registeredAccounts','disabledAccounts','engineObserved','engineAliasesOnly','engineUnavailable'];
      const catalogStatus:CatalogStatus|null=c&&counts.every(k=>Number.isInteger(c[k])&&c[k]>=0&&c[k]<=32)&&
        typeof c.observedAt==='string'&&Number.isFinite(Date.parse(c.observedAt))?
        {registeredAccounts:c.registeredAccounts,disabledAccounts:c.disabledAccounts,engineObserved:c.engineObserved,
         engineAliasesOnly:c.engineAliasesOnly,engineUnavailable:c.engineUnavailable,observedAt:c.observedAt}:null;
      return {state:body.state,checkedAt:body.checkedAt,reason:body.reason,signals,catalogStatus};
    }finally{await fd.close();}
  }catch{return unavailable;}
}

export function nativeClientMetrics(status:NativeClientStatus,now=Date.now()):string{
  const age=status.checkedAt===null?-1:Math.floor((now-Date.parse(status.checkedAt))/1000);
  const rows=[
    '# TYPE rockingest_native_client_update_alert gauge',
    'rockingest_native_client_update_alert '+Number(['blocked','unknown'].includes(status.state)),
    '# TYPE rockingest_native_client_update_age_seconds gauge',
    'rockingest_native_client_update_age_seconds '+age,
    '# TYPE rockingest_native_client_frozen gauge',
    'rockingest_native_client_frozen '+Number(status.state==='frozen'),
    '# TYPE rockingest_native_client_catalog_unavailable gauge',
    'rockingest_native_client_catalog_unavailable '+(status.catalogStatus?.engineUnavailable??-1),
    '# TYPE rockingest_native_client_drift gauge',
  ];
  for(const provider of providers)for(const role of roles)
    rows.push('rockingest_native_client_drift{provider="'+provider+'",role="'+role+'"} '+
      Number(status.signals.some(s=>s.provider===provider&&s.role===role)));
  return rows.join('\n')+'\n';
}
