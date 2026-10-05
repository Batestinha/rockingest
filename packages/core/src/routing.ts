import {z} from 'zod';
import registry from './providerRegistry.json' with {type:'json'};
import {AgentAssignmentSchema,AgentProviderSchema,AgentModelSchema,ReasoningEffortSchema,ProcessingSettingsSchema,SourceDefaultsSchema} from './processing.js';

export const PROVIDERS=registry.providers;
export const MODEL_REGISTRY_VERSION=registry.version;
export const ModelCategorySchema=z.enum(['efficient','balanced','frontier']);
export const StartingEffortSchema=z.enum(['model_default','low','medium','high']);
export const TaskPolicySchema=z.object({
  startingCategory:ModelCategorySchema,startingEffort:StartingEffortSchema,
  allowedCategories:z.array(ModelCategorySchema).min(1).max(3).default(['efficient','balanced','frontier']),
  override:AgentAssignmentSchema.nullable().default(null)
}).strict().superRefine((value,ctx)=>{
  if(!value.allowedCategories.includes(value.startingCategory))ctx.addIssue({code:'custom',message:'The starting category must be allowed.'});
  if(new Set(value.allowedCategories).size!==value.allowedCategories.length)ctx.addIssue({code:'custom',message:'Categories must be unique.'});
});
export const TaskRoutingSchema=z.object({version:z.literal(2),preferredAccountId:z.string().uuid().nullable(),
  tasks:z.object({extraction:TaskPolicySchema,verification:TaskPolicySchema,recovery:TaskPolicySchema}).strict()}).strict();
export type TaskRouting=z.infer<typeof TaskRoutingSchema>;
export type ModelCategory=z.infer<typeof ModelCategorySchema>;
export type TaskRole=keyof TaskRouting['tasks'];
export const TASK_TYPES={topo_extraction:'extraction',topo_verification:'verification',runtime_review:'verification',
  candidate_review:'verification',fact_correction:'verification',parser_repair:'recovery',targeted_repair:'recovery'} as const;
export const defaultRouting=():TaskRouting=>TaskRoutingSchema.parse({version:2,preferredAccountId:null,tasks:{
  extraction:{startingCategory:'efficient',startingEffort:'medium'},
  verification:{startingCategory:'balanced',startingEffort:'high'},
  recovery:{startingCategory:'frontier',startingEffort:'high'}}});
export function modelProfile(provider:string,model:string){
  return registry.profiles.find(item=>item.provider===provider&&new RegExp(item.pattern,'i').test(model));
}
export function modelCategory(provider:string,model:string,capabilities:Record<string,any>):{category:ModelCategory|null;source:'built_in'|'user'|'unknown'}{
  const custom=capabilities.modelCategories?.[model];
  if(ModelCategorySchema.safeParse(custom).success)return {category:custom as ModelCategory,source:'user'};
  const profile=modelProfile(provider,model);
  if(!profile)return {category:null,source:'unknown'};
  const match=Object.entries(profile.categories??{}).find(([name])=>model.toLowerCase().includes(name));
  return {category:(match?.[1]??profile.category) as ModelCategory,source:'built_in'};
}
export function reasoningControls(provider:string,model:string,capabilities:Record<string,any>){
  const entry=capabilities.modelCatalog?.entries?.find((value:any)=>value.model===model);
  const profile=modelProfile(provider,model);
  const efforts=(entry?.reasoningEfforts??profile?.efforts??[]).filter((value:string)=>ReasoningEffortSchema.safeParse(value).success);
  const budget=entry?.reasoningBudget??profile?.budget??null;
  return {efforts:['model_default',...efforts] as z.infer<typeof ReasoningEffortSchema>[],budget,adjustable:efforts.length>0||Boolean(budget)};
}
export const RoutingCandidateSchema=z.object({
  connectionId:z.string().uuid(),provider:AgentProviderSchema,model:AgentModelSchema,
  reasoningEffort:ReasoningEffortSchema,reasoningBudget:z.number().int().nullable(),
  category:ModelCategorySchema.nullable(),accessChecked:z.boolean(),available:z.boolean(),
  preferred:z.boolean(),basis:z.enum(['override','starting_recommendation','observed_results']),
  assessed:z.number().int(),passed:z.number().int(),failed:z.number().int(),reason:z.string(),
  configurationKey:z.string()
});
export const RoutingPreviewSchema=z.object({task:z.string(),asOf:z.string(),candidateCount:z.number().int().optional(),excludedCount:z.number().int().optional(),candidates:z.array(RoutingCandidateSchema),
  excluded:z.array(z.object({connectionId:z.string(),model:z.string(),reason:z.string()})),
  next:RoutingCandidateSchema.nullable()});
export type RoutingPreview=z.infer<typeof RoutingPreviewSchema>;
export const TaskRoutingInputSchema=z.object({expectedRevision:z.number().int().positive(),routing:TaskRoutingSchema}).strict();
export const SourceDefaultsInputSchema=z.object({expectedRevision:z.number().int().positive(),sourceDefaults:SourceDefaultsSchema}).strict();
export const ModelSettingsSchema=ProcessingSettingsSchema.omit({assignments:true}).extend({routing:TaskRoutingSchema,
  checks:z.array(z.object({id:z.string(),connectionId:z.string(),model:z.string(),reasoningEffort:z.string(),reasoningBudget:z.number().nullable(),
    needsVision:z.boolean(),state:z.string(),errorCode:z.string().nullable(),createdAt:z.string()}))});
export type ModelSettings=z.infer<typeof ModelSettingsSchema>;
export const ModelResultsSchema=z.object({asOf:z.string(),total:z.number(),items:z.array(z.object({
  id:z.string(),task:z.string(),model:z.string(),provider:AgentProviderSchema,connectionId:z.string(),accountName:z.string(),
  reasoningEffort:z.string(),reasoningBudget:z.number().nullable(),state:z.string(),errorCode:z.string().nullable(),
  createdAt:z.string(),finishedAt:z.string().nullable(),configurationKey:z.string().nullable(),
  selection:z.record(z.unknown()),assessments:z.array(z.object({kind:z.string(),sourceId:z.string(),verdict:z.string(),detail:z.string(),createdAt:z.string()}))
}))});
