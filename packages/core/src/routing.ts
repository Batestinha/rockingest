import {z} from 'zod';
import registry from './providerRegistry.json' with {type:'json'};
import {AgentProviderSchema,AgentModelSchema,ProcessingSettingsSchema,SourceDefaultsSchema} from './processing.js';
import {NativeSettingsSchema} from './nativeReasoning.js';
export {modelProfile} from './nativeReasoning.js';
export const PROVIDERS=registry.providers;
export const MODEL_REGISTRY_VERSION=registry.version;
export const TASK_TYPES={topo_extraction:'extraction',topo_verification:'verification',topo_escalation:'verification',runtime_review:'verification',
  candidate_review:'verification',fact_correction:'verification',parser_repair:'recovery',targeted_repair:'recovery'} as const;
export const TaskNameSchema=z.enum(['topo_extraction','topo_verification','topo_escalation','runtime_review','candidate_review','fact_correction','parser_repair','targeted_repair']);
export type TaskRole=z.infer<typeof TaskNameSchema>;
export const ExactConfigurationSchema=z.object({provider:AgentProviderSchema,model:AgentModelSchema,
  accessType:z.enum(['api','subscription']),endpoint:z.string().max(1000).nullable().default(null),
  reasoningSettings:NativeSettingsSchema.default({}),accountPreferences:z.array(z.string().uuid()).max(20).default([])
}).strict().superRefine((value,ctx)=>{
  if(new Set(value.accountPreferences).size!==value.accountPreferences.length)ctx.addIssue({code:'custom',message:'Account preferences must be unique.'});
  if(value.accessType==='subscription'&&(value.endpoint!==null||!['openai','anthropic','google','xai'].includes(value.provider)))ctx.addIssue({code:'custom',message:'Subscriptions use the provider login flow.'});
  if(value.endpoint){try{const url=new URL(value.endpoint);if(!['https:','http:'].includes(url.protocol)||url.username||url.password||url.search||url.hash)throw new Error();}catch{ctx.addIssue({code:'custom',message:'Use an API endpoint without credentials or query parameters.'});}}
  if(value.provider==='compatible'&&!value.endpoint)ctx.addIssue({code:'custom',message:'A compatible model requires its endpoint.'});
});
export type ExactConfiguration=z.infer<typeof ExactConfigurationSchema>;
export const AdaptiveTaskPolicySchema=z.object({enabled:z.boolean(),explorationEvery:z.number().int().min(5).max(100).default(10),
  maxDailyExplorations:z.number().int().min(0).max(100).default(12),minIndependentCases:z.number().int().min(8).max(1000).default(8),
  minSources:z.number().int().min(3).max(100).default(3),halfLifeDays:z.number().int().min(7).max(180).default(30),
  discoverModels:z.boolean().default(true)}).strict();
export const TaskPolicySchema=z.object({primary:ExactConfigurationSchema.nullable(),fallbacks:z.array(ExactConfigurationSchema).max(11),
  adaptive:AdaptiveTaskPolicySchema.optional(),
  primaryCount:z.number().int().min(1).max(12).optional()}).strict()
  .superRefine((value,ctx)=>{
    if(!value.primary&&value.fallbacks.length)ctx.addIssue({code:'custom',message:'Choose a primary configuration before adding fallbacks.'});
    if((value.primaryCount??1)>1+value.fallbacks.length)ctx.addIssue({code:'custom',message:'Primary count exceeds configured models.'});
  });
// Topo escalation runs only after topo verification spends a photo's repair rounds. Routing saved
// before it existed reads as unconfigured, so those photos keep waiting until a model is chosen.
export const TaskRoutingSchema=z.object({version:z.literal(3),preferredAccountId:z.string().uuid().nullable(),tasks:z.object({
  topo_extraction:TaskPolicySchema,topo_verification:TaskPolicySchema,topo_escalation:TaskPolicySchema.default({primary:null,fallbacks:[]}),runtime_review:TaskPolicySchema,candidate_review:TaskPolicySchema,
  fact_correction:TaskPolicySchema,parser_repair:TaskPolicySchema,targeted_repair:TaskPolicySchema}).strict()}).strict();
