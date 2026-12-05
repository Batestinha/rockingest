import {registerNativeArchive} from './nativeArchive.js';
import {RockdevIngestionAuthority, nativeDefaults, nativeProviders, backupEdit, routingEdit, budgetEdit, nativeModuleRoute, moduleSourceList, rockdevContext, rockdevModulePrefix} from './rockdevIngestion.js';
import type {FastifyInstance, FastifyReply, FastifyRequest} from 'fastify';
import {Readable} from 'node:stream';
import {z} from 'zod';
import {ApprovedFactsEnvelopeSchema, ApprovedFactsEnvelopeV2Schema, canonicalFactsJson, FactDecisionInputSchema, CreateSourceUploadSchema,
  ClimbProposalApprovalEnvelopeV1Schema, ClimbProposalDecisionInputSchema, ClimbProposalEditInputSchema,
  TaskRoutingInputSchema, SourceDefaultsInputSchema, AgentConnectionInputSchema, NativeSettingsSchema,
  SourceCategoryInputSchema,SourceCategoryAssignmentInputSchema} from '@topomare/rockingest-core';
import {authorizeWorkspaceRequest, type WorkspacePermission} from './workspaceAuthorization.js';
import {TopomareBrowserError, type TopomareBrowserUpstream} from './topomareBrowser.js';
import {DeliveryAuthorizationSchema} from './approvedDelivery.js';
import {evidenceHash} from './evidenceReviewStore.js';
import {createHash} from 'node:crypto';
import {nativeClientStatus} from './nativeClientStatus.js';

const UUID='[0-9a-fA-F-]{36}';
const paths:ReadonlyArray<[string, RegExp, WorkspacePermission]> = [
  ['GET', /^\/(workspace-state|sources-overview\/v2|source-defaults|processing-activity)$/, 'read'],
  ['GET', new RegExp(`^/sources/${UUID}/(facts|captured|pdf-links|processing-history|review-document|climb-ledger|bibliography|editions)$`), 'read'],
  ['GET', new RegExp(`^/sources/${UUID}/processing-history/${UUID}$`), 'read'],
  ['GET', new RegExp(`^/sources/${UUID}/editions/${UUID}/original$`), 'read'],
  ['GET', new RegExp(`^/pages/${UUID}/(image|text|original)$`), 'read'],
  ['GET', new RegExp(`^/uploads/${UUID}$`), 'operate'],
  ['POST', /^\/(web-sources|uploads)$/, 'operate'],
  ['POST', new RegExp(`^/uploads/${UUID}/complete$`), 'operate'],
  ['PUT', new RegExp(`^/uploads/${UUID}/chunks/[0-9]+$`), 'operate'],
  ['PATCH', new RegExp(`^/sources/${UUID}/label$`), 'operate'],
  ['GET', /^\/source-categories$/, 'read'],
  ['PUT', new RegExp(`^/source-categories/${UUID}$`), 'configure'],
  ['GET', new RegExp(`^/sources/${UUID}/categories$`), 'read'],
  ['PUT', new RegExp(`^/sources/${UUID}/categories$`), 'operate'],
  ['POST', new RegExp(`^/pdf-links/${UUID}/decision$`), 'operate'],
  ['POST', new RegExp(`^/sources/${UUID}/fact-decisions$`), 'review'],
  // Human review of climb import proposals (engine climb_proposal_review).
  ['GET', new RegExp(`^/sources/${UUID}/climb-proposals$`), 'read'],
  ['GET', new RegExp(`^/climb-proposals/${UUID}$`), 'read'],
  ['GET', new RegExp(`^/climb-proposals/${UUID}/media/${UUID}$`), 'read'],
  ['POST', new RegExp(`^/sources/${UUID}/climb-proposals/decisions$`), 'review'],
  ['POST', new RegExp(`^/sources/${UUID}/climb-proposals/${UUID}/edits$`), 'review'],
  ['PUT', new RegExp(`^/sources/${UUID}/fact-visibility$`), 'review'],
  ['PUT', new RegExp(`^/sources/${UUID}/auto-publish$`), 'submit'],
  ['GET', /^\/(processing-settings|model-settings|model-results|routing-preview)$/, 'configure'],
  ['PUT', /^\/(task-routing|source-defaults)$/, 'configure'],
  ['GET', /^\/automation-control$/, 'configure'],
  ['POST', /^\/automation-control$/, 'configure'],
  ['POST', /^\/agent-connections$/, 'configure'],
  ['PATCH', new RegExp(`^/agent-connections/${UUID}$`), 'configure'],
  ['DELETE', new RegExp(`^/agent-connections/${UUID}$`), 'configure'],
  ['POST', new RegExp(`^/agent-connections/${UUID}/(test|replace|disconnect|model-catalog/refresh|login|login/code|login/${UUID}/cancel)$`), 'configure'],
  ['GET', new RegExp(`^/agent-connections/${UUID}/(login|tests/${UUID})$`), 'configure'],
  ['GET', new RegExp(`^/agent-connections/${UUID}/notifications$`), 'configure'],
  ['PUT', new RegExp(`^/agent-connections/${UUID}/notifications$`), 'configure'],
  ['GET', /^\/notification-preferences\/ai-agent-unavailable$/, 'configure'],
  ['PUT', /^\/notification-preferences\/ai-agent-unavailable$/, 'configure'],
  ['POST', new RegExp(`^/sources/${UUID}/remove$`), 'operate'],
  ['GET', new RegExp(`^/sources/${UUID}/monitoring$`), 'read'],
  ['PUT', new RegExp(`^/sources/${UUID}/monitoring$`), 'operate'],
];

