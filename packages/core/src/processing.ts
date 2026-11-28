import {z} from 'zod';
import {NativeSettingsSchema} from './nativeReasoning.js';
import {SourceCategorySchema} from './sourceCategories.js';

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
export const SourceDefaultsSchema=z.object({checkIntervalMinutes:z.number().int().min(5).max(525600),
  scope:z.enum(['website','section','page'])}).strict();
const ProviderEffortSchema=z.string().regex(/^[A-Za-z0-9_.-]{1,80}$/u);
export const AgentCatalogEntrySchema=z.object({model:AgentModelSchema,displayName:z.string().min(1).max(200),
  reasoningEfforts:z.array(ProviderEffortSchema).max(40).optional(),defaultReasoningEffort:ProviderEffortSchema.optional(),
  inputModalities:z.array(z.enum(['text','image','audio','video'])).max(4).optional(),
  contextWindow:z.number().int().positive().optional(),outputLimit:z.number().int().positive().optional(),
  reasoningBudget:z.object({min:z.number().int(),max:z.number().int()}).optional(),
  structuredOutput:z.boolean().optional(),suggested:z.boolean().optional()}).strict();
const VerifiedConfigurationSchema=z.object({model:AgentModelSchema,reasoningEffort:ProviderEffortSchema.optional(),
  reasoningSettings:NativeSettingsSchema.optional(),nativeContract:z.string().optional(),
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
  testedModels:z.array(AgentModelSchema).max(500).optional(),vision:z.boolean().optional(),structuredOutput:z.boolean().optional(),
  credentialFingerprintSuffix:z.string().regex(/^[a-f0-9]{8}$/u).optional(),archivedAt:z.string().datetime({offset:true}).optional(),
  modelCatalog:z.object({models:z.array(AgentModelSchema).max(500),entries:z.array(AgentCatalogEntrySchema).max(500).optional(),
    fetchedAt:z.string().datetime({offset:true}).nullable(),stale:z.boolean(),errorCode:z.string().max(160).nullable(),
    source:z.enum(['provider_api','compatible_api','subscription_client','provider_documentation','none'])}).strict().optional(),
  modelReasoningEfforts:z.record(z.array(ProviderEffortSchema).max(40)).optional(),
  verifiedConfigurations:z.array(VerifiedConfigurationSchema).max(1000).optional(),
  providerStatus:ProviderStatusSchema.optional()}).passthrough();
export const AgentConnectionSchema=z.object({id:z.string().uuid(),name:z.string(),provider:AgentProviderSchema,
  accessType:z.enum(['api','subscription']),endpoint:z.string().nullable(),enabled:z.boolean(),
  health:z.enum(['untested','ready','waiting','error']),capabilities:AgentConnectionCapabilitiesSchema,
  authenticationState:z.enum(['connected','not_connected','disconnected']),credentialFingerprintSuffix:z.string().nullable(),
  assignedRoutes:z.array(z.string()),
  activity:AccountActivitySchema,providerStatus:ProviderStatusSchema,
  lastErrorCode:z.string().nullable(),lastCheckedAt:z.string().datetime({offset:true}).nullable()}).strict();
export const ProcessingSettingsSchema=z.object({revision:z.number().int().positive(),sourceDefaults:SourceDefaultsSchema,
  connections:z.array(AgentConnectionSchema),
  activity:AccountActivitySchema,
  health:z.object({paused:z.boolean(),backupCompletedAt:z.string().datetime({offset:true}).nullable(),backupFresh:z.boolean(),
    pendingDeliveries:z.number().int(),waitingDeliveries:z.number().int(),activeCalls:z.number().int()}).strict()}).strict();
export const AgentConnectionInputSchema=z.object({accountEmail:z.string().trim().email().max(254).optional(),name:z.string().trim().min(1).max(120),provider:AgentProviderSchema,
  accessType:z.enum(['api','subscription']),endpoint:z.string().url().max(1000).optional(),
  apiKey:z.string().min(1).max(16384).optional()}).strict().superRefine((value,ctx)=>{
  if(value.accessType==='api'&&value.apiKey&&!value.accountEmail)ctx.addIssue({code:'custom',path:['accountEmail'],message:'Account email is required with an API key.'});
  if(value.accessType==='subscription'&&!['openai','anthropic','google','xai'].includes(value.provider))ctx.addIssue({code:'custom',message:'This provider uses API access.'});
  if(value.accessType==='subscription'&&value.accountEmail)ctx.addIssue({code:'custom',path:['accountEmail'],message:'Subscription identity comes from the provider.'});
  if(value.provider==='compatible'&&(value.accessType!=='api'||!value.endpoint))
    ctx.addIssue({code:'custom',message:'Compatible connections require an API endpoint.'});
  if(value.accessType==='api'&&value.provider!=='compatible'&&!value.apiKey)ctx.addIssue({code:'custom',message:'An API credential is required.'});
  if(value.accessType==='subscription'&&(value.apiKey||value.endpoint))
    ctx.addIssue({code:'custom',message:'Subscriptions use the provider login flow.'});
});
export type ProcessingSettings=z.infer<typeof ProcessingSettingsSchema>;

