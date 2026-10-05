import {z} from 'zod';

export const FactValueSchema=z.unknown().superRefine((value,ctx)=>{
  let count=0;
  const valid=(item:unknown,depth:number):boolean=>{
    if(depth>20||++count>10000)return false;
    if(item===null||typeof item==='boolean')return true;
    if(typeof item==='string')return item.length<=100000;
    if(typeof item==='number')return Number.isFinite(item)&&Math.abs(item)<=Number.MAX_SAFE_INTEGER;
    if(Array.isArray(item))return item.length<=1000&&item.every(child=>valid(child,depth+1));
    if(typeof item==='object')return Object.keys(item).length<=500&&Object.entries(item).every(([key,child])=>key.length<=240&&valid(child,depth+1));
    return false;
  };
  if(!valid(value,0))ctx.addIssue({code:'custom',message:'Fact value must be bounded JSON.'});
});


export const AgentProviderSchema=z.enum(['openai','anthropic','google','xai','deepseek','qwen','mistral','meta','kimi','cohere','zai','minimax','compatible']);
export const AgentRoleSchema=z.enum(['extraction','verification','recovery']);
export const AgentModelSchema=z.string().trim().regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$/u);
export const CapabilityTierSchema=z.enum(['efficient','balanced','maximum']);
export const ReasoningEffortSchema=z.enum(['model_default','none','minimal','low','medium','high','xhigh','max']);
export type CapabilityTier=z.infer<typeof CapabilityTierSchema>;
export type ReasoningEffort=z.infer<typeof ReasoningEffortSchema>;
export const CAPABILITY_TIER_REGISTRY_VERSION='2026-10-05.1';
export const CAPABILITY_TIERS=CapabilityTierSchema.options;
export const AgentAssignmentSchema=z.object({provider:AgentProviderSchema,model:AgentModelSchema,
  capabilityTier:CapabilityTierSchema.optional(),reasoningEffort:ReasoningEffortSchema.optional(),
  reasoningBudget:z.number().int().min(0).max(262144).optional(),
  accountPreferences:z.array(z.string().uuid()).max(20).default([])}).strict().superRefine((value,ctx)=>{
  if(new Set(value.accountPreferences).size!==value.accountPreferences.length)
    ctx.addIssue({code:'custom',path:['accountPreferences'],message:'Account preferences must be unique.'});
});
export const SourceDefaultsSchema=z.object({checkIntervalMinutes:z.number().int().min(5).max(525600),
  scope:z.enum(['website','section','page'])}).strict();
export const ProcessingSettingsInputSchema=z.object({requestId:z.string().uuid(),expectedRevision:z.number().int().positive(),
  sourceDefaults:SourceDefaultsSchema,
  assignments:z.object({default:AgentAssignmentSchema,
    overrides:z.object({extraction:AgentAssignmentSchema.optional(),verification:AgentAssignmentSchema.optional(),recovery:AgentAssignmentSchema.optional()}).strict()}).strict()}).strict();
const TierVerificationSchema=z.object({model:AgentModelSchema,verifiedAt:z.string().datetime({offset:true}),
  registryVersion:z.string().min(1).max(80)}).strict();
const TierTestSchema=z.object({testId:z.string().uuid(),model:AgentModelSchema,registryVersion:z.string().min(1).max(80).optional(),
  reasoningEffort:ReasoningEffortSchema.optional()}).strict();
export const AgentCatalogEntrySchema=z.object({model:AgentModelSchema,displayName:z.string().min(1).max(200),
  reasoningEfforts:z.array(ReasoningEffortSchema).max(8).optional(),defaultReasoningEffort:ReasoningEffortSchema.optional(),
  inputModalities:z.array(z.enum(['text','image','audio','video'])).max(4).optional(),
  contextWindow:z.number().int().positive().optional(),outputLimit:z.number().int().positive().optional(),
  reasoningBudget:z.object({min:z.number().int(),max:z.number().int()}).optional(),
  structuredOutput:z.boolean().optional(),suggested:z.boolean().optional()}).strict();
