import {capabilityTierStates,inferCapabilityTier,reasoningEffortsForModel,ProcessingSettingsInputSchema,ProcessingSettingsSchema,
  AgentConnectionCapabilitiesSchema,TaskRoutingSchema,TaskRoutingInputSchema,SourceDefaultsInputSchema,ModelSettingsSchema,
  type AgentAssignment,type ReasoningEffort} from '@topomare/rockingest-core';
import {evidenceDate,EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';

export const connectionProjection=`id,name,provider,access_type AS "accessType",endpoint,enabled,health,capabilities,
  credential_file IS NOT NULL AS "hasCredential",last_error_code AS "lastErrorCode",last_checked_at AS "lastCheckedAt"`;

type StoredSettings={assignments:{default:AgentAssignment;overrides:{extraction?:AgentAssignment|undefined;
  verification?:AgentAssignment|undefined;recovery?:AgentAssignment|undefined}}};
type Provider=AgentAssignment['provider'];
type ConnectionRow={id:string;provider:Provider;enabled:boolean;hasCredential?:boolean;health:string;
  lastErrorCode?:string|null;lastCheckedAt?:Date|string|null;capabilities:Record<string,any>};
type RawAssignment=Partial<AgentAssignment>&{connectionId?:string;model:string};

function assignmentsOf(settings:StoredSettings):AgentAssignment[]{
  return [settings.assignments.default,...Object.values(settings.assignments.overrides)
    .filter((value):value is AgentAssignment=>Boolean(value))];
}

function normalizeAssignment(raw:RawAssignment,connections:ConnectionRow[]):AgentAssignment{
  const legacyConnection=raw.connectionId?connections.find(item=>item.id===raw.connectionId):undefined;
  const provider=raw.provider??legacyConnection?.provider;
  if(!provider)throw new EvidenceReviewError(500,'agent_assignment_invalid','A saved model assignment has no provider.');
  const accountPreferences=raw.accountPreferences??(raw.connectionId?[raw.connectionId]:[]);
  const mappingConnection=connections.find(item=>item.provider===provider);
  const capabilityTier=raw.capabilityTier??inferCapabilityTier(provider,raw.model,
    mappingConnection?.capabilities.capabilityTierMappings);
  return {provider,model:raw.model,accountPreferences,...(capabilityTier?{capabilityTier}:{}),
    ...(raw.reasoningEffort?{reasoningEffort:raw.reasoningEffort}:{})};
}

function normalizeStored(raw:any,connections:ConnectionRow[]):StoredSettings{
  return {assignments:{default:normalizeAssignment(raw.assignments.default,connections),
    overrides:Object.fromEntries(Object.entries(raw.assignments.overrides??{}).map(([role,value])=>
      [role,normalizeAssignment(value as RawAssignment,connections)]))}};
}

export function assignmentRoutes(settings:StoredSettings,connectionId:string):string[]{
  const routes:string[]=[];
  if(settings.assignments.default.accountPreferences.includes(connectionId))routes.push('default preference');
  for(const role of ['extraction','verification','recovery'] as const)
    if(settings.assignments.overrides[role]?.accountPreferences.includes(connectionId))routes.push(`${role} preference`);
  return routes;
}

function verified(connection:ConnectionRow,assignment:AgentAssignment):boolean{
  const effort=assignment.reasoningEffort;
  const configurations=connection.capabilities.verifiedConfigurations??[];
  if(configurations.some((item:any)=>item.model===assignment.model&&
    (item.reasoningEffort??'model_default')===(effort??'model_default')))return true;
  return (!effort||effort==='model_default')&&connection.capabilities.testedModels?.includes(assignment.model);
}

function orderedCandidates(assignment:AgentAssignment,connections:ConnectionRow[]):ConnectionRow[]{
  const eligible=connections.filter(item=>item.provider===assignment.provider&&item.enabled&&item.hasCredential&&
    !item.capabilities.archivedAt&&reasoningEffortsForModel(item.provider,assignment.model,item.capabilities)
      .includes(assignment.reasoningEffort??'model_default')&&
    item.capabilities.modelCatalog?.entries?.find((entry:any)=>entry.model===assignment.model)?.inputModalities?.includes('image')!==false);
  const preference=new Map(assignment.accountPreferences.map((id,index)=>[id,index]));
  return [...eligible].sort((left,right)=>(preference.get(left.id)??Number.MAX_SAFE_INTEGER)-
    (preference.get(right.id)??Number.MAX_SAFE_INTEGER));
}

function validatePreferences(assignment:AgentAssignment,connections:ConnectionRow[]):void{
  for(const id of assignment.accountPreferences){
    const connection=connections.find(item=>item.id===id);
    if(!connection||!connection.enabled||!connection.hasCredential)
      throw new EvidenceReviewError(400,'agent_connection_unavailable','Choose connected accounts for account preferences.');
    if(connection.provider!==assignment.provider)
      throw new EvidenceReviewError(400,'agent_account_provider_mismatch','Account preferences must match the exact model provider.');
  }
  if(!orderedCandidates(assignment,connections).length)
    throw new EvidenceReviewError(400,'agent_configuration_unsupported','No connected account supports this model and reasoning setting. Refresh its catalog or choose the model default.');
}

const activityColumns=`count(*)::int AS attempts,
  count(*) FILTER(WHERE state='succeeded')::int AS succeeded,
  count(*) FILTER(WHERE state='failed')::int AS failed,
  count(*) FILTER(WHERE state='running' AND lease_expires_at>now())::int AS active,
  sum((COALESCE(usage->>'input_tokens',usage->>'prompt_tokens',usage->>'promptTokenCount'))::numeric)
    FILTER(WHERE COALESCE(usage->>'input_tokens',usage->>'prompt_tokens',usage->>'promptTokenCount') IS NOT NULL)::float AS "inputTokens",
  sum((COALESCE(usage->>'output_tokens',usage->>'completion_tokens',usage->>'candidatesTokenCount'))::numeric)
    FILTER(WHERE COALESCE(usage->>'output_tokens',usage->>'completion_tokens',usage->>'candidatesTokenCount') IS NOT NULL)::float AS "outputTokens",
  avg(extract(epoch FROM(finished_at-created_at))*1000) FILTER(WHERE finished_at IS NOT NULL)::float AS "averageDurationMs",
  max(created_at) AS "lastAttemptAt"`;

function activity(row:any={}){
  return {attempts:Number(row.attempts??0),succeeded:Number(row.succeeded??0),failed:Number(row.failed??0),
    active:Number(row.active??0),inputTokens:row.inputTokens===null||row.inputTokens===undefined?null:Number(row.inputTokens),
    outputTokens:row.outputTokens===null||row.outputTokens===undefined?null:Number(row.outputTokens),
    averageDurationMs:row.averageDurationMs===null||row.averageDurationMs===undefined?null:Number(row.averageDurationMs),
    lastAttemptAt:row.lastAttemptAt?evidenceDate(row.lastAttemptAt):null};
}

function observedProviderStatus(connection:ConnectionRow){
  const stored=connection.capabilities.providerStatus;
  if(stored)return stored;
  const code=connection.lastErrorCode??null;
  const state=connection.health==='ready'?'available':code?.includes('rate_limit')||code?.includes('quota')?'limited':
    code?.includes('auth')?'unavailable':'unknown';
  return {state,source:'observed' as const,observedAt:connection.lastCheckedAt?evidenceDate(connection.lastCheckedAt):null,
    usedPercent:null,resetAt:null,detail:code};
}

export async function processingSettings(client:EvidenceClient){
  const settings=(await client.query('SELECT * FROM processing_settings WHERE singleton')).rows[0]!;
  const connections=(await client.query(`SELECT ${connectionProjection} FROM agent_connections ORDER BY created_at,id`)).rows as ConnectionRow[];
  const normalized=normalizeStored(settings,connections);
  const totals=(await client.query(`SELECT ${activityColumns} FROM agent_calls`)).rows[0];
  const byConnection=(await client.query(`SELECT connection_id AS id,${activityColumns} FROM agent_calls GROUP BY connection_id`)).rows;
  const health=(await client.query(`SELECT
    (SELECT state='suspended' FROM source_automation_controls WHERE singleton) AS paused,
    (SELECT max(completed_at) FROM backup_recovery_sets WHERE status='completed') AS "backupCompletedAt",
    COALESCE((SELECT max(completed_at)>now()-interval '36 hours' FROM backup_recovery_sets WHERE status='completed'),false) AS "backupFresh",
    (SELECT count(*)::int FROM approved_delivery_outbox WHERE state<>'delivered') AS "pendingDeliveries",
    (SELECT count(*)::int FROM approved_delivery_outbox WHERE state IN('waiting','revoked','awaiting_authorization')) AS "waitingDeliveries",
    (SELECT count(*)::int FROM agent_calls WHERE state='running' AND lease_expires_at>now()) AS "activeCalls"`)).rows[0]!;
  return ProcessingSettingsSchema.parse({revision:settings.revision,sourceDefaults:settings.source_defaults,
    assignments:normalized.assignments,activity:activity(totals),
    connections:connections.map(connection=>{
      const assignedModels=assignmentsOf(normalized).filter(item=>item.provider===connection.provider).map(item=>item.model);
      const archivedAt=connection.capabilities.archivedAt;
      const {hasCredential,...publicConnection}=connection;
      return {...publicConnection,capabilities:AgentConnectionCapabilitiesSchema.strip().parse({...connection.capabilities,...archivedAt?{archivedAt:new Date(archivedAt).toISOString()}:{}}),
        authenticationState:archivedAt?'disconnected':hasCredential||(connection as any).endpoint==='http://rockingest-local-model:8000/v1'?'connected':'not_connected',
        credentialFingerprintSuffix:connection.capabilities.credentialFingerprintSuffix??null,
        assignedRoutes:assignmentRoutes(normalized,connection.id),
        capabilityTiers:capabilityTierStates(connection.provider,connection.capabilities,assignedModels),
        activity:activity(byConnection.find(item=>item.id===connection.id)),providerStatus:observedProviderStatus(connection),
        lastCheckedAt:connection.lastCheckedAt?evidenceDate(connection.lastCheckedAt):null};}),
    health:{...health,backupCompletedAt:health.backupCompletedAt?evidenceDate(health.backupCompletedAt):null}});
}

export interface RequiredConfigurationVerification{connectionId:string;model:string;reasoningEffort:ReasoningEffort}
export async function configurationVerificationPlan(client:EvidenceClient,raw:unknown){
  const input=ProcessingSettingsInputSchema.parse(raw);
  const current=(await client.query('SELECT revision FROM processing_settings WHERE singleton')).rows[0];
  if(current?.revision!==input.expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed. Reload before saving.');
  const connections=(await client.query(`SELECT id,provider,enabled,credential_file IS NOT NULL AS "hasCredential",health,
    last_error_code AS "lastErrorCode",last_checked_at AS "lastCheckedAt",capabilities FROM agent_connections`)).rows as ConnectionRow[];
  const required=new Map<string,RequiredConfigurationVerification>();
  const groups=new Map<string,{model:string;reasoningEffort:ReasoningEffort;connectionIds:string[]}>();
  for(const assignment of assignmentsOf({assignments:input.assignments})){
    validatePreferences(assignment,connections);
    const candidates=orderedCandidates(assignment,connections);
    const reasoningEffort=assignment.reasoningEffort??'model_default';
    if(!candidates.some(item=>verified(item,assignment)))groups.set(`${assignment.provider}:${assignment.model}:${reasoningEffort}`,
      {model:assignment.model,reasoningEffort,connectionIds:candidates.map(item=>item.id)});
    for(const connection of candidates.filter(item=>!verified(item,assignment))){
      const item={connectionId:connection.id,model:assignment.model,reasoningEffort};
      required.set(`${item.connectionId}:${item.model}:${item.reasoningEffort}`,item);
    }
  }
  return {ready:groups.size===0,groups:[...groups.values()],tests:[...required.values()]};
}

export async function disconnectAgentConnection(client:EvidenceClient,id:string,expectedRevision:number,deleteCredential:()=>Promise<unknown>){
  // Match settings updates' lock order; execution takes only an account lock.
  const stored=(await client.query('SELECT revision,assignments,routing FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  const connections=(await client.query(`SELECT ${connectionProjection} FROM agent_connections ORDER BY id FOR UPDATE`)).rows as ConnectionRow[];
  const row=connections.find(item=>item.id===id);
  if(!row)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
  if(row.capabilities.archivedAt)return {id,state:'disconnected' as const,revision:stored.revision};
  if(stored.revision!==expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed. Reload before disconnecting.');
  const normalized=normalizeStored(stored,connections);
  const routes=[['default',normalized.assignments.default],...Object.entries(normalized.assignments.overrides)] as Array<[string,AgentAssignment]>;
  const active=(await client.query(`SELECT EXISTS(SELECT 1 FROM agent_calls WHERE connection_id=$1 AND state='running' AND lease_expires_at>now())
    OR EXISTS(SELECT 1 FROM agent_connection_tests WHERE connection_id=$1 AND state='running' AND lease_expires_at>now()) AS busy`,[id])).rows[0];
  if(active?.busy)throw new EvidenceReviewError(409,'agent_account_busy','This account has active work. Disconnect after it finishes.');
  // The broker also checks logins and serializes credential removal with them.
  await deleteCredential();
  for(const [,assignment] of routes)assignment.accountPreferences=assignment.accountPreferences.filter(value=>value!==id);
  await client.query(`UPDATE agent_connections SET credential_file=NULL,enabled=false,health='untested',last_error_code=NULL,
    lifecycle_state='archived',auth_state='disconnected',archived_at=now(),configuration_revision=configuration_revision+1,
    capabilities=(capabilities-'tierTests')||jsonb_build_object('archivedAt',to_jsonb(now()::text)),updated_at=now() WHERE id=$1`,[id]);
  const routing=stored.routing?TaskRoutingSchema.parse(stored.routing):null;
  if(routing){if(routing.preferredAccountId===id)routing.preferredAccountId=null;
    for(const policy of Object.values(routing.tasks))if(policy.override)policy.override.accountPreferences=policy.override.accountPreferences.filter(value=>value!==id);}
  await client.query('UPDATE processing_settings SET assignments=$1::jsonb,routing=COALESCE($2::jsonb,routing),revision=revision+1,updated_at=now() WHERE singleton',
    [JSON.stringify(normalized.assignments),routing?JSON.stringify(routing):null]);
  return {id,state:'disconnected' as const,revision:stored.revision+1};
}

export async function updateProcessingSettings(client:EvidenceClient,raw:unknown){
  const input=ProcessingSettingsInputSchema.parse(raw);
  const current=(await client.query('SELECT revision FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  if(current.revision!==input.expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed. Reload before saving.');
  const connections=(await client.query(`SELECT id,provider,enabled,credential_file IS NOT NULL AS "hasCredential",health,
    last_error_code AS "lastErrorCode",last_checked_at AS "lastCheckedAt",capabilities FROM agent_connections`)).rows as ConnectionRow[];
  for(const assignment of assignmentsOf({assignments:input.assignments})){
    validatePreferences(assignment,connections);
    if(!orderedCandidates(assignment,connections).some(item=>verified(item,assignment)))
      throw new EvidenceReviewError(400,'agent_configuration_unverified','Verify this model and reasoning setting before assigning it.');
  }
  await client.query(`UPDATE processing_settings SET source_defaults=$1::jsonb,assignments=$2::jsonb,fallbacks='[]'::jsonb,
    monthly_api_budget_usd=NULL,revision=revision+1,updated_at=now() WHERE singleton`,[
    JSON.stringify(input.sourceDefaults),JSON.stringify(input.assignments)]);
  return {revision:input.expectedRevision+1};
}


export async function modelSettings(client:EvidenceClient){
  const current=await processingSettings(client);
  const {routing}=(await client.query('SELECT routing FROM processing_settings WHERE singleton')).rows[0]!;
  const parsed=TaskRoutingSchema.parse(routing);
  const checks=(await client.query(`SELECT id,connection_id AS "connectionId",model,COALESCE(reasoning_effort,'model_default') AS "reasoningEffort",
    reasoning_budget AS "reasoningBudget",needs_vision AS "needsVision",state,error_code AS "errorCode",created_at AS "createdAt"
    FROM agent_connection_tests ORDER BY created_at DESC LIMIT 60`)).rows.map(row=>({...row,createdAt:evidenceDate(row.createdAt)}));
  const connections=current.connections.map(connection=>({...connection,assignedRoutes:[
    ...(parsed.preferredAccountId===connection.id?['global preference']:[]),
    ...Object.entries(parsed.tasks).filter(([,policy])=>policy.override?.accountPreferences.includes(connection.id)).map(([role])=>role+' preference')]}));
  const {assignments,...publicSettings}=current;
  return ModelSettingsSchema.parse({...publicSettings,connections,routing:parsed,checks});
}

export async function saveTaskRouting(client:EvidenceClient,raw:unknown){
  const input=TaskRoutingInputSchema.parse(raw);
  const current=(await client.query('SELECT revision FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  if(current.revision!==input.expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed elsewhere. Review the saved version before applying your draft.');
  const rows=(await client.query('SELECT id,provider,enabled FROM agent_connections')).rows;
  const connected=(id:string)=>rows.find(row=>row.id===id&&row.enabled);
  if(input.routing.preferredAccountId&&!connected(input.routing.preferredAccountId))throw new EvidenceReviewError(400,'agent_connection_unavailable','Choose an available preferred account.');
  for(const policy of Object.values(input.routing.tasks)){
    const override=policy.override;if(!override)continue;
    for(const id of override.accountPreferences)if(connected(id)?.provider!==override.provider)
      throw new EvidenceReviewError(400,'agent_account_provider_mismatch','Preferred accounts must belong to the selected model provider.');
    if(override.reasoningBudget!==undefined&&(override.reasoningBudget>64512||override.reasoningEffort&&override.reasoningEffort!=='model_default'))
      throw new EvidenceReviewError(400,'agent_reasoning_effort_invalid','Choose a native effort or a supported thinking budget up to 64,512 tokens.');
  }
  await client.query('UPDATE processing_settings SET routing=$1::jsonb,revision=revision+1,updated_at=now() WHERE singleton',[JSON.stringify(input.routing)]);
  return {revision:input.expectedRevision+1};
}

export async function saveSourceDefaults(client:EvidenceClient,raw:unknown){
  const input=SourceDefaultsInputSchema.parse(raw);
  const result=await client.query('UPDATE processing_settings SET source_defaults=$1::jsonb,revision=revision+1,updated_at=now() WHERE singleton AND revision=$2 RETURNING revision',
    [JSON.stringify(input.sourceDefaults),input.expectedRevision]);
  if(!result.rowCount)throw new EvidenceReviewError(409,'stale_settings','Settings changed elsewhere. Review the saved version before applying your draft.');
  return {revision:input.expectedRevision+1};
}