export const FactCitationSchema=z.object({sourceDocumentId:z.string().uuid(),pageId:z.string().uuid(),pageNumber:z.number().int(),sourceText:z.string().max(16000),
  imageUrl:z.string().nullable(),locator:z.record(z.unknown()),evidenceSha256:z.string().regex(/^[a-f0-9]{64}$/u)}).strict();
export const FactApprovalSchema=z.object({id:z.string().uuid(),actorUserId:z.string().uuid(),documentId:z.string().uuid(),
  factSha256:z.string().regex(/^[a-f0-9]{64}$/u),evidenceSha256:z.string().regex(/^[a-f0-9]{64}$/u),
  kind:z.enum(['fact_decision','topo_export'])}).strict();
const SystemFactApprovalSchema=FactApprovalSchema.omit({actorUserId:true}).extend({
  actorPrincipalId:z.string().uuid(),kind:z.literal('system_derivation')}).strict();
export const ReviewFactSchema=z.object({key:z.string(),field:z.string(),value:FactValueSchema,
  factSha256:z.string().regex(/^[a-f0-9]{64}$/u),citation:FactCitationSchema,
  supportingCitations:z.array(FactCitationSchema).max(500).optional(),
  reviewPageIds:z.array(z.string().uuid()).optional(),
  evidencePageIds:z.array(z.string().uuid()).optional(),
  // Client-side only: other extractions of this exact fact that one decision also covers.
  repeatedFactKeys:z.array(z.string()).optional(),repeatedPageIds:z.array(z.string()).optional(),
  alternatives:z.array(z.object({value:FactValueSchema,citation:FactCitationSchema}).strict()).max(100).optional(),
  decision:z.enum(['pending','approved','rejected','corrected']),automatic:z.boolean().optional(),reviewerUserId:z.string().uuid().nullable(),
  approval:z.union([FactApprovalSchema,SystemFactApprovalSchema]).nullable(),removed:z.boolean().default(false),verificationNote:z.string().nullable().default(null),
  sourceLocations:z.array(z.object({pageId:z.string().uuid(),pageNumber:z.number().int(),
    boxes:z.array(z.object({x:z.number(),y:z.number(),width:z.number(),height:z.number()}).strict()),
    order:z.array(z.number()).max(4),role:z.enum(['main','support','context']).optional(),approximate:z.literal(true).optional()}).strict()).optional(),
  repairId:z.string().uuid().optional(),
  deliverySummary:z.object({revision:z.number().int().positive(),visibility:z.enum(['PRIVATE','MEMBERS','PUBLIC'])}).strict().optional(),
  delivery:z.object({schemaVersion:z.literal(2),revisionId:z.string().uuid(),revision:z.number().int().positive(),
    previousRevisionId:z.string().uuid().nullable(),sourceSubjectId:z.string(),observationId:z.string(),
    visibility:z.enum(['PRIVATE','MEMBERS','PUBLIC'])}).strict().optional(),
  previousValue:z.unknown().optional(),uncertain:z.boolean(),ready:z.boolean()}).strict();
export const ReviewSubjectSchema=z.object({key:z.string(),kind:z.string(),name:z.string(),section:z.string(),
  sourceSubjectId:z.string().optional(),
  groupKey:z.string().optional(),placeKey:z.string().optional(),parentKey:z.string().nullable().optional(),sourceLabel:z.string().optional(),
  rowNumber:z.number().int().positive().optional(),
  facts:z.array(ReviewFactSchema),ready:z.boolean(),waitingReason:z.string().nullable()}).strict();