const VerifiedConfigurationSchema=z.object({model:AgentModelSchema,reasoningEffort:ReasoningEffortSchema.optional(),
  verifiedAt:z.string().datetime({offset:true}),reasoningBudget:z.number().int().nullable().optional(),
  registryVersion:z.string().optional(),vision:z.boolean().optional()}).strict();
export const AccountActivitySchema=z.object({attempts:z.number().int().nonnegative(),succeeded:z.number().int().nonnegative(),
  failed:z.number().int().nonnegative(),active:z.number().int().nonnegative(),inputTokens:z.number().int().nonnegative().nullable(),
  outputTokens:z.number().int().nonnegative().nullable(),averageDurationMs:z.number().nonnegative().nullable(),
  lastAttemptAt:z.string().datetime({offset:true}).nullable()}).strict();
export const ProviderStatusSchema=z.object({state:z.enum(['available','limited','unavailable','unknown']),
  source:z.enum(['provider','observed']),observedAt:z.string().datetime({offset:true}).nullable(),
  usedPercent:z.number().min(0).max(100).nullable(),resetAt:z.string().datetime({offset:true}).nullable(),
  detail:z.string().max(160).nullable()}).strict();
export const AgentConnectionCapabilitiesSchema=z.object({models:z.array(AgentModelSchema).max(500).optional(),
  accountIdentity:z.object({email:z.string().email().nullable(),source:z.enum(['provider','user']),plan:z.string().max(120).nullable().optional()}).strict().optional(),
  modelCategories:z.record(z.enum(['efficient','balanced','frontier'])).optional(),
  testedModels:z.array(AgentModelSchema).max(500).optional(),vision:z.boolean().optional(),structuredOutput:z.boolean().optional(),
  credentialFingerprintSuffix:z.string().regex(/^[a-f0-9]{8}$/u).optional(),archivedAt:z.string().datetime({offset:true}).optional(),
  modelCatalog:z.object({models:z.array(AgentModelSchema).max(500),entries:z.array(AgentCatalogEntrySchema).max(500).optional(),
    fetchedAt:z.string().datetime({offset:true}).nullable(),stale:z.boolean(),errorCode:z.string().max(160).nullable(),
    source:z.enum(['provider_api','compatible_api','subscription_client','provider_documentation','none'])}).strict().optional(),
  capabilityTierMappings:z.record(CapabilityTierSchema,AgentModelSchema).optional(),
  modelReasoningEfforts:z.record(z.array(ReasoningEffortSchema).max(8)).optional(),
  verifiedConfigurations:z.array(VerifiedConfigurationSchema).max(1000).optional(),
  providerStatus:ProviderStatusSchema.optional(),
  tierVerifications:z.record(CapabilityTierSchema,TierVerificationSchema).optional(),
  tierTests:z.record(CapabilityTierSchema,TierTestSchema).optional(),
  tierErrors:z.record(CapabilityTierSchema,z.string().max(160)).optional()}).passthrough();
export const CapabilityTierStateSchema=z.object({state:z.enum(['unverified','verifying','ready','upgrade_available','unavailable']),
  currentModel:AgentModelSchema.nullable(),candidateModel:AgentModelSchema.nullable(),verifiedAt:z.string().datetime({offset:true}).nullable(),
  errorCode:z.string().nullable()}).strict();
export const CapabilityTierStatesSchema=z.object({efficient:CapabilityTierStateSchema,balanced:CapabilityTierStateSchema,
  maximum:CapabilityTierStateSchema}).strict();
export const AgentConnectionSchema=z.object({id:z.string().uuid(),name:z.string(),provider:AgentProviderSchema,
  accessType:z.enum(['api','subscription']),endpoint:z.string().nullable(),enabled:z.boolean(),
  health:z.enum(['untested','ready','waiting','error']),capabilities:AgentConnectionCapabilitiesSchema,
  authenticationState:z.enum(['connected','not_connected','disconnected']),credentialFingerprintSuffix:z.string().nullable(),
  assignedRoutes:z.array(z.string()),capabilityTiers:CapabilityTierStatesSchema,
  activity:AccountActivitySchema,providerStatus:ProviderStatusSchema,
  lastErrorCode:z.string().nullable(),lastCheckedAt:z.string().datetime({offset:true}).nullable()}).strict();
