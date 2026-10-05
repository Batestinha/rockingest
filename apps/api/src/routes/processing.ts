import type {FastifyInstance,FastifyRequest,FastifyReply} from 'fastify';
import {z} from 'zod';
import {AgentConnectionInputSchema,AgentModelSchema,CAPABILITY_TIER_REGISTRY_VERSION,CapabilityTierSchema,capabilityTierStates,
  ProcessingSettingsInputSchema,ReasoningEffortSchema,SourceDefaultsSchema,TaskRoutingInputSchema,SourceDefaultsInputSchema,ModelCategorySchema,TASK_TYPES} from '@topomare/rockingest-core';
import {randomUUID} from 'node:crypto';
import {pool} from '../db.js';
import {agentBroker} from '../agentBroker.js';
import {disconnectAgentConnection,processingSettings,configurationVerificationPlan,updateProcessingSettings,modelSettings,saveTaskRouting,saveSourceDefaults} from '../processingSettings.js';
import {evidenceDate,evidenceOperation,EvidenceReviewError} from '../evidenceReviewStore.js';
import {evidenceActor,evidenceHandler} from './reconciliation.js';
import {authorizeWorkspaceRequest,type WorkspacePermission} from '../workspaceAuthorization.js';
import type {TopomareBrowserUpstream} from '../topomareBrowser.js';