export const PagePresentationSchema=z.object({version:z.literal('review-page-presentation-v1'),
  rotation:z.union([z.literal(0),z.literal(90),z.literal(180),z.literal(270)]).nullable(),
  textHeight:z.number().positive().finite().nullable(),
  regions:z.array(z.object({box:z.object({x:z.number().min(0).max(1),y:z.number().min(0).max(1),width:z.number().positive().max(1),height:z.number().positive().max(1)}).strict(),
    rotation:z.union([z.literal(0),z.literal(90),z.literal(180),z.literal(270)]),textHeight:z.number().positive().finite()}).strict()).max(1024)
}).strict();
export const ReviewDocumentSchema=z.object({schemaVersion:z.literal(1),sourceVersionId:z.string().uuid(),language:z.string().nullable(),
  editions:z.array(z.object({language:z.string(),documentId:z.string().uuid().nullable(),revision:z.string().nullable(),
    constructed:z.boolean(),pages:z.number().int().nonnegative().nullable(),readyPages:z.number().int().nonnegative()}).strict()),
  document:z.object({id:z.string().uuid(),revision:z.string(),constructed:z.boolean(),coverage:z.record(z.unknown()),
    outline:z.array(z.object({path:z.array(z.string()),role:z.string(),blocks:z.array(z.string().uuid())}).strict()),
    pages:z.array(z.object({id:z.string().uuid(),ordinal:z.number().int().positive(),title:z.string(),path:z.array(z.string()),
      role:z.string(),sourceBlocks:z.array(z.string().uuid()),imageUrl:z.string()}).strict())}).strict().nullable()
}).strict();
export type ReviewDocument=z.infer<typeof ReviewDocumentSchema>;
export const TopoGeometrySchema=z.object({type:z.enum(['point','box','polyline','polygon']),
  points:z.array(z.object({x:z.number().finite().min(0).max(1),y:z.number().finite().min(0).max(1)}).strict()).min(1).max(500)}).strict()
  .refine(shape=>shape.type==='point'?shape.points.length===1:shape.type==='box'?shape.points.length===2:
    shape.points.length>=(shape.type==='polygon'?3:2),'Geometry needs the points required by its shape.');
const ParserAssessmentCountsSchema=z.object({assessed:z.number().int().nonnegative(),unchanged:z.number().int().nonnegative(),
  corrected:z.number().int().nonnegative(),rejected:z.number().int().nonnegative(),missed:z.number().int().nonnegative(),
  unresolved:z.number().int().nonnegative()}).strict();
const ParserVersionProgressSchema=ParserAssessmentCountsSchema.extend({parser_version:z.string(),parser_code_sha256:z.string(),
  extractions:z.number().int().nonnegative()});
const ParserImprovementProgressSchema=z.object({enabled:z.boolean(),
  versions:z.array(ParserVersionProgressSchema.extend({candidates:z.number().int().nonnegative()})),
  jobs:z.record(z.number().int().nonnegative()),
  activeRelease:z.object({parser_version:z.string(),commit_sha:z.string(),image_id:z.string(),
    activated_at:z.string().datetime({offset:true})}).strict().nullable(),
  components:z.array(ParserVersionProgressSchema.extend({component:z.string(),measurement_mode:z.string(),
    observations:z.number().int().nonnegative(),deterministic_seconds:z.number().nonnegative()})),
  visualRuns:z.record(z.number().int().nonnegative()),componentObservations:z.record(z.number().int().nonnegative()),
  componentNativeCalls:z.array(z.object({component:z.string(),attempts:z.number().int().nonnegative(),seconds:z.number().nonnegative()}).strict()),
  scope:z.string()}).strict();
const InterpretationProgressV2Schema=z.object({schemaVersion:z.literal(2),
  throughput:z.object({windows:z.array(z.object({minutes:z.number().int(),
    extraction:z.object({completed:z.number().int(),reopened:z.number().int(),net:z.number().int(),pagesPerHour:z.number()}).strict(),
    verification:z.object({completed:z.number().int(),reopened:z.number().int(),net:z.number().int(),pagesPerHour:z.number()}).strict()}).strict()),
    activeSeconds60:z.record(z.number().nonnegative()),queuedUnits:z.number().int().nonnegative(),oldestQueuedSeconds:z.number().nonnegative(),
    waitReason:z.string().nullable(),workersAvailable:z.number().int().nonnegative(),meanQueueSeconds60:z.number().nonnegative(),maximumQueueSeconds60:z.number().nonnegative()}).strict().optional(),
  units:z.object({total:z.number().int().nonnegative(),started:z.number().int().nonnegative(),complete:z.number().int().nonnegative()}).strict(),
  findings:z.object({open:z.number().int().nonnegative(),resolved:z.number().int().nonnegative()}).strict(),
  independentReviews:z.number().int().nonnegative(),corrections:z.number().int().nonnegative(),
  providerCalls:z.object({paid:z.number().int().nonnegative(),reused:z.number().int().nonnegative(),invalidFormat:z.number().int().nonnegative()}).strict(),
  firstPass:z.object({total:z.number().int().nonnegative(),accepted:z.number().int().nonnegative()}).strict(),
  activeSeconds:z.number().int().nonnegative(),readyFeatures:z.number().int().nonnegative(),
  referenceImages:z.number().int().nonnegative().default(0)}).strict();