export const ProcessingSettingsSchema=z.object({revision:z.number().int().positive(),sourceDefaults:SourceDefaultsSchema,
  assignments:ProcessingSettingsInputSchema.shape.assignments,connections:z.array(AgentConnectionSchema),
  activity:AccountActivitySchema,
  health:z.object({paused:z.boolean(),backupCompletedAt:z.string().datetime({offset:true}).nullable(),backupFresh:z.boolean(),
    pendingDeliveries:z.number().int(),waitingDeliveries:z.number().int(),activeCalls:z.number().int()}).strict()}).strict();
export const AgentConnectionInputSchema=z.object({accountEmail:z.string().trim().email().max(254).optional(),name:z.string().trim().min(1).max(120),provider:AgentProviderSchema,
  accessType:z.enum(['api','subscription']),endpoint:z.string().url().max(1000).optional(),
  apiKey:z.string().min(1).max(16384).optional()}).strict().superRefine((value,ctx)=>{
  if(value.accessType==='api'&&value.apiKey&&!value.accountEmail)ctx.addIssue({code:'custom',path:['accountEmail'],message:'Account email is required with an API key.'});
  if(value.accessType==='subscription'&&!['openai','anthropic','google'].includes(value.provider))ctx.addIssue({code:'custom',message:'This provider uses API access.'});
  if(value.accessType==='subscription'&&value.accountEmail)ctx.addIssue({code:'custom',path:['accountEmail'],message:'Subscription identity comes from the provider.'});
  if(value.provider==='compatible'&&(value.accessType!=='api'||!value.endpoint))
    ctx.addIssue({code:'custom',message:'Compatible connections require an API endpoint.'});
  if(value.accessType==='api'&&value.provider!=='compatible'&&!value.apiKey)ctx.addIssue({code:'custom',message:'An API credential is required.'});
  if(value.accessType==='subscription'&&(value.apiKey||value.endpoint))
    ctx.addIssue({code:'custom',message:'Subscriptions use the provider login flow.'});
});
export type AgentAssignment=z.infer<typeof AgentAssignmentSchema>;
export type ProcessingSettings=z.infer<typeof ProcessingSettingsSchema>;

type Provider=z.infer<typeof AgentProviderSchema>;
type Capabilities=z.infer<typeof AgentConnectionCapabilitiesSchema>;
type TierState=z.infer<typeof CapabilityTierStateSchema>;

const DEFAULT_MODELS:Partial<Record<Exclude<Provider,'compatible'>,Record<CapabilityTier,string>>>={
  openai:{efficient:'gpt-6-luna',balanced:'gpt-6.1-sol',maximum:'gpt-6-astra'},
  anthropic:{efficient:'claude-haiku-4-5',balanced:'claude-sonnet-4-5',maximum:'claude-fable-4-5'},
  google:{efficient:'gemini-2.5-flash-lite',balanced:'gemini-2.5-flash',maximum:'gemini-2.5-pro'}
};

export function inferCapabilityTier(provider:Provider,model:string,mappings:Partial<Record<CapabilityTier,string>>={}):CapabilityTier|undefined{
  if(provider==='compatible')return CAPABILITY_TIERS.find(tier=>mappings[tier]===model);
  if(!['openai','anthropic','google'].includes(provider))return undefined;
  const value=model.toLowerCase();
  if(provider==='openai')return value.includes('luna')?'efficient':value.includes('sol')?'balanced':value.includes('astra')?'maximum':undefined;
  if(provider==='anthropic')return value.includes('haiku')?'efficient':value.includes('sonnet')?'balanced':
    value.includes('fable')||value.includes('opus')?'maximum':undefined;
  if(value.includes('flash-lite')||value.includes('flash_lite'))return 'efficient';
  if(value.includes('flash'))return 'balanced';
  return value.includes('pro')?'maximum':undefined;
}

