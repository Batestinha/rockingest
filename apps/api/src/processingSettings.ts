import {ProcessingSettingsSchema,ProcessingSettingsInputSchema} from '@topomare/rockingest-core';
import {evidenceDate,EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';

export const connectionProjection=`id,name,provider,access_type AS "accessType",endpoint,enabled,health,capabilities,
  last_error_code AS "lastErrorCode",last_checked_at AS "lastCheckedAt"`;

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
  return ProcessingSettingsSchema.parse({revision:settings.revision,sourceDefaults:settings.source_defaults,
    assignments:settings.assignments,fallbacks:settings.fallbacks,
    monthlyApiBudgetUsd:settings.monthly_api_budget_usd===null?null:Number(settings.monthly_api_budget_usd),
    connections:connections.map(row=>({...row,lastCheckedAt:row.lastCheckedAt?evidenceDate(row.lastCheckedAt):null})),
    usage:{...usage,monthResetsAt:evidenceDate(usage.monthResetsAt)},
    health:{...health,backupCompletedAt:health.backupCompletedAt?evidenceDate(health.backupCompletedAt):null}});
}

export async function updateProcessingSettings(client:EvidenceClient,raw:unknown){
  const input=ProcessingSettingsInputSchema.parse(raw);
  const current=(await client.query('SELECT revision,assignments,fallbacks FROM processing_settings WHERE singleton FOR UPDATE')).rows[0]!;
  if(current.revision!==input.expectedRevision)throw new EvidenceReviewError(409,'stale_settings','Settings changed. Reload before saving.');
  const assignments=[input.assignments.default,...Object.values(input.assignments.overrides).filter((value):value is typeof input.assignments.default=>Boolean(value)),...input.fallbacks];
  const ids=[...new Set(assignments.map(value=>value.connectionId))];
  const connections=(await client.query('SELECT id,enabled,capabilities FROM agent_connections WHERE id=ANY($1::uuid[])',[ids])).rows;
  if(connections.length!==ids.length||connections.some(connection=>!connection.enabled))
    throw new EvidenceReviewError(400,'agent_connection_unavailable','Choose an enabled connection for every assignment.');
  for(const assignment of assignments){
    const capabilities=connections.find(connection=>connection.id===assignment.connectionId)!.capabilities as {testedModels?:string[]};
    const prior=current.assignments as typeof input.assignments;
    const existing=[prior.default,...Object.values(prior.overrides).filter((value):value is typeof input.assignments.default=>Boolean(value)),...(current.fallbacks as typeof input.fallbacks)];
    const unchanged=existing.some(value=>value.connectionId===assignment.connectionId&&value.model===assignment.model);
    if(!unchanged&&!capabilities.testedModels?.includes(assignment.model))
      throw new EvidenceReviewError(400,'agent_model_untested','Test this connection and model before assigning it.');
  }
  await client.query(`UPDATE processing_settings SET source_defaults=$1::jsonb,assignments=$2::jsonb,fallbacks=$3::jsonb,
    monthly_api_budget_usd=$4,revision=revision+1,updated_at=now() WHERE singleton`,[
    JSON.stringify(input.sourceDefaults),JSON.stringify(input.assignments),JSON.stringify(input.fallbacks),input.monthlyApiBudgetUsd]);
  return {revision:input.expectedRevision+1};
}
