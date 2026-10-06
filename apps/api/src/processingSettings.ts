import {ProcessingSettingsSchema,AgentConnectionCapabilitiesSchema,TaskRoutingSchema,TaskRoutingInputSchema,
  SourceDefaultsInputSchema,ModelSettingsSchema,taskConfigurations,configurationMatchesAccount,nativeSettingsError,
  type TaskRouting,type ExactConfiguration} from '@topomare/rockingest-core';
import {evidenceDate,EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';
export const connectionProjection=`id,name,provider,access_type AS "accessType",endpoint,enabled,health,capabilities,
  credential_file IS NOT NULL AS "hasCredential",auth_blocked_revision=configuration_revision AS "authBlocked",last_error_code AS "lastErrorCode",last_checked_at AS "lastCheckedAt"`;
type ConnectionRow={id:string;provider:ExactConfiguration['provider'];accessType:string;endpoint:string|null;enabled:boolean;
  hasCredential?:boolean;authBlocked?:boolean;health:string;lastErrorCode?:string|null;lastCheckedAt?:Date|string|null;capabilities:Record<string,any>};
export function assignmentRoutes(routing:TaskRouting,connectionId:string):string[]{
  return [...routing.preferredAccountId===connectionId?['global preference']:[],
    ...Object.entries(routing.tasks).filter(([,policy])=>taskConfigurations(policy).some(config=>config.accountPreferences.includes(connectionId))).map(([task])=>task)];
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
  if(stored&&!connection.authBlocked)return stored;
  const code=connection.lastErrorCode??null;
  const state=connection.health==='ready'?'available':code?.includes('rate_limit')||code?.includes('quota')?'limited':
    code?.includes('auth')?'unavailable':'unknown';
  return {state,source:'observed' as const,observedAt:connection.lastCheckedAt?evidenceDate(connection.lastCheckedAt):null,
    usedPercent:null,resetAt:null,detail:code};
}

export async function processingSettings(client:EvidenceClient){
  const settings=(await client.query('SELECT * FROM processing_settings WHERE singleton')).rows[0]!;
  const connections=(await client.query(`SELECT ${connectionProjection} FROM agent_connections ORDER BY created_at,id`)).rows as ConnectionRow[];
  const routing=TaskRoutingSchema.parse(settings.routing);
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
    activity:activity(totals),
    connections:connections.map(connection=>{
      const archivedAt=connection.capabilities.archivedAt;
      const {hasCredential,authBlocked,...publicConnection}=connection;
      return {...publicConnection,capabilities:AgentConnectionCapabilitiesSchema.strip().parse({...connection.capabilities,...archivedAt?{archivedAt:new Date(archivedAt).toISOString()}:{}}),
        authenticationState:archivedAt?'disconnected':authBlocked?'not_connected':hasCredential||(connection as any).endpoint==='http://rockingest-local-model:8000/v1'?'connected':'not_connected',
        credentialFingerprintSuffix:connection.capabilities.credentialFingerprintSuffix??null,
        assignedRoutes:assignmentRoutes(routing,connection.id),
        activity:activity(byConnection.find(item=>item.id===connection.id)),providerStatus:observedProviderStatus(connection),
        lastCheckedAt:connection.lastCheckedAt?evidenceDate(connection.lastCheckedAt):null};}),
    health:{...health,backupCompletedAt:health.backupCompletedAt?evidenceDate(health.backupCompletedAt):null}});
}