export interface EngineTransport {
  request(path:string, method:string, actor:string, body?:string|Buffer, headers?:Record<string,string>):Promise<Response>;
}

export function engineTransport(origin:string, token:string):EngineTransport {
  return {request:async(path,method,actor,body,headers)=>fetch(new URL(path,origin),{
    method,headers:{'content-type':'application/json',...headers,'x-engine-token':token,'x-engine-actor':actor},
    ...(body===undefined?{}:{body:Buffer.isBuffer(body)?new Uint8Array(body):body}),redirect:'error',signal:AbortSignal.timeout(300_000)
  })};
}

async function json(response:Response) {
  const body=await response.json() as Record<string,unknown>;
  if(!response.ok)throw new TopomareBrowserError('central_rejected',String(body.message??body.error??'Engine request failed.'),response.status);
  return body;
}

export async function registerEngineFacade(app:FastifyInstance,platform:TopomareBrowserUpstream,engine:EngineTransport,
  archiveOrigin:string, native = new RockdevIngestionAuthority(), readNativeClientStatus=nativeClientStatus) {
  app.addContentTypeParser('application/octet-stream',{parseAs:'buffer',bodyLimit:8*1024*1024},(_,body,done)=>done(null,body));
  async function workspace(request:FastifyRequest,reply:FastifyReply,rockdev:boolean) {
    const raw=request.raw.url!.slice((rockdev ? rockdevModulePrefix : '/api/workspace/v1').length);
    const path=raw.split('?')[0]!;
    const rule=paths.find(([method,pattern])=>method===request.method&&pattern.test(path));
    if ((!rockdev && (!rule||path.endsWith('/replace'))) || (rockdev && !nativeModuleRoute(request.method,path))) return reply.code(404).send({error:'workspace_route_unavailable'});
    try {
      const mutation = request.method !== 'GET';
      const context = rockdev ? rockdevContext(request.headers, mutation) : platform.context(request.headers);
      let actor:string;
      if (rockdev) {
        reply.header('cache-control','private, no-store');
        const access = await native.access(context);
        if (path === '/access') return reply.send(access);
        if (path === '/settings' || path.startsWith('/settings/providers')) {
          if (!access.permissions.configure) return reply.code(403).send({error:'ingestion_access_denied'});
          const editSchema=path.endsWith('/routing')?routingEdit:path.endsWith('/budget')?budgetEdit:backupEdit;
          const body = mutation ? JSON.stringify(editSchema.parse(request.body)) : undefined;
          const result=await json(await engine.request(path,request.method,access.actorId,body));
          const schema=mutation?z.object({revision:z.number().int().positive()}):path==='/settings'?nativeDefaults:nativeProviders;
          const parsed=schema.safeParse(result);
          if(!parsed.success)throw new TopomareBrowserError('central_response_invalid','Invalid import settings response.',502);
          // Already-authorized ordinary RockDev import configuration
          // surface. The status is host-owned, never an arbitrary engine or
          // source result field; older consumers safely ignore the addition.
          if(!mutation&&path==='/settings/providers')return {...parsed.data,nativeClientStatus:await readNativeClientStatus()};
          return parsed.data;
        }
        if (path === '/sources') return await moduleSourceList(raw,p=>engine.request(p,'GET',access.actorId));
        if (!rule) return reply.code(404).send({error:'workspace_route_unavailable'});
        const permission = rule[2] === 'read' ? 'view' : rule[2] === 'submit' ? 'review' : rule[2];
        if (!access.permissions[permission]) return reply.code(403).send({error:'ingestion_access_denied'});
        if (path==='/automation-control' && mutation && !access.permissions.operate)
          return reply.code(403).send({error:'ingestion_access_denied'});
        actor = access.actorId;
      } else {
        if (!rule) return reply.code(404).send({error:'workspace_route_unavailable'});
        const authorization = await authorizeWorkspaceRequest(platform,request.headers,{permission:rule[2],mutation});
        actor = authorization.actor.topomareUserId;
      }
      const sign = (body:string) => rockdev ? native.approve(context,body) : platform.fetch({method:'POST',
        pathAndQuery:'/v1/integrations/climbing-ingest/approved-delivery-authorizations',context,contentType:'application/json',body});
      if(path.endsWith('/fact-decisions')) {
        const input=FactDecisionInputSchema.parse(request.body);
        const base=path.replace(/\/fact-decisions$/u,'/decisions');
        const prepared=await json(await engine.request(`${base}/prepare`,'POST',actor,JSON.stringify(input)));
        let approval:unknown=null;
        if(prepared.payload&&prepared.state!=='committed') {
          const v2=(prepared.payload as {schemaVersion?:number}).schemaVersion===2;
          const payload=v2?ApprovedFactsEnvelopeV2Schema.parse(prepared.payload):ApprovedFactsEnvelopeSchema.parse(prepared.payload);
          const hash=v2?createHash('sha256').update(canonicalFactsJson(payload)).digest('hex'):evidenceHash(payload);
          if(payload.submittedByUserId!==actor||payload.idempotencyKey!==input.requestId||hash!==prepared.payloadSha256)
            return reply.code(502).send({error:'approval_binding_invalid'});
          const response=await sign(JSON.stringify({payloadSha256:prepared.payloadSha256, idempotencyKey:input.requestId,destination:'rockdb'}));
          if(!response.ok)return reply.code(503).send({error:'delivery_authorization_unavailable',message:'Platform approval authorization is temporarily unavailable. The facts remain pending.'});
          const value=DeliveryAuthorizationSchema.parse(await response.json());
          if(value.approvingUserId!==actor||value.payloadSha256!==prepared.payloadSha256||value.idempotencyKey!==input.requestId)
            return reply.code(502).send({error:'approval_authorization_invalid'});
          approval=value;
        }
        return await json(await engine.request(`${base}/commit`,'POST',actor,JSON.stringify({requestId:input.requestId,authorization:approval})));
      }
      if(path.endsWith('/climb-proposals/decisions')) {
        // As for fact decisions: the engine binds the decision, Platform signs an approval's exact payload.
        const input=ClimbProposalDecisionInputSchema.parse(request.body);
        const response=await engine.request(`${path}/prepare`,'POST',actor,JSON.stringify(input));
        if (rockdev && response.status===400) {
          const failure=await response.clone().json().catch(()=>null);
          if (failure?.error==='proposal_batch_too_large') return reply.code(400).send({error:'proposal_batch_too_large'});
        }
        const prepared=await json(response);
        let approval:unknown=null;
        if(prepared.payload&&prepared.state!=='committed') {
          const payload=ClimbProposalApprovalEnvelopeV1Schema.parse(prepared.payload);
          const hash=createHash('sha256').update(canonicalFactsJson(payload)).digest('hex');
          if(payload.submittedByUserId!==actor||payload.idempotencyKey!==input.requestId||hash!==prepared.payloadSha256)
            return reply.code(502).send({error:'approval_binding_invalid'});
          const response=await sign(JSON.stringify({payloadSha256:prepared.payloadSha256, idempotencyKey:input.requestId,destination:'rockdb'}));
          if(!response.ok)return reply.code(503).send({error:'delivery_authorization_unavailable',message:'Platform approval authorization is temporarily unavailable. The proposals remain awaiting review.'});
          const value=DeliveryAuthorizationSchema.parse(await response.json());
          if(value.approvingUserId!==actor||value.payloadSha256!==prepared.payloadSha256||value.idempotencyKey!==input.requestId)
            return reply.code(502).send({error:'approval_authorization_invalid'});
          approval=value;
        }
        return await json(await engine.request(`${path}/commit`,'POST',actor,JSON.stringify({requestId:input.requestId,authorization:approval})));
      }
      let body=request.body;
      if (rockdev && path==='/automation-control' && mutation)
        body=z.object({requestId:z.string().uuid(),expectedRevision:z.number().int().positive(),action:z.enum(['suspend','continue'])}).strict().parse(body);
      if (rockdev && path.endsWith('/label') && mutation)
        body=z.object({displayName:z.string().trim().min(1).max(500),edition:z.string().max(200).nullable(),publicationDate:z.string().max(10).nullable(),
          expected:z.object({versionId:z.string().uuid(),displayName:z.string(),edition:z.string().nullable(),publicationDate:z.string().nullable()}).strict()}).strict().parse(body);
      if (rockdev && request.method==='PATCH' && path.startsWith('/agent-connections/'))
        body=z.object({enabled:z.boolean(),expectedRevision:z.number().int().positive()}).strict().parse(body);
      if (rockdev && path.endsWith('/replace'))
        body=z.object({expectedRevision:z.number().int().positive(),replacementId:z.string().uuid()}).strict().parse(body);
      if(rockdev&&path.endsWith('/remove')) {
        body=z.object({requestId:z.string().uuid(),confirmSourceId:z.literal(path.split('/')[2]!)}).strict().parse(body);
      }
      if(path.endsWith('/edits')&&request.method==='POST')body=ClimbProposalEditInputSchema.parse(body);
      if(path==='/uploads'&&request.method==='POST')body=CreateSourceUploadSchema.parse(body);
      if(path==='/task-routing'&&request.method==='PUT')body=TaskRoutingInputSchema.parse(body);
      if(path.endsWith('/auto-publish'))body=z.object({enabled:z.boolean(),expectedEnabled:z.boolean().optional()}).strict().parse(body);
      if(path.endsWith('/fact-visibility'))return reply.code(410).send({error:'record_visibility_retired',message:'Climbing records are public.'});
      if(path==='/source-defaults'&&request.method==='PUT')body=SourceDefaultsInputSchema.parse(body);
      if(path.startsWith('/source-categories/')&&request.method==='PUT')body=SourceCategoryInputSchema.parse(body);
      if(path.endsWith('/categories')&&request.method==='PUT')body=SourceCategoryAssignmentInputSchema.parse(body);
      if(path==='/agent-connections'&&request.method==='POST'){
        if(rockdev){
          const {expectedRevision,requestId,...account}=z.object({expectedRevision:z.number().int().positive(),requestId:z.string().uuid()}).passthrough().parse(body);
          body={...AgentConnectionInputSchema.parse(account),expectedRevision,requestId};
        }else body=AgentConnectionInputSchema.parse(body);
      }
      if((path.endsWith('/notifications')||path==='/notification-preferences/ai-agent-unavailable')&&request.method==='PUT'){
        const channels=z.object({email:z.boolean(),whatsapp:z.boolean()}).strict();
        body=(rockdev?channels.extend({expected:channels}):channels).parse(body);
      }
      if(path.endsWith('/test')&&request.method==='POST'){
        const test=z.object({model:z.string().min(1).max(160),reasoningSettings:NativeSettingsSchema,needsVision:z.boolean()}).strict();
        body=(rockdev?test.extend({requestId:z.string().uuid()}):test).parse(body);
      }
      const response=await engine.request(raw,request.method,actor,body===undefined?undefined:Buffer.isBuffer(body)?body:JSON.stringify(body),
        Buffer.isBuffer(body)?{'content-type':'application/octet-stream','x-upload-sha256':String(request.headers['x-upload-sha256']??'')}:{});
      reply.code(response.status).header('cache-control',rockdev?'private, no-store':response.headers.get('cache-control')??'no-store');
      reply.header('content-type',response.headers.get('content-type')??'application/json');
      if(path.endsWith('/original'))reply.header('content-disposition',response.headers.get('content-disposition')??'attachment').header('x-content-type-options','nosniff');
      return response.body?reply.send(Readable.fromWeb(response.body as never)):reply.send();
    } catch(error) {
      if(error instanceof TopomareBrowserError)return reply.code(error.statusCode).send({error:error.code,message:error.message});
      if(error instanceof z.ZodError)return reply.code(400).send({error:'invalid_workspace_request'});
      request.log.error({name:error instanceof Error?error.name:'EngineError'},'Engine request unavailable');
      return reply.code(503).send({error:'engine_unavailable',message:'Processing is temporarily unavailable; saved work will resume automatically.'});
    }
  }
  app.all('/api/workspace/v1/*',(req,reply)=>workspace(req,reply,false));
  registerNativeArchive(app,archiveOrigin,native);
  app.all(rockdevModulePrefix+'/*',(req,reply)=>workspace(req,reply,true));
  app.all('/api/archive/v1/*',async(request,reply)=>{
    if(!['GET','HEAD'].includes(request.method))return reply.code(423).send({error:'workspace_archived'});
    try {
      await authorizeWorkspaceRequest(platform,request.headers,{permission:'read',mutation:false});
      const target=request.raw.url!.replace('/api/archive/v1/','/api/workspace/v1/');
      const headers:Record<string,string>={host:'rockingest.topomare.de','x-forwarded-proto':'https'};
      for(const key of ['cookie','origin','referer'])if(typeof request.headers[key]==='string')headers[key]=request.headers[key]! as string;
      const response=await fetch(new URL(target,archiveOrigin),{method:request.method,headers,redirect:'error',signal:AbortSignal.timeout(30_000)});
      reply.code(response.status).header('content-type',response.headers.get('content-type')??'application/json').header('cache-control','no-store');
      if(request.method!=='HEAD'&&response.headers.get('content-type')?.includes('application/json')) {
        const rewrite=(value:unknown):unknown=>typeof value==='string'?value.replaceAll('/api/workspace/v1/','/api/archive/v1/'):
          Array.isArray(value)?value.map(rewrite):value&&typeof value==='object'?Object.fromEntries(Object.entries(value).map(([k,v])=>[k,rewrite(v)])):value;
        return reply.send(rewrite(await response.json()));
      }
      return response.body?reply.send(Readable.fromWeb(response.body as never)):reply.send();
    } catch(error) {
      if(error instanceof TopomareBrowserError)return reply.code(error.statusCode).send({error:error.code,message:error.message});
      return reply.code(503).send({error:'archive_unavailable'});
    }
  });
}
