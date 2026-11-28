import type {IncomingHttpHeaders} from 'node:http';
import {z} from 'zod';
import {AdaptiveTaskPolicySchema,NativeSettingsSchema,SourceCategorySchema,SourceDefaultsInputSchema,TaskNameSchema} from '@topomare/rockingest-core';
import {PLATFORM_INTERNAL_API_ORIGIN, TOPOMARE_CSRF_HEADER, TopomareBrowserError, requestWithExactHost,
  requireBrowserMutationCsrf, requireNoBrowserAuthorization, type TopomareBrowserRequestContext} from './topomareBrowser.js';

export const rockdevModulePrefix = '/api/rockdev/ingestion/v1';
const platformPrefix = '/v1/integrations/rockdev/ingestion';
const rockdevHost = 'rockdev.topomare.de';
const count = z.number().int().nonnegative();
const list = z.object({total:count, operationMode:z.enum(['automatic','review_all','review_doubts']), items:z.array(z.object({
  sourceId:z.string().uuid(), documentId:z.string().uuid().nullable(), displayName:z.string(), sourceKind:z.enum(['file','web']),
  parentSourceId:z.string().uuid().nullable().optional(),categoryIds:z.array(z.string().uuid()).optional(),
  processing:z.boolean(), progress:z.object({climbs:z.object({listed:count,imported:count.nullable(),awaitingReview:count,failed:count}).optional()})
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
export const nativeProviders=z.object({revision,accounts:z.array(z.object({id:z.string().uuid(),name:z.string(),provider:z.string(),
  accessType:z.enum(['subscription','api']),state:z.string(),enabled:z.boolean().optional()})),preferredAccountId:z.string().uuid().nullable().optional(),options:z.array(z.object({id:choiceId,model:z.string(),provider:z.string(),
  accessType:z.enum(['subscription','api']),host:z.string().nullable(),preferences:z.array(z.string()),reasoning:z.array(z.string()),reasoningSettings:NativeSettingsSchema.optional()})),
  tasks:z.array(z.object({task:TaskNameSchema,primary:z.array(choiceId),backups:z.array(choiceId),adaptive:AdaptiveTaskPolicySchema.optional()}))});
export const backupEdit=z.object({expectedRevision:revision,task:TaskNameSchema,backups:z.array(choiceId).max(11)}).strict();

export const routingEdit=backupEdit.extend({primary:z.array(choiceId).min(1).max(12),
  adaptive:AdaptiveTaskPolicySchema,preferredAccountId:z.string().uuid().nullable()}).strict();

const permissions = z.object({view:z.literal(true), operate:z.boolean(), review:z.boolean(), configure:z.boolean()}).strict();
const access = z.object({schemaVersion:z.literal(1), actorId:z.string().uuid(), permissions}).strict();
export type RockdevAccess = z.infer<typeof access>;

export function rockdevContext(headers: IncomingHttpHeaders, mutation: boolean): TopomareBrowserRequestContext {
  if (headers.host !== rockdevHost)
    throw new TopomareBrowserError('untrusted_host','This module requires the RockDev host.',403);
  const context = {host:rockdevHost, expectedOrigin:'https://' + rockdevHost,
    ...(typeof headers.origin === 'string' ? {origin:headers.origin} : {}),
    ...(typeof headers.cookie === 'string' ? {cookie:headers.cookie} : {}),
    ...(typeof headers[TOPOMARE_CSRF_HEADER] === 'string' ? {csrf:headers[TOPOMARE_CSRF_HEADER]} : {}),
    browserAuthorizationPresent:headers.authorization !== undefined};
  if (mutation) requireBrowserMutationCsrf(context);
  else requireNoBrowserAuthorization(context);
  return context;
}

// The RockDev session goes to its issuer with the original Host and Origin. The private engine sees only the verified actor.
export class RockdevIngestionAuthority {
  constructor(private readonly transport = requestWithExactHost) {}
  private request(context:TopomareBrowserRequestContext, body?:string) {
    const headers = new Headers({host:rockdevHost, accept:'application/json'});
    if (context.cookie) headers.set('cookie',context.cookie);
    if (context.origin) headers.set('origin',context.origin);
    if (context.csrf) headers.set(TOPOMARE_CSRF_HEADER,context.csrf);
    if (body !== undefined) headers.set('content-type','application/json');
    return this.transport({origin:PLATFORM_INTERNAL_API_ORIGIN, headers, timeoutMs:5000,
      method:body === undefined ? 'GET' : 'POST', ...(body === undefined ? {} : {body}),
      pathAndQuery:platformPrefix + (body === undefined ? '/access' : '/approved-delivery-authorizations')});
  }
  async access(context:TopomareBrowserRequestContext):Promise<RockdevAccess> {
    const response = await this.request(context);
    if (!response.ok) throw new TopomareBrowserError('central_rejected','Access to sources was denied.',
      response.status === 401 || response.status === 403 ? response.status : 502);
    const parsed = access.safeParse(await response.json());
    if (!parsed.success) throw new TopomareBrowserError('central_response_invalid','Invalid ingestion permissions.',502);
    return parsed.data;
  }
  approve(context:TopomareBrowserRequestContext, body:string) {
    return this.request(context,body);
  }
}

const id = '[0-9a-fA-F-]{36}';
// The native module exposes only its own operations, including the private evidence a reviewer opens.
export function nativeModuleRoute(method:string, path:string) {
  const routes:Record<string,RegExp[]> = {
    GET:[/^\/(access|sources|settings|settings\/providers|source-defaults|source-categories|automation-control|notification-preferences\/ai-agent-unavailable)$/,
      new RegExp('^/sources/'+id+'/editions/'+id+'/original$'),new RegExp('^/sources/'+id+'/(climb-ledger|climb-proposals|processing-history|monitoring|categories|bibliography|editions|captured)$'),
      new RegExp('^/climb-proposals/'+id+'(/media/'+id+')?$'),new RegExp('^/pages/'+id+'/(image|text|original)$'),
      new RegExp('^/agent-connections/'+id+'/(login|notifications|tests/'+id+')$'),new RegExp('^/uploads/'+id+'$')],
    POST:[/^\/(uploads|web-sources|automation-control|agent-connections)$/,new RegExp('^/uploads/'+id+'/complete$'),
      new RegExp('^/sources/'+id+'/remove$'),new RegExp('^/agent-connections/'+id+'/(test|replace|login(/code|/'+id+'/cancel)?)$'),
      new RegExp('^/sources/'+id+'/climb-proposals/(decisions|'+id+'/edits)$')],
    PUT:[/^\/settings\/providers\/(backups|routing)$/, /^\/(source-defaults|notification-preferences\/ai-agent-unavailable)$/,
      new RegExp('^/source-categories/'+id+'$'),new RegExp('^/uploads/'+id+'/chunks/[0-9]+$'),new RegExp('^/sources/'+id+'/(monitoring|auto-publish|categories)$'),
      new RegExp('^/agent-connections/'+id+'/notifications$')],
    PATCH:[new RegExp('^/sources/'+id+'/label$'),new RegExp('^/agent-connections/'+id+'$')],
    DELETE:[new RegExp('^/agent-connections/'+id+'$')],
  };
  return routes[method]?.some(rule=>rule.test(path)) === true;
}