export async function disconnectAgentConnection(client:EvidenceClient,id:string,expectedRevision:number,deleteCredential:()=>Promise<unknown>){
  const stored=(await client.query('SELECT revision,routing FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  const row=(await client.query(`SELECT ${connectionProjection} FROM agent_connections WHERE id=$1 FOR UPDATE`,[id])).rows[0];
  if(!row)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
  if((row.capabilities as Record<string,unknown>).archivedAt)return {id,state:'disconnected' as const,revision:stored.revision};
  if(stored.revision!==expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed. Reload before disconnecting.');
  const active=(await client.query(`SELECT EXISTS(SELECT 1 FROM agent_calls WHERE connection_id=$1 AND state='running' AND lease_expires_at>now())
    OR EXISTS(SELECT 1 FROM agent_connection_tests WHERE connection_id=$1 AND state='running' AND lease_expires_at>now()) AS busy`,[id])).rows[0];
  if(active?.busy)throw new EvidenceReviewError(409,'agent_account_busy','This account has active work. Disconnect after it finishes.');
  await deleteCredential();
  await client.query(`UPDATE agent_connections SET credential_file=NULL,enabled=false,health='untested',last_error_code=NULL,
    lifecycle_state='archived',auth_state='disconnected',archived_at=now(),configuration_revision=configuration_revision+1,
    capabilities=capabilities||jsonb_build_object('archivedAt',to_jsonb(now()::text)),updated_at=now() WHERE id=$1`,[id]);
  const routing=TaskRoutingSchema.parse(stored.routing);
  if(routing.preferredAccountId===id)routing.preferredAccountId=null;
  for(const policy of Object.values(routing.tasks))for(const config of taskConfigurations(policy))
    config.accountPreferences=config.accountPreferences.filter(value=>value!==id);
  await client.query('UPDATE processing_settings SET routing=$1::jsonb,revision=revision+1,updated_at=now() WHERE singleton',[JSON.stringify(routing)]);
  return {id,state:'disconnected' as const,revision:stored.revision+1};
}
export async function modelSettings(client:EvidenceClient){
  const current=await processingSettings(client);
  const {routing}=(await client.query('SELECT routing FROM processing_settings WHERE singleton')).rows[0]!;
  const checks=(await client.query(`SELECT id,connection_id AS "connectionId",model,reasoning_settings AS "reasoningSettings",
    needs_vision AS "needsVision",state,error_code AS "errorCode",created_at AS "createdAt"
    FROM agent_connection_tests ORDER BY created_at DESC LIMIT 60`)).rows.map(row=>({...row,createdAt:evidenceDate(row.createdAt)}));
  return ModelSettingsSchema.parse({...current,routing,checks});
}
export async function saveTaskRouting(client:EvidenceClient,raw:unknown){
  const input=TaskRoutingInputSchema.parse(raw);
  const current=(await client.query('SELECT revision FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  if(current.revision!==input.expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed elsewhere. Review the saved version before applying your draft.');
  const rows=(await client.query(`SELECT ${connectionProjection} FROM agent_connections`)).rows as ConnectionRow[];
  const connected=(row:ConnectionRow)=>row.enabled&&!row.capabilities.archivedAt&&(row.hasCredential||row.endpoint==='http://rockingest-local-model:8000/v1');
  if(input.routing.preferredAccountId&&!rows.some(row=>row.id===input.routing.preferredAccountId&&connected(row)))
    throw new EvidenceReviewError(400,'agent_connection_unavailable','Choose an available preferred account.');
  for(const policy of Object.values(input.routing.tasks))for(const config of taskConfigurations(policy)){
    for(const id of config.accountPreferences)if(!rows.some(row=>row.id===id&&connected(row)&&configurationMatchesAccount(config,row)))
      throw new EvidenceReviewError(400,'agent_account_provider_mismatch','Preferred accounts must use the selected provider, access method and endpoint.');
    // Unavailable saved models stay editable. Their settings still require a provider contract.
    const suitable=rows.filter(row=>connected(row)&&configurationMatchesAccount(config,row));
    const capabilities=suitable.length?suitable.map(row=>row.capabilities):[{}];
    if(!capabilities.some(caps=>!nativeSettingsError(config.provider,config.model,config.accessType,caps,config.reasoningSettings)))
      throw new EvidenceReviewError(400,'agent_reasoning_effort_invalid','This access method does not support the selected provider reasoning settings.');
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
