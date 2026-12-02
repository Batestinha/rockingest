import {z} from 'zod';
import {AdaptiveTaskPolicySchema,NativeSettingsSchema,SourceCategorySchema,SourceDefaultsInputSchema,TaskNameSchema} from '@topomare/rockingest-core';
import {TopomareBrowserError} from './topomareBrowser.js';
export {RockdevIngestionAuthority,rockdevContext,type RockdevAccess} from './rockdevBrowser.js';

export const rockdevModulePrefix = '/api/rockdev/ingestion/v1';
const count = z.number().int().nonnegative();
const list = z.object({total:count, operationMode:z.enum(['automatic','review_all','review_doubts']), items:z.array(z.object({
  sourceId:z.string().uuid(), documentId:z.string().uuid().nullable(), displayName:z.string(), sourceKind:z.enum(['file','web']),
  parentSourceId:z.string().uuid().nullable().optional(),categoryIds:z.array(z.string().uuid()).optional(),
  processing:z.boolean(), progress:z.object({climbs:z.object({listed:count,imported:count.nullable(),awaitingReview:count,failed:count,
    open:count.optional(),delivering:count.optional()}).optional()})
})),pollAfterMs:count,categories:z.array(SourceCategorySchema).optional(),
  sections:z.object({processing:count,ready_for_review:count,reviewed:count,pending:count}).optional(),
  host:z.object({state:z.string()}).optional()});

export async function moduleSourceList(raw:string, read:(path:string)=>Promise<Response>) {
  const query = new URL(raw,'http://localhost').searchParams;
  const offset = z.coerce.number().int().min(0).max(2147483647).parse(query.get('offset') ?? 0);
  const q = z.string().max(200).parse(query.get('q') ?? '');
  const args = new URLSearchParams({q,offset:String(offset),climbDetails:'1'});
  const families=query.get('families')==='1';
  if (families) {
    args.set('categories','1');args.set('families','1');
    // Reuse the exact projection already kept warm by the engine's source queue.
    for (const key of ['reviewPageProgress','processingDetails','reviewedPages','humanReview','lifecycle','captureDetails']) args.set(key,'1');
    args.set('interpretation','v3');
    const section=query.get('section'), category=query.get('category');
    if (section) args.set('section',z.enum(['processing','ready_for_review','reviewed']).parse(section));
    if (category) args.set('category',z.union([z.literal('uncategorised'),z.string().uuid()]).parse(category));
  }
  const response = await read('/sources-overview/v2?'+args);
  if (!response.ok) throw new TopomareBrowserError('central_rejected','Could not read sources.',response.status);
  const page = list.parse(await response.json());
  return {total:page.total,offset,limit:30,operationMode:page.operationMode,
    ...(families?{categories:page.categories,sections:page.sections,paused:page.host?.state==='paused'}:{}),items:page.items.map(row=>({
    id:row.sourceId,version:row.documentId,name:row.displayName,kind:row.sourceKind,
    processing:row.processing,climbs:row.progress.climbs??null,
    ...(families?{parentId:row.parentSourceId??null,categoryIds:row.categoryIds??[]}:{}),
  }))};
}

const revision=z.number().int().positive();
const choiceId=z.string().regex(/^[a-f0-9]{64}$/u);
export const nativeDefaults=z.object({revision,sourceDefaults:SourceDefaultsInputSchema.shape.sourceDefaults});
const providerBudget=z.object({currency:z.literal('USD'),monthlyLimit:z.number().nonnegative(),spent:z.number().nonnegative(),
  reserved:z.number().nonnegative(),remaining:z.number().nonnegative(),resetAt:z.string(),unknownCalls:z.number().int().nonnegative(),accountingReady:z.boolean()});
const roster=z.object({family:z.string().nullable(),generation:z.array(z.number()).nullable(),modelClass:z.string(),releaseChannel:z.string(),
  releasedAt:z.union([z.string(),z.number()]).nullable(),firstSeenAt:z.string().nullable(),provenance:z.string()});