const Params=z.object({id:z.string().uuid()}).strict();
const TierParams=Params.extend({tier:CapabilityTierSchema});
const TestParams=Params.extend({testId:z.string().uuid()});
const SessionParams=Params.extend({sessionId:z.string().uuid()});
export async function registerProcessingRoutes(app:FastifyInstance,platform:TopomareBrowserUpstream){
  const authorized=(permission:WorkspacePermission,mutation:boolean,
    handler:(request:FastifyRequest,reply:FastifyReply)=>Promise<unknown>)=>evidenceHandler(async(request,reply)=>{
      await authorizeWorkspaceRequest(platform,request.headers,{permission,mutation});
      evidenceActor(request);return handler(request,reply);
    });
  app.get('/api/internal/source-defaults',authorized('read',false,async()=>
    SourceDefaultsSchema.parse((await pool.query('SELECT source_defaults FROM processing_settings WHERE singleton')).rows[0]?.source_defaults)));
  app.get('/api/internal/processing-settings',authorized('configure',false,async()=>processingSettings(pool)));
  app.put('/api/internal/processing-settings',authorized('configure',true,async()=>{
    throw new EvidenceReviewError(409,'settings_interface_updated','Reload Settings to use task policies.');
  }));
  app.get('/api/internal/model-settings',authorized('configure',false,async()=>modelSettings(pool)));
  app.put('/api/internal/task-routing',authorized('configure',true,async request=>{
    const input=TaskRoutingInputSchema.parse(request.body),client=await pool.connect();
    try{await client.query('BEGIN');const result=await saveTaskRouting(client,input);await client.query('COMMIT');
      const checksQueued=await agentBroker('prepare_routing',{}).then(()=>true,()=>false);
      return {...result,checksQueued};
    }catch(error){await client.query('ROLLBACK').catch(()=>undefined);throw error;}finally{client.release();}
  }));
  app.put('/api/internal/source-defaults',authorized('configure',true,async request=>saveSourceDefaults(pool,SourceDefaultsInputSchema.parse(request.body))));
  app.get('/api/internal/routing-preview',authorized('configure',false,async request=>{
    const {task}=z.object({task:z.enum(Object.keys(TASK_TYPES) as [string,...string[]]).optional()}).strict().parse(request.query);
    return agentBroker('routing_preview',task?{task}:{});
  }));
  app.get('/api/internal/model-results',authorized('configure',false,async request=>{
    const input=z.object({task:z.enum(Object.keys(TASK_TYPES) as [string,...string[]]).optional(),accountId:z.string().uuid().optional(),
      model:AgentModelSchema.optional(),offset:z.coerce.number().int().min(0).max(100000).default(0)}).strict().parse(request.query);
    const values=[input.task??null,input.accountId??null,input.model??null];
    const where="c.task<>'connection_test' AND ($1::text IS NULL OR c.task=$1) AND ($2::uuid IS NULL OR c.connection_id=$2) AND ($3::text IS NULL OR c.model=$3)";
    const items=(await pool.query(`SELECT c.id,c.task,c.model,a.provider,c.connection_id AS "connectionId",a.name AS "accountName",
      COALESCE(c.reasoning_effort,'model_default') AS "reasoningEffort",c.reasoning_budget AS "reasoningBudget",c.state,c.error_code AS "errorCode",
      c.created_at AS "createdAt",c.finished_at AS "finishedAt",c.configuration_key AS "configurationKey",c.routing_evidence AS selection,
      COALESCE((SELECT jsonb_agg(jsonb_build_object('kind',v.source_kind,'sourceId',v.source_id,'verdict',v.verdict,'detail',v.detail,'createdAt',v.created_at) ORDER BY v.created_at)
      FROM agent_task_assessments v WHERE v.call_id=c.id),'[]'::jsonb) AS assessments
      FROM agent_calls c JOIN agent_connections a ON a.id=c.connection_id WHERE ${where} ORDER BY c.created_at DESC,c.id LIMIT 30 OFFSET $4`,[...values,input.offset])).rows;
    const total=(await pool.query(`SELECT count(*)::int AS total FROM agent_calls c WHERE ${where}`,values)).rows[0].total;
    return {asOf:new Date().toISOString(),total,items:items.map(row=>({...row,createdAt:evidenceDate(row.createdAt),finishedAt:row.finishedAt?evidenceDate(row.finishedAt):null}))};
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
    let credentialFile:string|null=null,credentialFingerprintSuffix:string|undefined;
    try {
      if(input.apiKey){const stored=await agentBroker<{credentialFile:string;credentialFingerprintSuffix:string}>('store_credential',
        {connectionId:id,provider:input.provider,apiKey:input.apiKey});
        credentialFile=stored.credentialFile;credentialFingerprintSuffix=stored.credentialFingerprintSuffix;}
    }finally {if(request.body&&typeof request.body==='object')delete (request.body as Record<string,unknown>).apiKey;}
    try{await pool.query(`INSERT INTO agent_connections(id,name,provider,access_type,endpoint,credential_file,capabilities)
      VALUES($1,$2,$3,$4,$5,$6,$7::jsonb)`,[id,input.name,input.provider,input.accessType,input.endpoint??null,credentialFile,
        JSON.stringify({...credentialFingerprintSuffix?{credentialFingerprintSuffix}:{},...input.accountEmail?{accountIdentity:{email:input.accountEmail,source:'user',plan:null}}:{}})]);}
    catch(error){if(credentialFile||input.provider==='compatible')await agentBroker('discard_credential',{connectionId:id}).catch(()=>undefined);throw error;}
    if(credentialFile||input.provider==='compatible')await agentBroker('refresh_catalog',{connectionId:id});
    return {id};
  }));
  app.patch('/api/internal/agent-connections/:id',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({name:z.string().trim().min(1).max(120).optional(),enabled:z.boolean().optional(),
      accountEmail:z.string().trim().email().max(254).optional(),modelCategories:z.record(AgentModelSchema,ModelCategorySchema).refine(value=>Object.keys(value).length<=500).optional()}).strict().parse(request.body);
    const client=await pool.connect();
    try{await client.query('BEGIN');
      const row=(await client.query('SELECT access_type,capabilities FROM agent_connections WHERE id=$1 FOR UPDATE',[id])).rows[0];
      if(!row)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
      if(input.accountEmail&&row.access_type!=='api')throw new EvidenceReviewError(400,'agent_identity_read_only','Subscription email comes from the provider.');
      const patch={...input.accountEmail?{accountIdentity:{email:input.accountEmail,source:'user',plan:null}}:{},
        ...input.modelCategories?{modelCategories:input.modelCategories}:{}};
      await client.query(`UPDATE agent_connections SET name=COALESCE($2,name),enabled=COALESCE($3,enabled),capabilities=capabilities||$4::jsonb,updated_at=now() WHERE id=$1`,
        [id,input.name??null,input.enabled??null,JSON.stringify(patch)]);
      await client.query('COMMIT');return {id};
    }catch(error){await client.query('ROLLBACK').catch(()=>undefined);throw error;}finally{client.release();}
  }));
  app.post('/api/internal/agent-connections/:id/test',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({model:AgentModelSchema,
      reasoningEffort:ReasoningEffortSchema.optional(),reasoningBudget:z.number().int().min(0).max(64512).optional(),needsVision:z.boolean().default(true)}).strict().parse(request.body);
    return agentBroker('test_connection',{connectionId:id,...input});
  }));
  app.post('/api/internal/agent-connections/:id/capability-tiers/:tier/verify',authorized('configure',true,async request=>{
    const {id,tier}=TierParams.parse(request.params);z.object({}).strict().parse(request.body);
    const row=(await pool.query('SELECT provider,enabled,capabilities FROM agent_connections WHERE id=$1',[id])).rows[0];
    if(!row||!row.enabled)throw new EvidenceReviewError(404,'agent_connection_not_found','Connected account does not exist.');
    const state=capabilityTierStates(row.provider,row.capabilities)[tier];
    const model=state.candidateModel??state.currentModel;
    if(!model)throw new EvidenceReviewError(409,'agent_tier_unavailable','This account has no model mapped to that capability tier.');
    return agentBroker('verify_tier',{connectionId:id,tier,model,registryVersion:CAPABILITY_TIER_REGISTRY_VERSION});
  }));
  app.get('/api/internal/agent-connections/:id/tests/:testId',authorized('configure',false,async request=>{
    const {id,testId}=TestParams.parse(request.params);
    const row=(await pool.query(`SELECT id AS "testId",model,COALESCE(reasoning_effort,'model_default') AS "reasoningEffort",
      state,error_code AS "errorCode",created_at AS "createdAt"
      FROM agent_connection_tests WHERE id=$1 AND connection_id=$2`,[testId,id])).rows[0];
    if(!row)throw new EvidenceReviewError(404,'agent_test_not_found','Connection test does not exist.');
    return {...row,createdAt:evidenceDate(row.createdAt)};
  }));
  app.post('/api/internal/agent-connections/:id/model-catalog/refresh',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params);z.object({}).strict().parse(request.body);
    return agentBroker('refresh_catalog',{connectionId:id});
  }));
  app.put('/api/internal/agent-connections/:id/capability-tier-mappings',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params);
    const input=z.object({mappings:z.object({efficient:AgentModelSchema.nullable().optional(),balanced:AgentModelSchema.nullable().optional(),
      maximum:AgentModelSchema.nullable().optional()}).strict()}).strict().parse(request.body);
    const client=await pool.connect();
    try{await client.query('BEGIN');
      const row=(await client.query('SELECT provider,capabilities FROM agent_connections WHERE id=$1 FOR UPDATE',[id])).rows[0];
      if(!row)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
      if(row.provider!=='compatible')throw new EvidenceReviewError(400,'agent_tier_mapping_not_supported','Only compatible endpoints use administrator tier mappings.');
      const mappings=Object.fromEntries(Object.entries(input.mappings).filter((entry):entry is [string,string]=>Boolean(entry[1])));
      const prior=row.capabilities as Record<string,any>;
      const verifications=Object.fromEntries(Object.entries(prior.tierVerifications??{}).filter(([tier,value])=>
        mappings[tier]&&(value as {model?:string}).model===mappings[tier]));
      await client.query(`UPDATE agent_connections SET capabilities=$2::jsonb,updated_at=now() WHERE id=$1`,[id,
        JSON.stringify({...prior,capabilityTierMappings:mappings,tierVerifications:verifications,tierTests:{},tierErrors:{}})]);
      await client.query('COMMIT');return {id};
    }catch(error){await client.query('ROLLBACK').catch(()=>undefined);throw error;}finally{client.release();}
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
  app.post('/api/internal/agent-connections/:id/login/:sessionId/cancel',authorized('configure',true,async request=>{
    const {id,sessionId}=SessionParams.parse(request.params);z.object({}).strict().parse(request.body);
    return agentBroker('cancel_login',{connectionId:id,sessionId});
  }));
  app.post('/api/internal/agent-connections/:id/disconnect',authorized('configure',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({expectedRevision:z.number().int().positive()}).strict().parse(request.body);
    const client=await pool.connect();
    try{await client.query('BEGIN');
      const result=await disconnectAgentConnection(client,id,input.expectedRevision,()=>agentBroker('delete_credential',{connectionId:id}));
      await client.query('COMMIT');return result;
    }catch(error){await client.query('ROLLBACK').catch(()=>undefined);throw error;}finally{client.release();}
  }));
}