const InterpretationStageSchema=z.object({required:z.number().int().nonnegative(),verified:z.number().int().nonnegative(),
  // Finished automatically without every check accepted; facts carry the open findings.
  settled:z.number().int().nonnegative().default(0),
  outstanding:z.number().int().nonnegative(),blocked:z.number().int().nonnegative(),sourceConflicts:z.number().int().nonnegative(),
  superseded:z.number().int().nonnegative(),startedAt:z.string().nullable(),lastProgressAt:z.string().nullable()}).strict();
export const InterpretationProgressSchema=z.discriminatedUnion('schemaVersion',[
  InterpretationProgressV2Schema,
  InterpretationProgressV2Schema.extend({schemaVersion:z.literal(3),
    parserImprovement:ParserImprovementProgressSchema.optional(),
    stages:z.object({interpretation:InterpretationStageSchema,reconciliation:InterpretationStageSchema}).strict(),
    completion:z.object({complete:z.boolean(),discoveryClosed:z.boolean(),outstandingWork:z.number().int().nonnegative(),
      receipt:z.string().nullable(),completedAt:z.string().nullable()}).strict(),
    semanticProgress:z.object({lastAdvancedAt:z.string().nullable(),newlyVerified60:z.number().int().nonnegative(),
      regressions60:z.number().int().nonnegative(),resolvedFindings60:z.number().int().nonnegative()}).strict(),
    providerProgress:z.object({lastSuccessAt:z.string().nullable(),lastFailureAt:z.string().nullable(),running:z.number().int().nonnegative(),
      succeeded60:z.number().int().nonnegative(),failed60:z.number().int().nonnegative(),errors60:z.record(z.number().int().nonnegative())}).strict(),
    waitReason:z.string().nullable(),wallSeconds:z.number().int().nonnegative()}).strict()
]);
export const InterpretationTopoFeatureSchema=z.object({id:z.string().uuid(),key:z.string(),
  kind:z.enum(['route_line','map_marker','access_path','boundary','symbol','legend','annotation','topo_reference']),label:z.string(),
  imageSha256:z.string(),geometry:TopoGeometrySchema,subjectKeys:z.array(z.string()),featureKeys:z.array(z.string()),
  citation:FactCitationSchema}).strict();