const profileResult=z.object({profile:z.enum(['routine','reasoning']),revision:z.number(),models:z.array(z.object({choiceId,
  cases:z.number(),sources:z.number(),qualified:z.boolean(),passed:z.number(),failed:z.number()}))});
export const nativeProviders=z.object({revision,accounts:z.array(z.object({id:z.string().uuid(),name:z.string(),provider:z.string(),
  accessType:z.enum(['subscription','api']),state:z.string(),enabled:z.boolean().optional(),connectionState:z.string().optional(),
  identity:z.object({email:z.string().nullable(),plan:z.string().nullable()}).optional(),budget:providerBudget.nullable().optional(),
  cooldown:z.object({reason:z.string(),seconds:z.number()}).nullable().optional()})),preferredAccountId:z.string().uuid().nullable().optional(),options:z.array(z.object({id:choiceId,model:z.string(),provider:z.string(),
  accessType:z.enum(['subscription','api']),host:z.string().nullable(),preferences:z.array(z.string()),reasoning:z.array(z.string()),reasoningSettings:NativeSettingsSchema.optional(),roster:roster.optional()})),
  tasks:z.array(z.object({task:TaskNameSchema,primary:z.array(choiceId),backups:z.array(choiceId),adaptive:AdaptiveTaskPolicySchema.optional(),profiles:z.array(profileResult).optional()}))});
export const budgetEdit=z.object({expectedRevision:revision,connectionId:z.string().uuid(),monthlyLimit:z.number().min(0).max(1000000)}).strict();
export const backupEdit=z.object({expectedRevision:revision,task:TaskNameSchema,backups:z.array(choiceId).max(11)}).strict();

export const routingEdit=backupEdit.extend({primary:z.array(choiceId).min(1).max(12),
  adaptive:AdaptiveTaskPolicySchema,preferredAccountId:z.string().uuid().nullable()}).strict();

const id = '[0-9a-fA-F-]{36}';
// The native module exposes only its own operations, including the private evidence a reviewer opens.
export function nativeModuleRoute(method:string, path:string) {
  const routes:Record<string,RegExp[]> = {
    GET:[/^\/(access|sources|settings|settings\/providers|source-defaults|source-categories|automation-control|notification-preferences\/ai-agent-unavailable)$/,
      new RegExp('^/sources/'+id+'/editions/'+id+'/original$'),new RegExp('^/sources/'+id+'/(climb-ledger|import-progress|climb-proposals|processing-history|monitoring|categories|bibliography|editions|captured)$'),
      new RegExp('^/climb-proposals/'+id+'(/media/'+id+')?$'),new RegExp('^/pages/'+id+'/(image|text|original)$'),
      new RegExp('^/agent-connections/'+id+'/(login|notifications|tests/'+id+')$'),new RegExp('^/uploads/'+id+'$')],
    POST:[/^\/(uploads|web-sources|automation-control|agent-connections)$/,new RegExp('^/uploads/'+id+'/complete$'),
      new RegExp('^/sources/'+id+'/remove$'),new RegExp('^/agent-connections/'+id+'/(test|replace|login(/code|/'+id+'/cancel)?)$'),
      new RegExp('^/sources/'+id+'/climb-proposals/(decisions|'+id+'/edits)$')],
    PUT:[/^\/settings\/providers\/(backups|routing|budget)$/, /^\/(source-defaults|notification-preferences\/ai-agent-unavailable)$/,
      new RegExp('^/source-categories/'+id+'$'),new RegExp('^/uploads/'+id+'/chunks/[0-9]+$'),new RegExp('^/sources/'+id+'/(monitoring|auto-publish|categories)$'),
      new RegExp('^/agent-connections/'+id+'/notifications$')],
    PATCH:[new RegExp('^/sources/'+id+'/label$'),new RegExp('^/agent-connections/'+id+'$')],
    DELETE:[new RegExp('^/agent-connections/'+id+'$')],
  };
  return routes[method]?.some(rule=>rule.test(path)) === true;
}
