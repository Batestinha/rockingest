import {capabilityTierStates,inferCapabilityTier,recommendedCapabilityModel,ProcessingSettingsSchema,ProcessingSettingsInputSchema,
  type AgentAssignment,type CapabilityTier} from '@topomare/rockingest-core';
import {evidenceDate,EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';

export const connectionProjection=`id,name,provider,access_type AS "accessType",endpoint,enabled,health,capabilities,
  credential_file IS NOT NULL AS "hasCredential",last_error_code AS "lastErrorCode",last_checked_at AS "lastCheckedAt"`;

type StoredSettings={assignments:{default:AgentAssignment;overrides:{extraction?:AgentAssignment|undefined;
  verification?:AgentAssignment|undefined;recovery?:AgentAssignment|undefined}};fallbacks:AgentAssignment[]};
type ConnectionRow={id:string;provider:'openai'|'anthropic'|'google'|'compatible';enabled:boolean;hasCredential?:boolean;
  capabilities:Record<string,any>};

export function assignmentRoutes(settings:StoredSettings,connectionId:string):string[]{
  const routes:string[]=[];
  if(settings.assignments.default.connectionId===connectionId)routes.push('default');
  for(const role of ['extraction','verification','recovery'] as const)
    if(settings.assignments.overrides[role]?.connectionId===connectionId)routes.push(role);
  settings.fallbacks.forEach((assignment,index)=>{if(assignment.connectionId===connectionId)routes.push(`fallback:${index+1}`);});
  return routes;
}

function inferredAssignment(assignment:AgentAssignment,connections:ConnectionRow[]):AgentAssignment{
  if(assignment.capabilityTier)return assignment;
  const connection=connections.find(item=>item.id===assignment.connectionId);
  if(!connection)return assignment;
  const capabilityTier=inferCapabilityTier(connection.provider,assignment.model,connection.capabilities.capabilityTierMappings);
  return capabilityTier?{...assignment,capabilityTier}:assignment;
}

function allAssignments(settings:StoredSettings):AgentAssignment[]{
  return [settings.assignments.default,...Object.values(settings.assignments.overrides).filter((value):value is AgentAssignment=>Boolean(value)),...settings.fallbacks];
}

export async function processingSettings(client:EvidenceClient){
  const settings=(await client.query('SELECT * FROM processing_settings WHERE singleton')).rows[0]!;
  const connections=(await client.query(`SELECT ${connectionProjection} FROM agent_connections ORDER BY created_at,id`)).rows;
  const usage=(await client.query(`SELECT count(*) FILTER(WHERE c.access_type='api')::int AS "apiCalls",
    count(*) FILTER(WHERE c.access_type='subscription')::int AS "subscriptionCalls",
    COALESCE(sum(a.cost_usd),0)::float AS "estimatedUsd",
    count(*) FILTER(WHERE c.access_type='api' AND a.cost_usd IS NULL)::int AS "unpricedCalls",
    COALESCE(sum(a.reserved_usd) FILTER(WHERE a.state='running'),0)::float AS "reservedUsd",
    (date_trunc('month',now() AT TIME ZONE 'UTC')+interval '1 month') AT TIME ZONE 'UTC' AS "monthResetsAt"
    FROM agent_calls a JOIN agent_connections c ON c.id=a.connection_id
    WHERE a.created_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'`)).rows[0]!;
  const health=(await client.query(`SELECT
    (SELECT state='suspended' FROM source_automation_controls WHERE singleton) AS paused,
    (SELECT max(completed_at) FROM backup_recovery_sets WHERE status='completed') AS "backupCompletedAt",
    COALESCE((SELECT max(completed_at)>now()-interval '36 hours' FROM backup_recovery_sets WHERE status='completed'),false) AS "backupFresh",
    (SELECT count(*)::int FROM approved_delivery_outbox WHERE state<>'delivered') AS "pendingDeliveries",
    (SELECT count(*)::int FROM approved_delivery_outbox WHERE state IN('waiting','revoked','awaiting_authorization')) AS "waitingDeliveries",
    (SELECT count(*)::int FROM agent_calls WHERE state='running' AND lease_expires_at>now()) AS "activeCalls"`)).rows[0]!;
  const stored={assignments:settings.assignments,fallbacks:settings.fallbacks} as StoredSettings;
  const normalized:StoredSettings={assignments:{default:inferredAssignment(stored.assignments.default,connections as ConnectionRow[]),
    overrides:Object.fromEntries(Object.entries(stored.assignments.overrides).map(([role,assignment])=>
      [role,inferredAssignment(assignment as AgentAssignment,connections as ConnectionRow[])]))},
    fallbacks:stored.fallbacks.map(assignment=>inferredAssignment(assignment,connections as ConnectionRow[]))};
  return ProcessingSettingsSchema.parse({revision:settings.revision,sourceDefaults:settings.source_defaults,
    assignments:normalized.assignments,fallbacks:normalized.fallbacks,
    monthlyApiBudgetUsd:settings.monthly_api_budget_usd===null?null:Number(settings.monthly_api_budget_usd),
    connections:connections.map(row=>{const connection=row as ConnectionRow&Record<string,unknown>;
      const routes=assignmentRoutes(normalized,connection.id);
      const assignedModels=allAssignments(normalized).filter(assignment=>assignment.connectionId===connection.id).map(assignment=>assignment.model);
      const archivedAt=connection.capabilities.archivedAt;
      const {hasCredential,...publicConnection}=connection;
      return {...publicConnection,
        authenticationState:archivedAt?'disconnected':hasCredential?'connected':'not_connected',
        credentialFingerprintSuffix:connection.capabilities.credentialFingerprintSuffix??null,
        assignedRoutes:routes,capabilityTiers:capabilityTierStates(connection.provider,connection.capabilities,assignedModels),
        lastCheckedAt:connection.lastCheckedAt?evidenceDate(connection.lastCheckedAt):null};}),
    usage:{...usage,monthResetsAt:evidenceDate(usage.monthResetsAt)},
    health:{...health,backupCompletedAt:health.backupCompletedAt?evidenceDate(health.backupCompletedAt):null}});
}

export interface RequiredTierVerification{connectionId:string;tier:CapabilityTier;model:string}
export async function requiredTierVerifications(client:EvidenceClient,raw:unknown):Promise<RequiredTierVerification[]>{
  const input=ProcessingSettingsInputSchema.parse(raw);
  const current=(await client.query('SELECT assignments,fallbacks FROM processing_settings WHERE singleton')).rows[0]!;
  const prior={assignments:current.assignments,fallbacks:current.fallbacks} as StoredSettings;
  const assignments=allAssignments({assignments:input.assignments,fallbacks:input.fallbacks});
  const ids=[...new Set(assignments.map(value=>value.connectionId))];
  const connections=(await client.query('SELECT id,provider,enabled,capabilities FROM agent_connections WHERE id=ANY($1::uuid[])',[ids])).rows as ConnectionRow[];
  if(connections.length!==ids.length||connections.some(connection=>!connection.enabled))
    throw new EvidenceReviewError(400,'agent_connection_unavailable','Choose a connected account for every assignment.');
  const existing=allAssignments(prior);
  const required=new Map<string,RequiredTierVerification>();
  for(const assignment of assignments){
    const connection=connections.find(item=>item.id===assignment.connectionId)!;
    const unchanged=existing.some(value=>value.connectionId===assignment.connectionId&&value.model===assignment.model);
    if(!assignment.capabilityTier){
      if(!unchanged&&!connection.capabilities.testedModels?.includes(assignment.model))
        throw new EvidenceReviewError(400,'agent_model_untested','Choose a capability tier instead of an unverified exact model.');
      continue;
    }
    const inferred=inferCapabilityTier(connection.provider,assignment.model,connection.capabilities.capabilityTierMappings);
    if(inferred!==assignment.capabilityTier)
      throw new EvidenceReviewError(400,'agent_tier_model_mismatch','The pinned model does not belong to the selected account capability tier.');
    if(unchanged)continue;
    const verified=connection.capabilities.tierVerifications?.[assignment.capabilityTier]?.model===assignment.model||
      connection.capabilities.testedModels?.includes(assignment.model);
    if(verified)continue;
    const recommended=recommendedCapabilityModel(connection.provider,assignment.capabilityTier,connection.capabilities);
    if(recommended!==assignment.model)
      throw new EvidenceReviewError(400,'agent_tier_model_mismatch','Refresh the account and choose its current capability-tier model.');
    const item={connectionId:assignment.connectionId,tier:assignment.capabilityTier,model:assignment.model};
    required.set(`${item.connectionId}:${item.tier}`,item);
  }
  return [...required.values()];
}

export async function disconnectAgentConnection(client:EvidenceClient,id:string,deleteCredential:()=>Promise<unknown>){
  const row=(await client.query('SELECT enabled,credential_file,capabilities FROM agent_connections WHERE id=$1 FOR UPDATE',[id])).rows[0];
  if(!row)throw new EvidenceReviewError(404,'agent_connection_not_found','Connection does not exist.');
  if((row.capabilities as Record<string,unknown>)?.archivedAt)return {id,state:'disconnected' as const};
  const stored=(await client.query('SELECT assignments,fallbacks FROM processing_settings WHERE singleton FOR UPDATE')).rows[0] as any;
  const blockingRoutes=assignmentRoutes({assignments:stored.assignments,fallbacks:stored.fallbacks},id);
  if(blockingRoutes.length)throw new EvidenceReviewError(409,'agent_connection_assigned',
    `Remove this account from ${blockingRoutes.join(', ')} before disconnecting it.`,{blockingRoutes});
  if(row.credential_file)await deleteCredential();
  await client.query(`UPDATE agent_connections SET credential_file=NULL,enabled=false,health='untested',last_error_code=NULL,
    capabilities=(capabilities-'tierTests')||jsonb_build_object('archivedAt',to_jsonb(now()::text)),updated_at=now() WHERE id=$1`,[id]);
  return {id,state:'disconnected' as const};
}

export async function updateProcessingSettings(client:EvidenceClient,raw:unknown){
  const input=ProcessingSettingsInputSchema.parse(raw);
  const current=(await client.query('SELECT revision,assignments,fallbacks FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  if(current.revision!==input.expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed. Reload before saving.');
  const assignments=[input.assignments.default,...Object.values(input.assignments.overrides).filter((value):value is typeof input.assignments.default=>Boolean(value)),...input.fallbacks];
  const ids=[...new Set(assignments.map(value=>value.connectionId))];
  const connections=(await client.query('SELECT id,provider,enabled,capabilities FROM agent_connections WHERE id=ANY($1::uuid[])',[ids])).rows as ConnectionRow[];
  if(connections.length!==ids.length||connections.some(connection=>!connection.enabled))
    throw new EvidenceReviewError(400,'agent_connection_unavailable','Choose an enabled connection for every assignment.');
  for(const assignment of assignments){
    const connection=connections.find(connection=>connection.id===assignment.connectionId)!;
    const capabilities=connection.capabilities;
    const prior=current.assignments as typeof input.assignments;
    const existing=[prior.default,...Object.values(prior.overrides).filter((value):value is typeof input.assignments.default=>Boolean(value)),...(current.fallbacks as typeof input.fallbacks)];
    const unchanged=existing.some(value=>value.connectionId===assignment.connectionId&&value.model===assignment.model);
    if(assignment.capabilityTier&&inferCapabilityTier(connection.provider,assignment.model,capabilities.capabilityTierMappings)!==assignment.capabilityTier)
      throw new EvidenceReviewError(400,'agent_tier_model_mismatch','The pinned model does not belong to the selected account capability tier.');
    const verified=!assignment.capabilityTier?capabilities.testedModels?.includes(assignment.model):
      capabilities.tierVerifications?.[assignment.capabilityTier]?.model===assignment.model||capabilities.testedModels?.includes(assignment.model);
    if(!unchanged&&!verified)
      throw new EvidenceReviewError(400,'agent_tier_unverified','Verify this account and capability tier before assigning it.');
  }
  await client.query(`UPDATE processing_settings SET source_defaults=$1::jsonb,assignments=$2::jsonb,fallbacks=$3::jsonb,
    monthly_api_budget_usd=$4,revision=revision+1,updated_at=now() WHERE singleton`,[
    JSON.stringify(input.sourceDefaults),JSON.stringify(input.assignments),JSON.stringify(input.fallbacks),input.monthlyApiBudgetUsd]);
  return {revision:input.expectedRevision+1};
}