export const FactWorkspaceSchema=z.object({sourceId:z.string().uuid(),documentId:z.string().uuid().nullable(),
  factVisibility:z.literal('PUBLIC').optional(),autoPublish:z.boolean().optional(),
  // On: people review climb import proposals, and facts are read-only evidence.
  proposalReview:z.boolean().optional(),
  // How much waits for a person (engine operation_modes): every climb, only readings the checks
  // could not settle, or nothing. Sent only to clients that ask for it (modes=1).
  operationMode:z.enum(['review_all','review_doubts','automatic']).optional(),
  // A summary omits highlight locations; the reviewed page loads them as FactEvidenceDetail.
  scope:z.literal('summary').optional(),
  interpretation:z.object({progress:InterpretationProgressSchema,features:z.array(InterpretationTopoFeatureSchema)}).strict().optional(),
  guidebook:ReviewDocumentSchema.optional(),
  runId:z.string().uuid().nullable(),displayName:z.string(),status:z.enum(['ready_for_review','processing','approved']),
  activity:z.string(),processing:z.boolean(),pendingFacts:z.number().int(),nextCheckAt:z.string().datetime({offset:true}).nullable(),
  reviewRevision:z.string().optional(),columns:z.array(z.object({letter:z.string(),field:z.string(),label:z.string().optional()}).strict()).optional(),
  reviewGroups:z.array(z.object({key:z.string(),title:z.string(),pageIds:z.array(z.string().uuid()),order:z.number().int()}).strict()).optional(),
  context:z.array(z.object({key:z.string(),groupKey:z.string(),kind:z.enum(['description','history','narrative']),
    heading:z.string(),text:z.string(),citation:FactCitationSchema,verified:z.boolean()}).strict()).optional(),
  feedback:z.array(z.object({id:z.string().uuid(),prompt:z.string(),state:z.string(),summary:z.string().nullable(),
    createdAt:z.string(),targetKeys:z.array(z.string())}).strict()).optional(),
  subjects:z.array(ReviewSubjectSchema),pages:z.array(z.object({id:z.string().uuid(),pageNumber:z.number().int(),
    title:z.string().optional(),language:z.string().optional(),role:z.string().optional(),reviewOrder:z.number().int().optional(),
    width:z.number().nullable().optional(),height:z.number().nullable().optional(),textHeight:z.number().nullable().optional(),
    presentation:PagePresentationSchema.nullable().optional(),
    interpretation:z.object({state:z.enum(['pending','processing','verifying','repairing','waiting','complete']),
      pendingUnits:z.number().int().nonnegative(),issueCount:z.number().int().nonnegative(),
      retryAt:z.string().datetime({offset:true}).nullable()}).strict().optional(),
    text:z.string(),imageUrl:z.string().nullable(),sourceUrl:z.string().nullable()}).strict()),
  versions:z.array(z.object({documentId:z.string().uuid(),capturedAt:z.string().datetime({offset:true}),current:z.boolean(),
    approvedFacts:z.number().int()}).strict()),
  climbs:z.object({inventoryEntries:z.number().int().nonnegative().optional(),imported:z.number().int().nonnegative().nullable(),complete:z.number().int().nonnegative().nullable(),
    incomplete:z.number().int().nonnegative().nullable(),pendingAssembly:z.number().int().nonnegative(),failedAssembly:z.number().int().nonnegative(),
    pendingDelivery:z.number().int().nonnegative(),failedDelivery:z.number().int().nonnegative(),reconciledAt:z.string().nullable(),
    awaitingReview:z.number().int().nonnegative().optional(),
    issues:z.array(z.object({climbId:z.string(),name:z.string(),state:z.enum(['pending','failed']),reasons:z.array(z.string())}).strict()).max(25),
    findings:z.array(z.object({climbId:z.string(),recordId:z.string().uuid(),name:z.string(),
      code:z.enum(['rock_printed_label_conflict','rock_printed_label_invalid']),labels:z.array(z.string()).max(100)}).strict()).max(25).optional()}).strict().optional(),
  deliveries:z.array(z.object({id:z.string().uuid(),state:z.string(),errorCode:z.string().nullable(),receipt:z.unknown().nullable()}).strict())}).strict();
export const FactEvidenceDetailSchema=z.object({subjects:z.array(z.object({key:z.string(),
  facts:z.array(ReviewFactSchema.pick({key:true,citation:true,supportingCitations:true,sourceLocations:true}).strict())}).strict())}).strict();
export type FactEvidenceDetail=z.infer<typeof FactEvidenceDetailSchema>;
export const FactDecisionInputSchema=z.object({requestId:z.string().uuid(),runId:z.string().uuid(),
  feedback:z.object({prompt:z.string().max(4000).default(''),reviewRevision:z.string().min(1),
    mentions:z.array(z.string().regex(/^@[1-9][0-9]*[a-z]*$/u)).max(500).default([])}).strict().optional(),
  decisions:z.array(z.object({subjectKey:z.string().min(1).max(200),field:z.string().min(1).max(160),
    factSha256:z.string().regex(/^[a-f0-9]{64}$/u),evidenceSha256:z.string().regex(/^[a-f0-9]{64}$/u),
    decision:z.enum(['approved','rejected','corrected']),value:FactValueSchema.optional(),note:z.string().max(4000).default('')}).strict()).min(1).max(500)}).strict();
export const SourceOverviewSchema=z.object({items:z.array(z.object({sourceId:z.string().uuid(),documentId:z.string().uuid().nullable(),
  displayName:z.string(),sourceKind:z.enum(['file','web']),sourceUrl:z.string().nullable(),
  parentSourceId:z.string().uuid().nullable().default(null),addedAt:z.string().nullable().default(null),originPageUrl:z.string().nullable().default(null),
  status:z.enum(['ready_for_review','processing','approved']),activity:z.string(),pendingFacts:z.number().int(),
  processing:z.boolean(),nextCheckAt:z.string().datetime({offset:true}).nullable(),lastApprovedAt:z.string().datetime({offset:true}).nullable()}).strict()),
  total:z.number().int(),pollAfterMs:z.number().int()}).strict();
