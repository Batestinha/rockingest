import type {IncomingHttpHeaders} from 'node:http';
import {z} from 'zod';
import {PLATFORM_INTERNAL_API_ORIGIN, TOPOMARE_CSRF_HEADER, TopomareBrowserError, topomareBrowserInternals,
  requireBrowserMutationCsrf, requireNoBrowserAuthorization, projectTopomareBrowserSession,
  type TopomareBrowserRequestContext} from './topomareBrowser.js';

const {requestWithExactHost}=topomareBrowserInternals;
const platformPrefix='/v1/integrations/rockdev/ingestion';
export const rockdevHost='rockdev.topomare.de';
const permissions=z.object({view:z.literal(true),operate:z.boolean(),review:z.boolean(),configure:z.boolean()}).strict();
const access=z.object({schemaVersion:z.literal(1),actorId:z.string().uuid(),permissions}).strict();
export type RockdevAccess=z.infer<typeof access>;

export function rockdevContext(headers:IncomingHttpHeaders,mutation:boolean):TopomareBrowserRequestContext {
  if(headers.host!==rockdevHost)
    throw new TopomareBrowserError('untrusted_host','This module requires the RockDev host.',403);
  const context={host:rockdevHost,expectedOrigin:'https://'+rockdevHost,
    ...(typeof headers.origin==='string'?{origin:headers.origin}:{}),
    ...(typeof headers.cookie==='string'?{cookie:headers.cookie}:{}),
    ...(typeof headers[TOPOMARE_CSRF_HEADER]==='string'?{csrf:headers[TOPOMARE_CSRF_HEADER]}:{}),
    browserAuthorizationPresent:headers.authorization!==undefined};
  if(mutation)requireBrowserMutationCsrf(context);
  else requireNoBrowserAuthorization(context);
  return context;
}

export class RockdevIngestionAuthority {
  constructor(private readonly transport=requestWithExactHost) {}
  private request(context:TopomareBrowserRequestContext,pathAndQuery:string,body?:string) {
    const headers=new Headers({host:rockdevHost,accept:'application/json'});
    if(context.cookie)headers.set('cookie',context.cookie);
    if(context.origin)headers.set('origin',context.origin);
    if(context.csrf)headers.set(TOPOMARE_CSRF_HEADER,context.csrf);
    if(body!==undefined)headers.set('content-type','application/json');
    return this.transport({origin:PLATFORM_INTERNAL_API_ORIGIN,headers,timeoutMs:5000,pathAndQuery,
      method:body===undefined?'GET':'POST',...(body===undefined?{}:{body})});
  }
  async access(context:TopomareBrowserRequestContext):Promise<RockdevAccess> {
    const response=await this.request(context,platformPrefix+'/access');
    if(!response.ok)throw denied(response);
    const parsed=access.safeParse(await response.json());
    if(!parsed.success)throw new TopomareBrowserError('central_response_invalid','Invalid ingestion permissions.',502);
    return parsed.data;
  }
  async session(context:TopomareBrowserRequestContext) {
    const response=await this.request(context,'/v1/auth/session');
    if(!response.ok)throw denied(response);
    return projectTopomareBrowserSession(await response.json());
  }
  approve(context:TopomareBrowserRequestContext,body:string) {
    return this.request(context,platformPrefix+'/approved-delivery-authorizations',body);
  }
}
function denied(response:Response){
  return new TopomareBrowserError('central_rejected','Access to sources was denied.',
    response.status===401||response.status===403?response.status:502);
}
