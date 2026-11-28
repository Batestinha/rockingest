import {request as httpRequest,type IncomingHttpHeaders,type IncomingMessage} from 'node:http';
import type {FastifyInstance} from 'fastify';
import {Readable} from 'node:stream';
import {z} from 'zod';
import {RockdevIngestionAuthority,rockdevContext,rockdevHost} from './rockdevBrowser.js';
import {TopomareBrowserError,TopomareBrowserUpstream,
  type TopomareBrowserRequestContext,type TopomareViewAuthorization} from './topomareBrowser.js';

const id='[0-9a-fA-F-]{36}';
const uuid=z.string().uuid();
const archivePrefix='/api/rockdev/ingestion/v1/archive';
const workspacePrefix='/api/workspace/v1';
const documentPattern=new RegExp('^/documents/('+id+')/(source|timeline|topo-records|topo-export(?:/'+id+')?)$','u');
const imagePattern=new RegExp('^/source-pages/('+id+')/image$','u');
const factsPattern=new RegExp('^/sources/('+id+')/facts$','u');
const sourcePattern=new RegExp('^/sources/('+id+')$','u');

function archiveReadAllowed(url:URL) {
  const path=url.pathname.slice(workspacePrefix.length);
  if(!url.pathname.startsWith(workspacePrefix+'/'))return false;
  if(path==='/sources-overview'||factsPattern.test(path))return true;
  return (documentPattern.test(path)||imagePattern.test(path))&&!url.search;
}

export function archivedWorkspacePath(raw:string):string|null {
  const url=new URL(raw,'http://archive.invalid');
  if(!url.pathname.startsWith(archivePrefix+'/'))return null;
  const path=url.pathname.slice(archivePrefix.length);
  if(path==='/sources'){
    const q=z.string().trim().max(200).parse(url.searchParams.get('q')??'');
    const offset=z.coerce.number().int().min(0).max(2147483647).parse(url.searchParams.get('offset')??0);
    return workspacePrefix+'/sources-overview?'+new URLSearchParams({q,offset:String(offset),limit:'30'});
  }
  if(sourcePattern.test(path)){
    const selected=url.searchParams.get('documentId');
    return workspacePrefix+path+'/facts'+(selected?'?'+new URLSearchParams({documentId:uuid.parse(selected)}):'');
  }
  const mapped=new URL(workspacePrefix+path+url.search,'http://archive.invalid');
  return archiveReadAllowed(mapped)&&(documentPattern.test(path)||imagePattern.test(path))?mapped.pathname:null;
}

type ArchiveTransport=(url:URL,options:{headers:Record<string,string>;signal:AbortSignal})=>Promise<Response>;

// Node fetch replaces a supplied Host header. The frozen archive uses that
// exact host to check the browser's session audience. Stream the body so saved
// documents do not fill the facade's memory.
export const requestArchive:ArchiveTransport=(url,{headers,signal})=>new Promise((resolve,reject)=>{
  const request=httpRequest(url,{method:'GET',headers,signal},incoming=>{
    const status=incoming.statusCode??502;
    if(status>=300&&status<400){
      incoming.destroy();reject(new Error('Unexpected archive redirect'));return;
    }
    const resultHeaders=new Headers();
    for(const name of ['content-type','content-disposition','content-length']){
      const value=incoming.headers[name];
      if(typeof value==='string')resultHeaders.set(name,value);
    }
    if(status===204){
      incoming.resume();
      resolve(new Response(null,{status,headers:resultHeaders}));
      return;
    }
    resolve(new Response(Readable.toWeb(incoming) as ReadableStream<Uint8Array>,{status,headers:resultHeaders}));
  });
  request.on('error',reject);
  request.end();
});

export function registerNativeArchive(app:FastifyInstance,archiveOrigin:string,native:RockdevIngestionAuthority,transport:ArchiveTransport=requestArchive) {
  app.all(archivePrefix+'/*',async(request,reply)=>{
    reply.header('cache-control','private, no-store');
    if(request.method!=='GET')return reply.code(423).send({error:'workspace_archived'});
    const raw=request.raw.url??'';
    try{
      const path=archivedWorkspacePath(raw);
      if(!path)return reply.code(404).send({error:'archive_route_unavailable'});
      const context=rockdevContext(request.headers,false);
      await native.access(context);
      // Revalidate the same host-bound session at the archive's existing workspace boundary.
      const headers:Record<string,string>={host:rockdevHost,'x-forwarded-proto':'https'};
      if(context.cookie)headers.cookie=context.cookie;
      if(context.origin)headers.origin=context.origin;
      const response=await transport(new URL(path,archiveOrigin),{headers,signal:AbortSignal.timeout(45_000)});
      reply.code(response.status).header('content-type',response.headers.get('content-type')??'application/json');
      reply.header('x-content-type-options','nosniff');
      const disposition=response.headers.get('content-disposition');
      if(disposition)reply.header('content-disposition',disposition);
      return response.body?reply.send(Readable.fromWeb(response.body as never)):reply.send();
    }catch(error){
      if(error instanceof TopomareBrowserError)return reply.code(error.statusCode).send({error:error.code,message:error.message});
      if(error instanceof z.ZodError)return reply.code(400).send({error:'invalid_archive_request'});
      return reply.code(503).send({error:'archive_unavailable'});
    }
  });
}

export function nativeArchiveUrl(request:Pick<IncomingMessage,'method'|'url'|'headers'>) {
  if(request.headers.host!==rockdevHost)return true;
  return request.method==='GET'&&archiveReadAllowed(new URL(request.url??'/','http://archive.invalid'));
}

// The archived runtime keeps its original RockIngest session contract. The
// additional RockDev host is accepted only on the allowlisted read routes.
export class NativeArchiveBrowser extends TopomareBrowserUpstream {
  private readonly contexts=new WeakMap<IncomingHttpHeaders,TopomareBrowserRequestContext>();
  private readonly sessions=new WeakMap<TopomareBrowserRequestContext,ReturnType<RockdevIngestionAuthority['session']>>();
  private readonly grants=new WeakMap<TopomareBrowserRequestContext,ReturnType<RockdevIngestionAuthority['access']>>();
  private readonly native=new RockdevIngestionAuthority();
  override context(headers:IncomingHttpHeaders) {
    if(headers.host!==rockdevHost)return super.context(headers);
    const context=this.contexts.get(headers)??rockdevContext(headers,false);
    this.contexts.set(headers,context);
    return context;
  }
  override requireSession(context:TopomareBrowserRequestContext) {
    if(context.host!==rockdevHost)return super.requireSession(context);
    const session=this.sessions.get(context)??this.native.session(context);
    this.sessions.set(context,session);
    return session;
  }
  override async requireViewAuthorization(context:TopomareBrowserRequestContext):Promise<TopomareViewAuthorization> {
    if(context.host!==rockdevHost)return super.requireViewAuthorization(context);
    const grant=this.grants.get(context)??this.native.access(context);
    this.grants.set(context,grant);
    const {actorId}=await grant;
    return {schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',permissionKey:'climbing_ingest.view',topomareUserId:actorId,accountStatus:'ACTIVE'};
  }
}