export type TaskRouting=z.infer<typeof TaskRoutingSchema>;
export const defaultRouting=():TaskRouting=>TaskRoutingSchema.parse({version:3,preferredAccountId:null,
  tasks:Object.fromEntries(Object.keys(TASK_TYPES).map(task=>[task,{primary:null,fallbacks:[]}]))});
export function taskConfigurations(policy:TaskRouting['tasks'][TaskRole]):ExactConfiguration[]{return policy.primary?[policy.primary,...policy.fallbacks]:[];}
export function effectiveEndpoint(provider:ExactConfiguration['provider'],accessType:string,endpoint:string|null|undefined){
  return accessType==='subscription'?null:(endpoint||PROVIDERS[provider].endpoint).replace(/\/+$/u,'');
}
export function configurationMatchesAccount(value:ExactConfiguration,account:{provider:string;accessType:string;endpoint?:string|null}){
  return value.provider===account.provider&&value.accessType===account.accessType&&
    effectiveEndpoint(value.provider,value.accessType,value.endpoint)===effectiveEndpoint(value.provider,account.accessType,account.endpoint);
}
export const RoutingCandidateSchema=z.object({connectionId:z.string().uuid(),provider:AgentProviderSchema,model:AgentModelSchema,
  accessType:z.enum(['api','subscription']),endpoint:z.string().nullable(),reasoningSettings:NativeSettingsSchema,
  accessChecked:z.boolean(),available:z.boolean(),preferred:z.boolean(),basis:z.enum(['primary','fallback']),position:z.number().int(),
  assessed:z.number().int(),passed:z.number().int(),failed:z.number().int(),reason:z.string(),configurationKey:z.string()});
export const RoutingPreviewSchema=z.object({task:TaskNameSchema,asOf:z.string(),candidateCount:z.number().int().optional(),excludedCount:z.number().int().optional(),
  learning:z.object({revision:z.number().int().nonnegative(),policy:AdaptiveTaskPolicySchema}).optional(),
  candidates:z.array(RoutingCandidateSchema),excluded:z.array(z.object({connectionId:z.string(),model:z.string(),reason:z.string(),position:z.number().int().optional()})),next:RoutingCandidateSchema.nullable()});
export type RoutingPreview=z.infer<typeof RoutingPreviewSchema>;
export const TaskRoutingInputSchema=z.object({expectedRevision:z.number().int().positive(),routing:TaskRoutingSchema}).strict();
export const SourceDefaultsInputSchema=z.object({expectedRevision:z.number().int().positive(),sourceDefaults:SourceDefaultsSchema}).strict();
export const ModelSettingsSchema=ProcessingSettingsSchema.extend({routing:TaskRoutingSchema,
  checks:z.array(z.object({id:z.string(),connectionId:z.string(),model:z.string(),reasoningSettings:NativeSettingsSchema.nullable(),
    needsVision:z.boolean(),state:z.string(),errorCode:z.string().nullable(),createdAt:z.string()}))});
export type ModelSettings=z.infer<typeof ModelSettingsSchema>;
export const ModelResultsSchema=z.object({asOf:z.string(),total:z.number(),items:z.array(z.object({
  id:z.string(),task:z.string(),model:z.string(),provider:AgentProviderSchema,connectionId:z.string(),accountName:z.string(),
  reasoningSettings:NativeSettingsSchema.nullable(),reasoningEffort:z.string(),reasoningBudget:z.number().nullable(),state:z.string(),errorCode:z.string().nullable(),
  createdAt:z.string(),finishedAt:z.string().nullable(),configurationKey:z.string().nullable(),selection:z.record(z.unknown()),
  assessments:z.array(z.object({kind:z.string(),sourceId:z.string(),verdict:z.string(),detail:z.string(),createdAt:z.string()}))}))});
