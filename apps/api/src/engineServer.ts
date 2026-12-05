import Fastify, {LogController, type FastifyReply, type FastifyRequest} from 'fastify';
import {config,ROCKINGEST_CANONICAL_ORIGIN} from './config.js';
import {TopomareBrowserUpstream} from './topomareBrowser.js';
import {registerTopomareBrowserRoutes} from './routes/topomareBrowser.js';
import {registerEngineFacade,engineTransport} from './engineFacade.js';
import {readRuntimeToken} from './runtimeSecret.js';
import {buildCatalogProviderTlsApp,CATALOG_PROVIDER_TLS_PORT} from './catalogProviderTls.js';
import {EvidenceReviewError} from './evidenceReviewStore.js';
import {pool,closeDb} from './db.js';
import {startActivityProvider} from './activity-provider-runtime.js';
import {readEngineActivity} from './engineActivity.js';
import {ReusedReading} from './reusedReading.js';
import {ActivityQuerySchema} from './activity-contract.js';
import {authorizeWorkspaceRequest} from './workspaceAuthorization.js';
import {TopomareBrowserError} from './topomareBrowser.js';
import {readFile} from 'node:fs/promises';
import {nativeClientStatus,nativeClientMetrics} from './nativeClientStatus.js';

// disableRequestLogging also silences Fastify's own log of a failed request, so every 500 here went unrecorded
// (f2's /background-work 500, 2026-11-20 22:33Z). Server errors are logged again; request lines stay off.
class ServerErrorsLogged extends LogController{
  override defaultErrorLog(error:Error,request:FastifyRequest,reply:FastifyReply,metadata?:Record<string,unknown>):void{
    if(reply.statusCode>=500){
      reply.log.error({err:error,method:request.method,route:request.routeOptions?.url},error?.message);
      return;
    }
    super.defaultErrorLog(error,request,reply,metadata);
  }
}
const app=Fastify({logger:true,logController:new ServerErrorsLogged({disableRequestLogging:true}),bodyLimit:10*1024*1024});
const platform=new TopomareBrowserUpstream({provider:'platform',origin:config.PLATFORM_API_ORIGIN,
  browserOrigins:[ROCKINGEST_CANONICAL_ORIGIN],timeoutMs:config.PROVIDER_TIMEOUT_MS});
const rockdb=new TopomareBrowserUpstream({provider:'rockdb',origin:config.ROCKDB_API_ORIGIN,
  browserOrigins:[ROCKINGEST_CANONICAL_ORIGIN],timeoutMs:config.PROVIDER_TIMEOUT_MS});