function newest(models:string[]):string|undefined{
  return [...models].sort((left,right)=>right.localeCompare(left,'en',{numeric:true,sensitivity:'base'}))[0];
}

export function recommendedCapabilityModel(provider:Provider,tier:CapabilityTier,capabilities:Capabilities):string|undefined{
  if(provider==='compatible')return capabilities.capabilityTierMappings?.[tier];
  const catalog=capabilities.modelCatalog?.models??capabilities.models??[];
  const matches=catalog.filter(model=>inferCapabilityTier(provider,model,capabilities.capabilityTierMappings)===tier);
  if(provider==='anthropic'&&tier==='maximum')return newest(matches.filter(model=>model.toLowerCase().includes('fable')))??
    newest(matches.filter(model=>model.toLowerCase().includes('opus')))??DEFAULT_MODELS.anthropic!.maximum;
  return newest(matches)??DEFAULT_MODELS[provider]?.[tier];
}

export function reasoningEffortsForModel(provider:Provider,model:string,capabilities:Capabilities):ReasoningEffort[]{
  const configured=capabilities.modelCatalog?.entries?.find(item=>item.model===model)?.reasoningEfforts??
    capabilities.modelReasoningEfforts?.[model];
  const verified=(capabilities.verifiedConfigurations??[]).filter(item=>item.model===model)
    .map(item=>item.reasoningEffort??'model_default');
  return [...new Set<ReasoningEffort>(['model_default',...(configured??verified)])];
}

export function capabilityTierStates(provider:Provider,capabilities:Capabilities,assignedModels:string[]=[]):Record<CapabilityTier,TierState>{
  return Object.fromEntries(CAPABILITY_TIERS.map(tier=>{
    const verification=capabilities.tierVerifications?.[tier];
    const tested=(capabilities.testedModels??[]).filter(model=>inferCapabilityTier(provider,model,capabilities.capabilityTierMappings)===tier);
    const assigned=assignedModels.filter(model=>inferCapabilityTier(provider,model,capabilities.capabilityTierMappings)===tier);
    const currentModel=verification?.model??newest(tested)??assigned[0]??null;
    const candidateModel=recommendedCapabilityModel(provider,tier,capabilities)??currentModel;
    const test=capabilities.tierTests?.[tier];
    let state:TierState['state']=candidateModel?'unverified':'unavailable';
    if(test)state='verifying';
    else if(verification||tested.length)state=currentModel&&candidateModel&&currentModel!==candidateModel?'upgrade_available':'ready';
    return [tier,{state,currentModel,candidateModel:candidateModel??null,verifiedAt:verification?.verifiedAt??null,
      errorCode:capabilities.tierErrors?.[tier]??null}];
  })) as Record<CapabilityTier,TierState>;
}

export const FactCitationSchema=z.object({sourceDocumentId:z.string().uuid(),pageId:z.string().uuid(),pageNumber:z.number().int(),sourceText:z.string().max(16000),
  imageUrl:z.string().nullable(),locator:z.record(z.unknown()),evidenceSha256:z.string().regex(/^[a-f0-9]{64}$/u)}).strict();
export const FactApprovalSchema=z.object({id:z.string().uuid(),actorUserId:z.string().uuid(),documentId:z.string().uuid(),
  factSha256:z.string().regex(/^[a-f0-9]{64}$/u),evidenceSha256:z.string().regex(/^[a-f0-9]{64}$/u),
  kind:z.enum(['fact_decision','topo_export'])}).strict();
export const ReviewFactSchema=z.object({key:z.string(),field:z.string(),value:FactValueSchema,
  factSha256:z.string().regex(/^[a-f0-9]{64}$/u),citation:FactCitationSchema,
  decision:z.enum(['pending','approved','rejected','corrected']),reviewerUserId:z.string().uuid().nullable(),
  approval:FactApprovalSchema.nullable(),removed:z.boolean().default(false),verificationNote:z.string().nullable().default(null),
  previousValue:z.unknown().optional(),uncertain:z.boolean(),ready:z.boolean()}).strict();
