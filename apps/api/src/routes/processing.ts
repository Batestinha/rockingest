import type {FastifyInstance,FastifyRequest,FastifyReply} from 'fastify';
import {z} from 'zod';
import {AgentConnectionInputSchema,AgentModelSchema,ProcessingSettingsInputSchema,SourceDefaultsSchema} from '@topomare/rockingest-core';
import {randomUUID} from 'node:crypto';
import {pool} from '../db.js';
import {agentBroker} from '../agentBroker.js';
import {processingSettings,updateProcessingSettings} from '../processingSettings.js';
import {evidenceOperation,EvidenceReviewError} from '../evidenceReviewStore.js';
import {evidenceActor,evidenceHandler} from './reconciliation.js';
import {authorizeWorkspaceRequest,type WorkspacePermission} from '../workspaceAuthorization.js';
import type {TopomareBrowserUpstream} from '../topomareBrowser.js';

const Params=z.object({id:z.string().uuid()}).strict();
export async function registerProcessingRoutes(app:FastifyInstance,platform:TopomareBrowserUpstream){
  const authorized=(permission:WorkspacePermission,mutation:boolean,
    handler:(request:FastifyRequest,reply:FastifyReply)=>Promise<unknown>)=>evidenceHandler(async(request,reply)=>{
      await authorizeWorkspaceRequest(platform,request.headers,{permission,mutation});
      evidenceActor(request);return handler(request,reply);
    });
  app.get('/api/internal/source-defaults',authorized('read',false,async()=>
    SourceDefaultsSchema.parse((await pool.query('SELECT source_defaults FROM processing_settings WHERE singleton')).rows[0]?.source_defaults)));
  app.get('/api/internal/processing-settings',authorized('configure',false,async()=>processingSettings(pool)));
  app.put('/api/internal/processing-settings',authorized('configure',true,async request=>{
    const input=ProcessingSettingsInputSchema.parse(request.body);
    return evidenceOperation(pool,evidenceActor(request),'processing.settings.update',input,client=>updateProcessingSettings(client,input));
  }));
  app.post('/api/internal/agent-connections',authorized('configure',true,async request=>{
    const input=AgentConnectionInputSchema.parse(request.body),id=randomUUID();
    if(input.endpoint){const url=new URL(input.endpoint);
      if(url.username||url.password||url.hash||url.search||!['https:','http:'].includes(url.protocol))
        throw new EvidenceReviewError(400,'agent_endpoint_invalid','Use an endpoint without credentials, fragments or query parameters.');
      const local=input.provider==='compatible'&&url.protocol==='http:'&&url.hostname==='rockingest-local-model'&&
        url.port==='8000'&&url.pathname.replace(/\/+$/u,'')==='/v1';
      if(url.protocol!=='https:'&&!local)
        throw new EvidenceReviewError(400,'agent_endpoint_invalid','Use HTTPS or the commissioned local model endpoint.');
    }
    let credentialFile:string|null=null;
    try {
      if(input.apiKey){const stored=await agentBroker<{credentialFile:string}>('store_credential',{connectionId:id,apiKey:input.apiKey});
        credentialFile=stored.credentialFile;}
    }finally {if(request.body&&typeof request.body==='object')delete (request.body as Record<string,unknown>).apiKey;}
    await pool.query(`INSERT INTO agent_connections(id,name,provider,access_type,endpoint,credential_file)
      VALUES($1,$2,$3,$4,$5,$6)`,[id,input.name,input.provider,input.accessType,input.endpoint??null,credentialFile]);
    return {id};
  }));
  app.patch('/api/internal/agent-connections/:id',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({name:z.string().trim().min(1).max(120).optional(),enabled:z.boolean().optional()}).strict().parse(request.body);
    const result=await pool.query(`UPDATE agent_connections SET name=COALESCE($2,name),enabled=COALESCE($3,enabled),updated_at=now()
      WHERE id=$1 RETURNING id`,[id,input.name??null,input.enabled??null]);
    if(!result.rowCount)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
    return {id};
  }));
  app.post('/api/internal/agent-connections/:id/test',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({model:AgentModelSchema}).strict().parse(request.body);
    return agentBroker('test_connection',{connectionId:id,model:input.model});
  }));
  app.put('/api/internal/agent-connections/:id/pricing',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({model:AgentModelSchema,inputPerMillion:z.number().finite().nonnegative().max(10000),
      outputPerMillion:z.number().finite().nonnegative().max(10000)}).strict().parse(request.body);
    const pricing={inputPerMillion:input.inputPerMillion,outputPerMillion:input.outputPerMillion,source:'configured_estimate',updatedAt:new Date().toISOString()};
    const result=await pool.query(`UPDATE agent_connections SET capabilities=jsonb_set(capabilities,'{pricing}',
      COALESCE(capabilities->'pricing','{}'::jsonb)||jsonb_build_object($2::text,$3::jsonb)),updated_at=now() WHERE id=$1 RETURNING id`,[id,input.model,JSON.stringify(pricing)]);
    if(!result.rowCount)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
    return {id};
  }));
  app.post('/api/internal/agent-connections/:id/login',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params);z.object({}).strict().parse(request.body);
    return agentBroker('start_login',{connectionId:id});
  }));
  app.get('/api/internal/agent-connections/:id/login',authorized('configure',false,async request=>{
    const {id}=Params.parse(request.params);return agentBroker('login_status',{connectionId:id});
  }));
  app.post('/api/internal/agent-connections/:id/login/code',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({code:z.string().trim().min(1).max(8192)}).strict().parse(request.body);
    try{return await agentBroker('login_code',{connectionId:id,code:input.code});}
    finally{if(request.body&&typeof request.body==='object')delete (request.body as Record<string,unknown>).code;}
  }));
}