const engine=engineTransport(process.env.ENGINE_ORIGIN??'http://engine:4105',await readRuntimeToken(process.env.ENGINE_TOKEN_FILE!));
await registerTopomareBrowserRoutes(app,{platform,rockdb},async()=>null);
// The application's background work for its header, for anyone who may read the workspace: what the engine is
// doing (the Hub provider's own tasks) and whether the host is slowing background work while people use the apps.
// One reading serves every open tab for BACKGROUND_WORK_REUSE_MS; pages poll it only while visible.
const BACKGROUND_WORK_REUSE_MS=10_000;
// Concurrent callers share the read in flight (RockDB's page asks twice at once); a failed read is never reused.
const backgroundWork=new ReusedReading<unknown>(BACKGROUND_WORK_REUSE_MS);
app.get('/api/workspace/v1/background-work',async(request,reply)=>{
  try{await authorizeWorkspaceRequest(platform,request.headers,{permission:'read',mutation:false});}
  catch(error){
    if(error instanceof TopomareBrowserError)return reply.code(error.statusCode).send({error:error.code});
    throw error;
  }
  reply.header('cache-control','no-store');
  return backgroundWork.read(async()=>{
  const page=await readEngineActivity(pool,ActivityQuerySchema.parse({view:'active',limit:50}));
  let interactive:{state:string;since:string|null;backgroundCpuQuotaPercent:number|null}={state:'unknown',since:null,backgroundCpuQuotaPercent:null};
  try{
    const host=JSON.parse(await readFile('/run/topomare/workload-summary/interactive-priority.json','utf8')) as Record<string,unknown>;
    interactive={state:host.state==='interactive'||host.state==='idle'?host.state:'unknown',since:typeof host.since==='string'?host.since:null,
      backgroundCpuQuotaPercent:typeof host.backgroundCpuQuotaPercent==='number'?host.backgroundCpuQuotaPercent:null};
  }catch{/* Not mounted: the throttle state is simply unknown. */}
  return {schemaVersion:'topomare.background-work.v1',observedAt:new Date().toISOString(),interactive,tasks:page.tasks,counts:page.counts};
  });
});
await registerEngineFacade(app,platform,engine,process.env.ARCHIVE_ORIGIN??'http://archive:4100');
app.get('/health',async(_,reply)=>{
  try {const response=await engine.request('/health','GET','');return reply.code(response.status).send(await response.json());}
  catch {return reply.code(503).send({ok:false,engine:'unavailable'});}
});
let provider:Awaited<ReturnType<typeof buildCatalogProviderTlsApp>>|undefined;
if(config.CATALOG_PROVIDER_TLS_CERT_FILE&&config.CATALOG_PROVIDER_TLS_KEY_FILE&&config.CATALOG_EVIDENCE_TOKEN_FILE&&config.CATALOG_SOURCE_TOKEN_FILE){
  provider=await buildCatalogProviderTlsApp({certificateFile:config.CATALOG_PROVIDER_TLS_CERT_FILE,keyFile:config.CATALOG_PROVIDER_TLS_KEY_FILE,
    credentials:{evidenceToken:await readRuntimeToken(config.CATALOG_EVIDENCE_TOKEN_FILE),sourceToken:await readRuntimeToken(config.CATALOG_SOURCE_TOKEN_FILE)},
    provider:{evidence:async()=>{throw new EvidenceReviewError(404,'proposal_not_found','No sealed canonical proposal exists.');},
      source:async()=>{throw new EvidenceReviewError(404,'proposal_not_found','No sealed canonical proposal exists.');}},
    climbProof:async body=>{
      const response=await engine.request('/climb-seal','POST','',JSON.stringify(body));
      if(!response.ok)throw new EvidenceReviewError(response.status,'climb_seal_unavailable','The assembled climb proof is unavailable.');
      return response.json();
    },
    approvedProof:async body=>{
      // A machine proof checks a stored human seal. This route cannot approve.
      const response=await engine.request('/approval-seal','POST','',JSON.stringify(body));
      if(!response.ok)throw new EvidenceReviewError(response.status,'approval_seal_unavailable','The human approval seal is unavailable.');
      return response.json();
    }});
  await provider.listen({host:config.API_HOST,port:CATALOG_PROVIDER_TLS_PORT});
}
app.get('/api/workspace/v1/native-clients',async(request,reply)=>{
  try{await authorizeWorkspaceRequest(platform,request.headers,{permission:'configure',mutation:false});}
  catch(error){
    if(error instanceof TopomareBrowserError)return reply.code(error.statusCode).send({error:error.code});
    throw error;
  }
  reply.header('cache-control','no-store');
  return nativeClientStatus();
});
const monitor=Fastify({logger:false});
const engineReadiness=async()=>{
  try{const response=await engine.request('/health','GET','');return {status:response.status,body:await response.json()};}
  catch{return {status:503,body:{ok:false}};}
};
monitor.get('/metrics',async(_,reply)=>{
  const [health,status]=await Promise.all([engineReadiness(),nativeClientStatus()]);
  const ready=health.status>=200&&health.status<300;
  return reply.type('text/plain; version=0.0.4; charset=utf-8').send(
    '# TYPE rockingest_ready gauge\nrockingest_ready '+Number(ready)+'\n'+nativeClientMetrics(status));
});
const readinessRoute=async(_:FastifyRequest,reply:FastifyReply)=>{
  const health=await engineReadiness();return reply.code(health.status).send(health.body);
};
monitor.get('/health',readinessRoute);
monitor.get('/ready',readinessRoute);
await monitor.listen({host:config.MONITORING_HOST,port:config.MONITORING_PORT});
const activity=await startActivityProvider(query=>readEngineActivity(pool,query));
const stop=async()=>{await app.close();await monitor.close();await provider?.close();await activity?.close();await closeDb();};
process.on('SIGTERM',()=>{void stop().finally(()=>process.exit(0));});
process.on('SIGINT',()=>{void stop().finally(()=>process.exit(0));});
await app.listen({host:config.API_HOST,port:config.API_PORT});