const PageCountSchema=z.object({completed:z.number().int().nonnegative(),total:z.number().int().nonnegative().nullable()}).strict();
const ProcessingStageKeySchema=z.enum(['ocr','conversion','capture','extraction','verification','correction','parser_improvement']);
const ProcessingTimingSchema=z.object({startedAt:z.string().datetime({offset:true}).nullable(),
  elapsedSeconds:z.number().int().nonnegative().nullable(),activeSeconds:z.number().int().nonnegative().nullable(),
  activeCoverage:z.enum(['recorded','partial','unavailable'])}).strict();
export const ProcessingDetailsSchema=z.object({observedAt:z.string().datetime({offset:true}),
  stages:z.array(PageCountSchema.extend({key:ProcessingStageKeySchema,state:z.enum(['pending','running','complete','not_needed','unrecorded']),
    timing:ProcessingTimingSchema,unrecordedPages:z.number().int().nonnegative().optional()})),
  current:z.array(z.object({stage:ProcessingStageKeySchema,pageId:z.string().uuid().nullable(),pageNumber:z.number().int().nullable(),
    attempt:z.number().int().positive(),elapsedSeconds:z.number().int().nonnegative()}).strict()),
  verificationAttempts:z.number().int().nonnegative(),correctionAttempts:z.number().int().nonnegative(),
  reviewTiming:ProcessingTimingSchema,totalTiming:ProcessingTimingSchema,fullyProcessedPages:z.number().int().nonnegative()}).strict();
export const ProcessingHistorySchema=z.object({documentId:z.string().uuid(),total:z.number().int().nonnegative(),items:z.array(z.object({
  id:z.string(),stage:ProcessingStageKeySchema.or(z.literal('patch')),attempt:z.number().int().positive(),
  pageId:z.string().uuid().nullable(),pageNumber:z.number().int().nullable(),startedAt:z.string().datetime({offset:true}).nullable(),
  finishedAt:z.string().datetime({offset:true}).nullable(),elapsedSeconds:z.number().int().nonnegative().nullable(),
  activeSeconds:z.number().int().nonnegative().nullable(),
  outcome:z.enum(['deployed','replaced','rejected','accepted','failed','completed','in_progress','awaiting_worker']),
  issues:z.array(z.string()),model:z.string().nullable(),hasChanges:z.boolean(),summary:z.string().nullable(),commit:z.string().nullable()
}).strict())}).strict();
export const ProcessingChangesSchema=z.object({items:z.array(z.object({subject:z.string(),field:z.string(),before:z.unknown(),after:z.unknown()}).strict()),
  amendment:z.unknown().nullable(),available:z.boolean()}).strict();
export type ProcessingDetails=z.infer<typeof ProcessingDetailsSchema>;
export type ProcessingHistory=z.infer<typeof ProcessingHistorySchema>;
export type ProcessingChanges=z.infer<typeof ProcessingChangesSchema>;
export const ProcessingActivitySchema=z.object({schemaVersion:z.literal(1),observedAt:z.string().datetime({offset:true}),paused:z.boolean(),
  calls:z.array(z.object({id:z.string().uuid(),provider:z.string(),model:z.string(),task:z.string(),workKind:z.string().nullable(),
    sourceId:z.string().uuid().nullable(),sourceName:z.string().nullable(),startedAt:z.string().datetime({offset:true}),
    elapsedSeconds:z.number().int().nonnegative()}).strict())}).strict();
