import {AsyncLocalStorage} from 'node:async_hooks';
import {createHash,randomUUID} from 'node:crypto';
import type {Pool,PoolClient} from 'pg';

type Queryable=Pick<Pool|PoolClient,'query'>;
export interface WorkflowTask {
  id:string;run_id:string;kind:string;executor:string;service_class:string;
  state:string;claim_token:string|null;progress_units:number;
  input:Record<string,unknown>;
}
export async function transition<T=WorkflowTask>(db:Queryable,action:string,args:Record<string,unknown>={}):Promise<T>{
  return (await db.query<{result:T}>('SELECT rockingest_workflow($1,$2) AS result',[action,args])).rows[0]!.result;
}
export async function peekWorkflow(db:Queryable,executor:string,serviceClass='background',kind?:string):Promise<WorkflowTask|null>{
  if(!(await db.query<{allowed:boolean}>('SELECT rockingest_automation_allowed() AS allowed')).rows[0]?.allowed)return null;
  await transition(db,'reconcile');
  return transition<WorkflowTask|null>(db,'peek',{executor,serviceClass,kind});
}

// Hash a canonical JSON value; object insertion order is not evidence identity.
function canonical(value:unknown):unknown {
  if(value instanceof Date)return value.toISOString();
  if(Array.isArray(value))return value.map(canonical);
  if(value!==null&&typeof value==='object')return Object.fromEntries(
    Object.entries(value).sort(([a],[b])=>a<b?-1:a>b?1:0).map(([k,v])=>[k,canonical(v)]));
  return value;
}
function digest(value:unknown):string{return createHash('sha256').update(JSON.stringify(canonical(value))).digest('hex');}

const rawPools=new WeakMap<Pool,Pool>();
function raw(pool:Pool):Pool{return rawPools.get(pool)??pool;}
type Scope={claim:WorkflowClaim;pool:Pool;transaction?:PoolClient};
const scope=new AsyncLocalStorage<Scope>();

export class WorkflowClaim {
  private released=false;
  private constructor(readonly pool:Pool,private readonly owner:PoolClient,public task:WorkflowTask,
    readonly token:string,readonly leaseSeconds:number){}