export const ReviewSubjectSchema=z.object({key:z.string(),kind:z.string(),name:z.string(),section:z.string(),
  facts:z.array(ReviewFactSchema),ready:z.boolean(),waitingReason:z.string().nullable()}).strict();
export const FactWorkspaceSchema=z.object({sourceId:z.string().uuid(),documentId:z.string().uuid().nullable(),
  runId:z.string().uuid().nullable(),displayName:z.string(),status:z.enum(['ready_for_review','processing','approved']),
  activity:z.string(),processing:z.boolean(),pendingFacts:z.number().int(),nextCheckAt:z.string().datetime({offset:true}).nullable(),
  subjects:z.array(ReviewSubjectSchema),pages:z.array(z.object({id:z.string().uuid(),pageNumber:z.number().int(),
    text:z.string(),imageUrl:z.string().nullable(),sourceUrl:z.string().nullable()}).strict()),
  versions:z.array(z.object({documentId:z.string().uuid(),capturedAt:z.string().datetime({offset:true}),current:z.boolean(),
    approvedFacts:z.number().int()}).strict()),
  deliveries:z.array(z.object({id:z.string().uuid(),state:z.string(),errorCode:z.string().nullable(),receipt:z.unknown().nullable()}).strict())}).strict();
export const FactDecisionInputSchema=z.object({requestId:z.string().uuid(),runId:z.string().uuid(),
  decisions:z.array(z.object({subjectKey:z.string().min(1).max(200),field:z.string().min(1).max(160),
    factSha256:z.string().regex(/^[a-f0-9]{64}$/u),evidenceSha256:z.string().regex(/^[a-f0-9]{64}$/u),
    decision:z.enum(['approved','rejected','corrected']),value:FactValueSchema.optional(),note:z.string().max(4000).default('')}).strict()).min(1).max(500)}).strict();
export const SourceOverviewSchema=z.object({items:z.array(z.object({sourceId:z.string().uuid(),documentId:z.string().uuid().nullable(),
  displayName:z.string(),sourceKind:z.enum(['file','web']),sourceUrl:z.string().nullable(),
  status:z.enum(['ready_for_review','processing','approved']),activity:z.string(),pendingFacts:z.number().int(),
  processing:z.boolean(),nextCheckAt:z.string().datetime({offset:true}).nullable(),lastApprovedAt:z.string().datetime({offset:true}).nullable()}).strict()),
  total:z.number().int(),pollAfterMs:z.number().int()}).strict();
export type FactWorkspace=z.infer<typeof FactWorkspaceSchema>;
export type SourceFactSubject=z.infer<typeof ReviewSubjectSchema>;
export type ReviewFact=z.infer<typeof ReviewFactSchema>;

// Immutable source facts enter RockDB intake; canonical curation remains there.
export const ApprovedFactsEnvelopeSchema=z.object({schemaVersion:z.literal(1),contract:z.literal('rockingest.approved-facts.v1'),
  sourceSystem:z.literal('CLIMBING_INGEST'),sourceId:z.string().uuid(),sourceDocumentId:z.string().uuid(),
  ingestionRunId:z.string().uuid(),sourceSha256:z.string().regex(/^[a-f0-9]{64}$/u),
  idempotencyKey:z.string().uuid(),submittedByUserId:z.string().uuid(),
  facts:z.array(z.object({subjectKey:z.string(),subjectKind:z.string(),field:z.string(),value:FactValueSchema,removed:z.boolean(),
    uncertain:z.boolean(),verificationNote:z.string().nullable(),
    factSha256:z.string().regex(/^[a-f0-9]{64}$/u),citation:FactCitationSchema,
    approval:FactApprovalSchema}).strict()).min(1).max(500)}).strict();
export type ApprovedFactsEnvelope=z.infer<typeof ApprovedFactsEnvelopeSchema>;