export type ProcessingActivity=z.infer<typeof ProcessingActivitySchema>;
export const SourceProgressSchema=z.object({
  interpretation:InterpretationProgressSchema.optional(),
  // Present while proposal review is on: climb import proposals awaiting a person.
  proposals:z.object({awaiting:z.number().int().nonnegative()}).strict().optional(),
  website:ReviewDocumentSchema.optional(),
  details:ProcessingDetailsSchema.optional(),
  workflow:z.object({runId:z.string().uuid(),state:z.enum(['active','suspended','completed','superseded']),
    discoveryClosed:z.boolean(),acceptedAt:z.string().datetime({offset:true}),startedAt:z.string().datetime({offset:true}),
    completedAt:z.string().datetime({offset:true}).nullable(),remainingTasks:z.number().int().nonnegative(),
    readyTasks:z.number().int().nonnegative(),runningTasks:z.number().int().nonnegative(),
    timing:z.object({originalRealSeconds:z.number().nonnegative(),runRealSeconds:z.number().nonnegative(),
      runActiveSeconds:z.number().nonnegative(),excludedSeconds:z.number().nonnegative()}).strict().optional(),
    interruptions:z.object({working:z.number().int().nonnegative(),defective:z.number().int().nonnegative(),
      external:z.number().int().nonnegative()}).strict()}).strict().optional(),
  capture:z.object({state:z.enum(['queued','capturing','preparing','complete','failed']),
    pages:z.number().int().nonnegative().nullable(),totalPages:z.number().int().nonnegative().nullable(),
    discoveredPages:z.number().int().nonnegative().nullable(),bytesReceived:z.number().nonnegative().nullable()}).strict(),
  extraction:PageCountSchema,verification:PageCountSchema,presentation:PageCountSchema,
  sourceImages:z.object({saved:z.number().int().nonnegative(),currentPage:z.number().int().positive().nullable(),
    savedOnCurrentPage:z.number().int().nonnegative(),lastSavedAt:z.string().datetime({offset:true}).nullable()}).strict().optional(),
  stageProgress:z.array(z.object({stage:z.string(),pageNumber:z.number().int().positive().nullable(),
    completedUnits:z.number().int().nonnegative(),totalUnits:z.number().int().positive().nullable(),
    updatedAt:z.string().datetime({offset:true}).nullable()}).strict()).optional(),
  admission:z.array(z.object({stage:z.string(),job:z.string(),reason:z.string(),queuedAt:z.string().datetime({offset:true}),starved:z.boolean(),
    retryAt:z.string().datetime({offset:true}).nullable().optional(),
    capacity:z.object({availableMiB:z.number().nonnegative(),requiredMiB:z.number().nonnegative(),workerMiB:z.number().nonnegative(),
      hostReserveMiB:z.number().nonnegative(),unusedActiveReservationMiB:z.number().nonnegative()}).strict().nullable()}).strict()).optional(),
  facts:z.object({ready:z.number().int().nonnegative(),awaitingVerification:z.number().int().nonnegative(),
    reviewed:z.number().int().nonnegative(),pagesWithReady:z.number().int().nonnegative().optional(),
    pagesReviewable:z.number().int().nonnegative().optional(),pagesReviewed:z.number().int().nonnegative().optional(),
    pagesAutomatic:z.number().int().nonnegative().optional(),reviewedByPerson:z.number().int().nonnegative().optional()}).strict(),
  automatedComplete:z.boolean(),activity:z.string(),lastProgressAt:z.string().datetime({offset:true}).nullable(),
  reviewReadyAt:z.string().datetime({offset:true}).nullable().optional(),
  followUp:z.object({delivery:z.object({pending:z.number().int().nonnegative(),failed:z.number().int().nonnegative(),
    errors:z.array(z.object({code:z.string(),count:z.number().int().positive()}).strict())}).strict(),
    work:z.array(z.object({kind:z.enum(['map','access','topo','recheck']),pending:z.number().int().positive(),
      pages:z.number().int().nonnegative(),failed:z.number().int().nonnegative()}).strict())}).strict().optional(),
  linkedSources:z.object({total:z.number().int().nonnegative(),complete:z.number().int().nonnegative()}).strict().default({total:0,complete:0}),
  remaining:z.array(z.object({stage:z.string(),count:z.number().int().positive()}).strict()),
  issues:z.array(z.object({kind:z.enum(['defect','external','wait','paused']),stage:z.string(),code:z.string(),
    message:z.string(),count:z.number().int().positive(),retryAt:z.string().datetime({offset:true}).nullable(),
    // The places a repeated validation error holds (engine 19b, views: repeated_validation_errors), for an operator.
    entities:z.array(z.string()).optional(),
    // A capture settled on this answer (16k sources.capture_blocked): when, its probe interval, and an archive's numbers.
    settled:z.object({at:z.string().datetime({offset:true}),probeSeconds:z.number().int().nonnegative(),
      details:z.object({entries:z.number().int().nonnegative(),bytes:z.number().int().nonnegative(),archiveBytes:z.number().int().nonnegative(),
        limits:z.object({entries:z.number().int().nonnegative(),bytes:z.number().int().nonnegative(),entry:z.number().int().nonnegative()}).partial().strict(),
        upload:z.boolean(),entry:z.string(),entryBytes:z.number().int().nonnegative(),entryPacked:z.number().int().nonnegative(),
        ratio:z.number().nonnegative(),exitCode:z.number().int(),reason:z.string(),memoryLimitBytes:z.number().int().nonnegative()}).partial().strict()
    }).strict().optional()}).strict()),
  // What the source gave, as climbs (opt-in climbDetails, 2026-11-21): the source's climb inventory entries, the climbs
  // RockSuite holds from it (null until the owner reconciles), climbs still on their way and why, by reason code.
  climbs:z.object({listed:z.number().int().nonnegative(),imported:z.number().int().nonnegative().nullable(),
    complete:z.number().int().nonnegative().nullable(),open:z.number().int().nonnegative(),delivering:z.number().int().nonnegative(),
    failed:z.number().int().nonnegative(),awaitingReview:z.number().int().nonnegative(),
    reasons:z.array(z.object({code:z.string().min(1).max(80),count:z.number().int().positive()}).strict()).max(24)}).strict().optional()
}).strict();
// Keep the strict V1 projection available to already-loaded clients.
export const SourceOverviewV2Schema=SourceOverviewSchema.extend({
  schemaVersion:z.literal(2),observedAt:z.string().datetime({offset:true}),
  operationMode:z.enum(['review_all','review_doubts','automatic']).optional(),
  host:z.object({state:z.enum(['idle','busy','paused','unknown']),observedAt:z.string().datetime({offset:true}).nullable()}).strict(),
  items:z.array(SourceOverviewSchema.shape.items.element.extend({progress:SourceProgressSchema,categoryIds:z.array(z.string().uuid()).optional()})),
  categories:z.array(SourceCategorySchema).optional(),categoryCounts:z.record(z.number().int().nonnegative()).optional(),
  // Present when one section is asked for: sources per section, and rows still being built.
  sections:z.object({processing:z.number().int().nonnegative(),ready_for_review:z.number().int().nonnegative(),
    reviewed:z.number().int().nonnegative(),pending:z.number().int().nonnegative()}).strict().optional(),
}).strict();
export type SourceProgress=z.infer<typeof SourceProgressSchema>;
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

