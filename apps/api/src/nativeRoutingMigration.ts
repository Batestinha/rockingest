import {z} from 'zod';
import {AgentModelSchema,AgentProviderSchema,defaultRouting,ExactConfigurationSchema,TaskRoutingSchema,TASK_TYPES,effectiveEndpoint,
  type ExactConfiguration,type NativeSettings} from '@topomare/rockingest-core';
// Decode only historical v2 wire behavior. New assignments never pass through here.
export function legacyNativeSettings(provider:string,model:string,access:string,effort:string|undefined,budget:number|null|undefined):NativeSettings{
  if(effort==='model_default')effort=undefined;
  const value:NativeSettings={};
  if(provider==='openai'&&effort)value['reasoning.effort']=effort;
  else if(provider==='anthropic'){
    if(effort)value[access==='api'?'output_config.effort':'effort']=effort;
    if(budget!==null&&budget!==undefined){if(access==='api'){value['thinking.type']='enabled';value['thinking.budget_tokens']=budget;}else value.MAX_THINKING_TOKENS=budget;}
    else if(effort&&access==='api'&&!model.startsWith('claude-opus-4-5'))value['thinking.type']='adaptive';
  }else if(provider==='google'){
    if(budget!==null&&budget!==undefined)value['thinkingConfig.thinkingBudget']=budget;
    else if(effort)value['thinkingConfig.thinkingLevel']=effort.toUpperCase();
  }else if(provider==='cohere'&&budget!==null&&budget!==undefined){value['thinking.type']='enabled';value['thinking.token_budget']=budget;}
  else if(effort){value.reasoning_effort=effort;if(['deepseek','zai'].includes(provider))value['thinking.type']='enabled';if(provider==='qwen')value.enable_thinking=effort!=='none';}
  return value;
}
const OldConfiguration=z.object({provider:AgentProviderSchema,model:AgentModelSchema,reasoningEffort:z.string().optional(),reasoningBudget:z.number().int().nullable().optional(),accountPreferences:z.array(z.string().uuid()).default([])}).passthrough();
const OldCandidate=OldConfiguration.extend({connectionId:z.string().uuid(),basis:z.string()});
const Snapshot=z.object({expectedRevision:z.number().int().positive(),routing:z.object({version:z.literal(2),preferredAccountId:z.string().uuid().nullable(),
  tasks:z.record(z.object({override:OldConfiguration.nullable()} ).passthrough())}).passthrough(),
  accounts:z.array(z.object({id:z.string().uuid(),provider:AgentProviderSchema,accessType:z.enum(['api','subscription']),endpoint:z.string().nullable(),enabled:z.boolean(),configurationRevision:z.number().int()})),
  previews:z.array(z.object({task:z.string(),next:OldCandidate.nullable(),candidates:z.array(OldCandidate)}).passthrough())});
export function migrateRoutingSnapshot(raw:unknown){
  const snapshot=Snapshot.parse(raw),routing=defaultRouting();routing.preferredAccountId=snapshot.routing.preferredAccountId;
  const convert=(old:z.infer<typeof OldConfiguration>,accountId?:string):ExactConfiguration=>{
    const account=snapshot.accounts.find(item=>item.id===accountId)??old.accountPreferences.map(id=>snapshot.accounts.find(item=>item.id===id&&item.provider===old.provider)).find(Boolean)
      ??snapshot.accounts.find(item=>item.provider===old.provider&&item.enabled)??snapshot.accounts.find(item=>item.provider===old.provider);
    if(!account||account.provider!==old.provider)throw new Error('The saved override has no account scope. Resolve it before migrating.');
    return ExactConfigurationSchema.parse({provider:old.provider,model:old.model,accessType:account.accessType,endpoint:account.endpoint,
      reasoningSettings:legacyNativeSettings(old.provider,old.model,account.accessType,old.reasoningEffort,old.reasoningBudget),
      accountPreferences:old.accountPreferences.filter(id=>snapshot.accounts.some(item=>item.id===id&&item.provider===old.provider&&item.accessType===account.accessType&&effectiveEndpoint(item.provider,item.accessType,item.endpoint)===effectiveEndpoint(account.provider,account.accessType,account.endpoint)))});
  };
  for(const [task,role] of Object.entries(TASK_TYPES)){
    if(task==='topo_escalation')continue; // Chosen explicitly; legacy settings had no escalation.
    const preview=snapshot.previews.find(item=>item.task===task);if(!preview)throw new Error(`Missing migration preview: ${task}`);
    const override=snapshot.routing.tasks[role]?.override;
    const selected=preview.next?convert(preview.next,preview.next.connectionId):null;
    const primary=override?convert(override,preview.candidates.find(item=>item.basis==='override'&&item.model===override.model&&item.provider===override.provider)?.connectionId):selected;
    const same=(a:ExactConfiguration,b:ExactConfiguration)=>a.provider===b.provider&&a.model===b.model&&a.accessType===b.accessType&&effectiveEndpoint(a.provider,a.accessType,a.endpoint)===effectiveEndpoint(b.provider,b.accessType,b.endpoint)&&JSON.stringify(a.reasoningSettings)===JSON.stringify(b.reasoningSettings);
    routing.tasks[task as keyof typeof TASK_TYPES]={primary,fallbacks:primary&&selected&&!same(primary,selected)?[selected]:[]};
  }
  return {expectedRevision:snapshot.expectedRevision,previousRouting:snapshot.routing,accounts:snapshot.accounts,routing:TaskRoutingSchema.parse(routing)};
}