  static async acquire(pool:Pool,executor:string,serviceClass='background',kind?:string,taskId?:string):Promise<WorkflowClaim|null>{
    const owner=await raw(pool).connect();const token=randomUUID();
    try{
      await owner.query("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
      await owner.query('BEGIN');
      const requestId=process.env.TOPOMARE_WORK_REQUEST_ID;
      if(requestId){
        if(!/^[a-z0-9][a-z0-9._-]{7,127}$/u.test(requestId))throw new Error('Invalid native work request identity');
        await owner.query("SELECT set_config('rockingest.host_request_id',$1,true)",[requestId]);
      }
      const allowed=(await owner.query<{allowed:boolean}>('SELECT rockingest_automation_allowed() AS allowed')).rows[0]?.allowed;
      const task=allowed?await transition<WorkflowTask|null>(owner,'claim',{
        executor,serviceClass,kind,taskId,token,leaseSeconds:900}):null;
      await owner.query('COMMIT');
      if(task)return new WorkflowClaim(pool,owner,task,token,900);
      await owner.query("SELECT pg_advisory_unlock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
      owner.release();return null;
    }catch(error){await owner.query('ROLLBACK').catch(()=>undefined);owner.release(true);throw error;}
  }
  async act(db:Queryable,action:string,args:Record<string,unknown>={}):Promise<void>{
    if(this.released)throw new Error('Workflow allocation has been released');
    this.task=await transition(db,action,{taskId:this.task.id,token:this.token,...args});
  }
  async require(db:Queryable):Promise<void>{await this.act(db,'heartbeat',{leaseSeconds:this.leaseSeconds});}
  async finish(db:Queryable,evidence:Record<string,unknown>):Promise<void>{
    await this.act(db,'finish',{sha256:digest(evidence),evidence,successors:[]});
  }
  async checkpoint(db:Queryable,key:string,evidence:Record<string,unknown>):Promise<void>{
    await this.act(db,'checkpoint',{key,sha256:digest(evidence),evidence});
  }
  async defer(db:Queryable,reason:string,state='ready',interruptionClass='working',retrySeconds?:number):Promise<void>{
    await this.act(db,'defer',{reason,state,interruptionClass,
      retryAt:retrySeconds===undefined?null:new Date(Date.now()+retrySeconds*1000).toISOString()});
  }
  async release():Promise<void>{
    if(this.released)return;this.released=true;
    try{await this.owner.query("SELECT pg_advisory_unlock(hashtext('rockingest-workflow-claim'),hashtext($1))",[this.token]);
      this.owner.release();}catch(error){this.owner.release(true);throw error;}
  }
}

export async function withWorkflowClaim<T>(claim:WorkflowClaim,operation:()=>Promise<T>):Promise<T>{
  try{return await scope.run({claim,pool:raw(claim.pool)},operation);}finally{await claim.release();}
}
/** Host accounting/provider health have their own authority, outside a source task. */
export function outsideWorkflow<T>(operation:()=>Promise<T>):Promise<T>{return scope.exit(operation);}

/** One transaction for validated output, completion and successor registration. */
export async function workflowOutput<T>(pool:Pool,claim:WorkflowClaim,operation:(client:PoolClient)=>Promise<T>):Promise<T>{
  const current=scope.getStore();
  if(current?.transaction){
    if(current.claim!==claim||current.pool!==raw(pool))throw new Error('Workflow output scope changed');
    return operation(current.transaction);
  }
  const client=await raw(pool).connect();
  try{
    await client.query('BEGIN');await claim.require(client);
    const result=await scope.run({claim,pool:raw(pool),transaction:client},()=>operation(client));
    await client.query('COMMIT');return result;
  }catch(error){await client.query('ROLLBACK');throw error;}finally{client.release();}
}

/** A helper's BEGIN/COMMIT is a savepoint inside the owning output transaction. */
function borrowed(client:PoolClient):PoolClient {
  const saves:string[]=[];
  return new Proxy(client,{get(target,key){
    if(key==='release')return ()=>{if(saves.length)throw new Error('Unclosed workflow output savepoint');};
    if(key==='query')return async (...args:unknown[])=>{
      const sql=typeof args[0]==='string'?args[0].trim().toUpperCase():'';
      if(sql==='BEGIN'){
        const name='workflow_'+randomUUID().replaceAll('-','');saves.push(name);
        return target.query('SAVEPOINT '+name);
      }
      if(sql==='COMMIT'||sql==='ROLLBACK'){
        const name=saves.pop();if(!name)throw new Error('Missing workflow output savepoint');
        if(sql==='ROLLBACK')await target.query('ROLLBACK TO SAVEPOINT '+name);
        return target.query('RELEASE SAVEPOINT '+name);
      }
      return Reflect.apply(target.query,target,args);
    };
    const value=Reflect.get(target,key);return typeof value==='function'?value.bind(target):value;
  }});
}

/** Outside a worker scope, ordinary API requests retain the normal Pool. */
export function workflowPool(pool:Pool):Pool {
  const wrapped=new Proxy(pool,{get(target,key){
    if(key==='query')return async (...args:unknown[])=>{
      const current=scope.getStore();
      if(!current||current.pool!==target)return Reflect.apply(target.query,target,args);
      if(current.transaction)return Reflect.apply(current.transaction.query,current.transaction,args);
      return workflowOutput(target,current.claim,client=>Reflect.apply(client.query,client,args));
    };
    if(key==='connect')return async ()=>{
      const current=scope.getStore();
      if(!current||current.pool!==target)return target.connect();
      if(current.transaction)return borrowed(current.transaction);
      const client=await target.connect();
      let inTransaction=false;
      return new Proxy(client,{get(inner,property){
        if(property==='query')return async (...args:unknown[])=>{
          const sql=typeof args[0]==='string'?args[0].trim().toUpperCase():'';
          if(sql==='BEGIN'){
            const result=await inner.query('BEGIN');inTransaction=true;await current.claim.require(inner);return result;
          }
          if(sql==='COMMIT'||sql==='ROLLBACK')inTransaction=false;
          if(inTransaction||sql==='COMMIT'||sql==='ROLLBACK')return Reflect.apply(inner.query,inner,args);
          await inner.query('BEGIN');
          try{await current.claim.require(inner);const result=await Reflect.apply(inner.query,inner,args);
            await inner.query('COMMIT');return result;
          }catch(error){await inner.query('ROLLBACK');throw error;}
        };
        const value=Reflect.get(inner,property);return typeof value==='function'?value.bind(inner):value;
      }});
    };
    const value=Reflect.get(target,key);return typeof value==='function'?value.bind(target):value;
  }});
  rawPools.set(wrapped,pool);return wrapped;
}