const ReaderRevisionSchema = z.object({
  available: z.boolean(), revision: z.number().int().nullable(), through: z.string(),
});
export const SourceClimbLedgerSchema = z.object({
  versionId: z.string().uuid(), sourceSha256: z.string().nullable(), sectorId: z.string().uuid().nullable(),
  sectors: z.array(z.object({id:z.string().uuid(),name:z.string().nullable(),entries:z.number().int(),inventorySha256:z.string()})),
  offset: z.number().int(), limit: z.number().int(), unresolvedReadings: z.number().int(), unmatchedEntries: z.number().int(),
  entries: z.array(z.object({
    id:z.string(),kind:z.string(),name:z.string().nullable(),label:z.string().nullable(),
    verificationId:z.string().uuid(),verifiedNativeBinding:z.string().uuid().nullable(),canonicalId:z.string().nullable(),ownerRevision:z.number().int().nullable(),
    evidence:z.array(z.object({pageNumber:z.number().int(),pageId:z.string().uuid().nullable(),sha256:z.string().nullable(),quote:z.string()})),
    readings:z.array(z.object({subjectId:z.string().uuid(),disposition:z.string(),facts:z.string(),reason:z.string()})),
    recovery:z.object({state:z.string(),rootId:z.string().uuid().optional(),anchorId:z.string().optional(),
      workId:z.string().uuid().optional(),citationMatch:z.literal('name_in_reciprocal_article').optional()}).nullable(),
    workState:z.string().nullable(),blockers:z.array(z.string()),requirements:z.array(z.string()),complete:z.boolean().nullable(),
    receipt:z.object({id:z.string().uuid().nullable(),revision:z.number().int(),revisionId:z.string().uuid().nullable(),
      digest:z.string(),contract:z.string().nullable()}).nullable(),
    applications:z.record(ReaderRevisionSchema),
    visuals:z.array(z.object({key:z.string(),kind:z.enum(['image','map']),originals:z.array(z.string()),
      basisSha256:z.string().nullable(),evidenceSha256:z.string().nullable(),status:z.enum(['pending','passed','discrepancy'])})),
  })),
});
export type SourceClimbLedger = z.infer<typeof SourceClimbLedgerSchema>;
