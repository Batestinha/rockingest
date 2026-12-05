import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
import Fastify from 'fastify';
import {registerEngineFacade,type EngineTransport} from './engineFacade.js';
import {TOPOMARE_CSRF_COOKIE,type TopomareBrowserUpstream} from './topomareBrowser.js';

const actor='11111111-1111-4111-8111-111111111111';
const other='22222222-2222-4222-8222-222222222222';

test('categories use configuration authority, assignment uses operation authority, and filters stay on reads',async()=>{
  const calls:unknown[][]=[];const permissions:string[]=[];const upstream=platform();
  for(const [method,permission] of [['requireViewAuthorization','read'],['requireConfigurationAuthorization','configure'],['requireOperationAuthorization','operate']] as const)
    upstream[method]=async()=>{permissions.push(permission);return {authorized:true,topomareUserId:actor,accountStatus:'ACTIVE'} as never;};
  const app=Fastify();await registerEngineFacade(app,upstream,{request:async(...args)=>{calls.push(args);return Response.json({});}},'http://archive.invalid');
  try{
    const input={name:'Climbing clubs',description:'Membership and activities',position:9,archived:false,expectedRevision:null};
    assert.equal((await app.inject({method:'PUT',url:`/api/workspace/v1/source-categories/${other}`,payload:input})).statusCode,200);
    assert.equal((await app.inject({method:'PUT',url:`/api/workspace/v1/sources/${actor}/categories`,payload:{categoryIds:[other],expectedCategoryIds:[]}})).statusCode,200);
    const query=`/sources-overview/v2?section=processing&categories=1&category=${other}`;
    assert.equal((await app.inject({method:'GET',url:'/api/workspace/v1'+query})).statusCode,200);
    assert.deepEqual(permissions,['configure','operate','read']);assert.equal(calls[2]?.[0],query);
    assert.ok(calls.every(call=>call[2]===actor));
    assert.equal((await app.inject({method:'PUT',url:`/api/workspace/v1/sources/${actor}/categories`,payload:{categoryIds:['hardcoded-name'],expectedCategoryIds:[]}})).statusCode,400);
    assert.equal(calls.length,3);
  }finally{await app.close();}
});

test('live processing uses read authority and retains the source filter',async()=>{
  let reads=0;const calls:unknown[][]=[];const upstream=platform();
  upstream.requireViewAuthorization=async()=>{reads++;return {authorized:true,topomareUserId:actor,accountStatus:'ACTIVE'} as never;};
  upstream.requireConfigurationAuthorization=async()=>{throw new Error('not a configuration read');};
  const app=Fastify();await registerEngineFacade(app,upstream,{request:async(...args)=>{calls.push(args);return Response.json({calls:[]});}},'http://archive.invalid');
  try{
    assert.equal((await app.inject({method:'GET',url:`/api/workspace/v1/processing-activity?sourceId=${other}`})).statusCode,200);
    assert.equal(reads,1);assert.equal(calls[0]?.[0],`/processing-activity?sourceId=${other}`);assert.equal(calls[0]?.[2],actor);
    assert.equal((await app.inject({method:'POST',url:'/api/workspace/v1/processing-activity',payload:{}})).statusCode,404);
  }finally{await app.close();}
});
function platform(projected=actor):TopomareBrowserUpstream {
  const projection=async()=>({authorized:true,topomareUserId:projected,accountStatus:'ACTIVE'});
  return {
    context:()=>({host:'rockingest.topomare.de',expectedOrigin:'https://rockingest.topomare.de',
      origin:'https://rockingest.topomare.de',cookie:`${TOPOMARE_CSRF_COOKIE}=test`,csrf:'test',browserAuthorizationPresent:false}),
    requireSession:async()=>({authenticated:true,user:{id:actor,displayName:'Reviewer'}}),
    requireViewAuthorization:projection,requireOperationAuthorization:projection,
    requireReviewAuthorization:projection,requireConfigurationAuthorization:projection
  } as unknown as TopomareBrowserUpstream;
}

test('engine mutations derive the actor from Platform and ignore a forged actor header',async()=>{
  const calls:unknown[][]=[];
  const engine:EngineTransport={request:async(...args)=>{calls.push(args);return Response.json({ok:true});}};
  const app=Fastify();
  await registerEngineFacade(app,platform(),engine,'http://archive.invalid');
  try{
    const response=await app.inject({method:'POST',url:'/api/workspace/v1/web-sources',
      headers:{'x-engine-actor':other},payload:{startUrl:'https://example.org/'}});
    assert.equal(response.statusCode,200);
    assert.equal(calls[0]?.[2],actor);
  }finally{await app.close();}
});

test('mismatched Platform identity and private commit routes never reach the engine',async()=>{
  let calls=0;
  const app=Fastify();
  await registerEngineFacade(app,platform(other),{request:async()=>{calls++;return Response.json({});}},'http://archive.invalid');
  try{
    assert.equal((await app.inject({method:'GET',url:'/api/workspace/v1/sources-overview/v2'})).statusCode,502);
    assert.equal((await app.inject({method:'POST',url:`/api/workspace/v1/sources/${actor}/decisions/commit`,payload:{}})).statusCode,404);
    assert.equal(calls,0);
  }finally{await app.close();}
});

test('the archive rejects writes before proxying',async()=>{
  const app=Fastify();
  await registerEngineFacade(app,platform(),{request:async()=>{throw new Error('Unexpected engine request');}},'http://archive.invalid');
  try{
    const response=await app.inject({method:'POST',url:'/api/archive/v1/web-sources',payload:{}});
    assert.equal(response.statusCode,423);
    assert.equal(response.json().error,'workspace_archived');
  }finally{await app.close();}
});

test('account removal requires configuration authority and forwards the actual Platform actor',async()=>{
  const calls:unknown[][]=[];let configured=0;
  const upstream=platform();upstream.requireConfigurationAuthorization=async()=>{configured++;return {schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',permissionKey:'climbing_ingest.configure',topomareUserId:actor,accountStatus:'ACTIVE'};};
  const app=Fastify();await registerEngineFacade(app,upstream,{request:async(...args)=>{calls.push(args);return Response.json({id:other,state:'removed',revision:8});}},'http://archive.invalid');
  try{
    const input={expectedRevision:7,confirmConnectionId:other};
    const response=await app.inject({method:'DELETE',url:`/api/workspace/v1/agent-connections/${other}`,headers:{'x-engine-actor':other},payload:input});
    assert.equal(response.statusCode,200);assert.equal(configured,1);
    assert.deepEqual(calls[0]?.slice(0,4),[`/agent-connections/${other}`,'DELETE',actor,JSON.stringify(input)]);
  }finally{await app.close();}
});

test('V2 approval preserves canonical payload hash and uses exactly one Platform authorization',async()=>{
  const {readFile}=await import('node:fs/promises');
  const {createHash}=await import('node:crypto');
  const {ApprovedFactsEnvelopeV2Schema,canonicalFactsJson}=await import('@topomare/rockingest-core');
  const fixture=JSON.parse(await readFile(new URL('../../../engine/rockingest_engine/contracts/spatial-facts.fixtures.v1.json',import.meta.url),'utf8'));
  const payload=ApprovedFactsEnvelopeV2Schema.parse(fixture.wire.payload);
  payload.submittedByUserId=actor;payload.facts[0]!.approval.actorUserId=actor;
  const sha=createHash('sha256').update(canonicalFactsJson(payload)).digest('hex');
  const upstream=platform();let authorizations=0,commits=0;
  upstream.fetch=async request=>{
    authorizations++;
    assert.equal(request.pathAndQuery,'/v1/integrations/climbing-ingest/approved-delivery-authorizations');
    assert.deepEqual(JSON.parse(String(request.body)),{payloadSha256:sha,idempotencyKey:payload.idempotencyKey,destination:'rockdb'});
    return Response.json({schemaVersion:1,contract:'platform.approved-delivery.v1',id:other,payloadSha256:sha,
      idempotencyKey:payload.idempotencyKey,approvingUserId:actor,destination:'rockdb',applicationKey:'climbing-ingest'});
  };
  const app=Fastify();await registerEngineFacade(app,upstream,{request:async(path,_method,who,body)=>{
    assert.equal(who,actor);
    if(path.endsWith('/prepare'))return Response.json({id:payload.idempotencyKey,state:'prepared',payload,payloadSha256:sha});
    assert.ok(path.endsWith('/commit'));commits++;
    assert.equal(JSON.parse(String(body)).authorization.payloadSha256,sha);
    return Response.json({decisionIds:[actor],deliveryIds:[payload.idempotencyKey]});
  }},'http://archive.invalid');
  try{
    const fact=payload.facts[0]!;
    const response=await app.inject({method:'POST',url:`/api/workspace/v1/sources/${payload.sourceId}/fact-decisions`,payload:{requestId:payload.idempotencyKey,runId:payload.ingestionRunId,
      decisions:[{subjectKey:fact.sourceSubjectId,field:fact.field,factSha256:fact.factSha256,evidenceSha256:fact.citation.evidenceSha256,decision:'approved'}]}});
    assert.equal(response.statusCode,200,response.body);assert.equal(authorizations,1);assert.equal(commits,1);
  }finally{await app.close();}
});

test('proposal approval signs the canonical envelope once and a send-back asks Platform for nothing',async()=>{
  const {readFile}=await import('node:fs/promises');
  const {createHash}=await import('node:crypto');
  const {ApprovedFactsEnvelopeV2Schema,ClimbProposalApprovalEnvelopeV1Schema,canonicalFactsJson}=await import('@topomare/rockingest-core');
  const fixture=JSON.parse(await readFile(new URL('../../../engine/rockingest_engine/contracts/spatial-facts.fixtures.v1.json',import.meta.url),'utf8'));
  const facts=ApprovedFactsEnvelopeV2Schema.parse(fixture.wire.payload);
  facts.submittedByUserId=actor;facts.facts[0]!.approval.actorUserId=actor;
  const proposal='33333333-3333-4333-8333-333333333333';
  const payload=ClimbProposalApprovalEnvelopeV1Schema.parse({...facts,contract:'rockingest.climb-proposal-approval.v1',
    proposals:[{proposalId:proposal,climbId:'climb-1',reviewSha256:'a'.repeat(64),records:[{id:'climb-1',reviewSha256:'b'.repeat(64)}]}]});
  const sha=createHash('sha256').update(canonicalFactsJson(payload)).digest('hex');
  const upstream=platform();let authorizations=0;const engineCalls:string[]=[];
  upstream.fetch=async request=>{
    authorizations++;
    assert.deepEqual(JSON.parse(String(request.body)),{payloadSha256:sha,idempotencyKey:payload.idempotencyKey,destination:'rockdb'});
    return Response.json({schemaVersion:1,contract:'platform.approved-delivery.v1',id:other,payloadSha256:sha,
      idempotencyKey:payload.idempotencyKey,approvingUserId:actor,destination:'rockdb',applicationKey:'climbing-ingest'});
  };
  let sendBack=false;
  const app=Fastify();await registerEngineFacade(app,upstream,{request:async(path,_method,who,body)=>{
    assert.equal(who,actor);engineCalls.push(path);
    if(path.endsWith('/prepare'))return Response.json(sendBack?{id:payload.idempotencyKey,state:'prepared',payload:null,payloadSha256:null}:
      {id:payload.idempotencyKey,state:'prepared',payload,payloadSha256:sha});
    const authorization=JSON.parse(String(body)).authorization;
    if(sendBack)assert.equal(authorization,null);else assert.equal(authorization.payloadSha256,sha);
    return Response.json({requestId:payload.idempotencyKey,decisionIds:[],proposalIds:[proposal]});
  }},'http://archive.invalid');
  try{
    const url=`/api/workspace/v1/sources/${payload.sourceId}/climb-proposals/decisions`;
    const approve={requestId:payload.idempotencyKey,runId:payload.ingestionRunId,decision:'approved',proposals:[{proposalId:proposal,reviewSha256:'a'.repeat(64)}]};
    const approved=await app.inject({method:'POST',url,payload:approve});
    assert.equal(approved.statusCode,200,approved.body);assert.equal(authorizations,1);
    assert.deepEqual(engineCalls,[`/sources/${payload.sourceId}/climb-proposals/decisions/prepare`,`/sources/${payload.sourceId}/climb-proposals/decisions/commit`]);
    assert.equal((await app.inject({method:'POST',url,payload:{...approve,decision:'sent_back'}})).statusCode,400,'A send-back says what needs correcting');
    sendBack=true;
    const returned=await app.inject({method:'POST',url,payload:{...approve,decision:'sent_back',feedback:{prompt:'Grade is 6c on page 12'}}});
    assert.equal(returned.statusCode,200,returned.body);assert.equal(authorizations,1,'Nothing is approved, so Platform signs nothing');
  }finally{await app.close();}
});

test('the public gateway lets every method the engine facade routes reach it',()=>{
  const caddy=readFileSync(new URL('../../../ops/caddy/Caddyfile',import.meta.url),'utf8');
  const allowed=caddy.split('\n').map((line,index,lines)=>({line,next:lines[index+1]??''}))
    .find(({line,next})=>line.trim().startsWith('method ')&&next.includes('/api/workspace/v1/*'))?.line.trim().split(/\s+/u).slice(1)??[];
  const facade=readFileSync(new URL('../src/engineFacade.ts',import.meta.url),'utf8');
  const methods=new Set([...facade.matchAll(/^\s*\['(GET|POST|PUT|PATCH|DELETE)',/gmu)].map(match=>match[1]!));
  assert.ok(methods.has('DELETE'));
  for(const method of methods)assert.ok(allowed.includes(method),`${method} is routed but the gateway refuses it`);
});

test('native RockDev requests require a fresh ingestion grant and retain the real actor and host',async()=>{
  const {RockdevIngestionAuthority,rockdevModulePrefix:prefix}=await import('./rockdevIngestion.js');
  let operate=false,requests=0;
  const calls:string[][]=[];
  const access=new RockdevIngestionAuthority(async input=>{
    assert.equal(input.headers.get('host'),'rockdev.topomare.de');
    assert.equal(input.pathAndQuery,'/v1/integrations/rockdev/ingestion/access');
    assert.equal(input.headers.get('cookie'),'__Host-topomare-session=test; __Host-topomare-csrf=example');
    requests++;
    return Response.json({schemaVersion:1,actorId:actor,permissions:{view:true,operate,review:false,configure:false}});
  });
  const app=Fastify();
  await registerEngineFacade(app,platform(),{request:async(path,method,verified)=>{
    calls.push([path,method,verified]);
    if(path.startsWith('/sources-overview'))return Response.json({total:1,pollAfterMs:5000,operationMode:'automatic',items:[
      {sourceId:actor,documentId:other,displayName:'Guide',sourceKind:'file',processing:true,progress:{privateDiagnostic:'internal'}}]});
    return Response.json({ok:true});
  }},'http://archive.invalid',access);
  const headers={host:'rockdev.topomare.de',cookie:'__Host-topomare-session=test; __Host-topomare-csrf=example',
    origin:'https://rockdev.topomare.de','x-topomare-csrf':'example'};
  try{
    const page=await app.inject({url:prefix+'/sources?q=Guide&section=ignored',headers});
    assert.equal(page.statusCode,200);assert.deepEqual(page.json().items,[{id:actor,version:other,name:'Guide',kind:'file',processing:true,climbs:null}]);
    assert.equal(calls[0]![0],'/sources-overview/v2?q=Guide&offset=0&climbDetails=1');
    const write=()=>app.inject({method:'POST',url:prefix+'/web-sources',headers,payload:{startUrl:'https://example.org/guide'}});
    assert.equal((await write()).statusCode,403);
    operate=true;assert.equal((await write()).statusCode,200);
    operate=false;assert.equal((await write()).statusCode,403);
    assert.deepEqual(calls.at(-1),['/web-sources','POST',actor]);
    assert.equal((await app.inject({method:'POST',url:prefix+'/web-sources',headers:{...headers,'x-topomare-csrf':''},payload:{}})).statusCode,403);
    assert.equal((await app.inject({url:prefix+'/access',headers:{...headers,host:'rockingest.topomare.de'}})).statusCode,403);
    assert.equal((await app.inject({url:prefix+'/processing-settings',headers})).statusCode,404);
    assert.equal((await app.inject({url:prefix+'/settings',headers})).statusCode,403);
    assert.equal(requests,5);
  }finally{await app.close();}
});

test('RockDev provider recovery and backup changes require fresh configuration rights and CSRF',async()=>{
  const {RockdevIngestionAuthority,rockdevModulePrefix:prefix}=await import('./rockdevIngestion.js');
  const calls:unknown[][]=[];
  let configure=false;
  const native=new RockdevIngestionAuthority(async()=>Response.json({schemaVersion:1,actorId:actor,permissions:{view:true,operate:true,review:true,configure}}));
  const app=Fastify();
  await registerEngineFacade(app,platform(),{request:async(...args)=>{calls.push(args);
    if(args[0]==='/settings/providers')return Response.json({revision:4,accounts:[{id:actor,name:'Test',provider:'openai',accessType:'subscription',state:'connected',credential_file:'private'}],options:[],tasks:[],private:'extra'});
    if(args[0]==='/settings')return Response.json({revision:4,sourceDefaults:{scope:'page',checkIntervalMinutes:60}});
    return Response.json({revision:4});}},'http://archive.invalid',native);
  const headers={host:'rockdev.topomare.de',cookie:'__Host-topomare-session=test; __Host-topomare-csrf=example',origin:'https://rockdev.topomare.de','x-topomare-csrf':'example'};
  const backups={expectedRevision:3,task:'parser_repair',backups:['a'.repeat(64)]};
  const put=()=>app.inject({method:'PUT',url:prefix+'/settings/providers/backups',headers,payload:backups});
  const budget={expectedRevision:4,connectionId:actor,monthlyLimit:75};
  const putBudget=(payload:Record<string,unknown>=budget)=>app.inject({method:'PUT',url:prefix+'/settings/providers/budget',headers,payload});
  const login=()=>app.inject({method:'POST',url:prefix+'/agent-connections/'+other+'/login',headers,payload:{}});
  try {
    assert.equal((await app.inject({url:prefix+'/settings/providers',headers})).statusCode,403);
    assert.equal((await login()).statusCode,403);assert.equal((await put()).statusCode,403);assert.equal(calls.length,0);
    assert.equal((await putBudget()).statusCode,403);assert.equal(calls.length,0);
    configure=true;
    assert.equal((await put()).statusCode,200);
    assert.deepEqual(calls[0],['/settings/providers/backups','PUT',actor,JSON.stringify(backups)]);
    assert.equal((await putBudget()).statusCode,200);
    assert.deepEqual(calls.at(-1),['/settings/providers/budget','PUT',actor,JSON.stringify(budget)]);
    assert.equal((await putBudget({...budget,monthlyLimit:-1})).statusCode,400);
    assert.equal((await putBudget({...budget,accountKey:'injected'})).statusCode,400);
    assert.equal((await login()).statusCode,200);
    assert.equal((await app.inject({method:'POST',url:prefix+'/agent-connections/'+other+'/login/code',headers:{...headers,'x-topomare-csrf':'wrong'},payload:{code:'dummy'}})).statusCode,403);
    assert.equal((await app.inject({method:'POST',url:prefix+'/agent-connections/'+other+'/test',headers,payload:{}})).statusCode,400);
    assert.equal((await app.inject({method:'PUT',url:prefix+'/settings/providers/backups',headers,payload:{...backups,routing:{}}})).statusCode,400);
    assert.equal((await app.inject({url:prefix+'/settings',headers})).statusCode,200);
    assert.equal(calls.at(-1)?.[0],'/settings');
    const visible=await app.inject({url:prefix+'/settings/providers',headers});
    assert.equal(visible.statusCode,200);assert.ok(!visible.body.includes('private'));
  } finally {await app.close();}
});


test('global automation requires configuration and operation grants, while source evidence and categories use their own grants',async()=>{
  const {RockdevIngestionAuthority,rockdevModulePrefix:prefix}=await import('./rockdevIngestion.js');
  const rights={view:true,operate:false,configure:true,review:false};
  const native=new RockdevIngestionAuthority(async()=>Response.json({schemaVersion:1,actorId:actor,permissions:rights}));
  const app=Fastify(),calls:{path:string;actor:string;body?:string|Buffer|undefined}[]=[];
  await registerEngineFacade(app,platform(),{request:async(path,method,subject,body)=>{calls.push({path,actor:subject,body});return Response.json({ok:true});}},'http://archive.invalid',native);
  const headers={host:'rockdev.topomare.de',origin:'https://rockdev.topomare.de',cookie:'__Host-topomare-csrf=fixture','x-topomare-csrf':'fixture'};
  const pause=()=>app.inject({method:'POST',url:prefix+'/automation-control',headers,payload:{requestId:other,expectedRevision:3,action:'suspend'}});
  try{
    assert.equal((await app.inject({url:prefix+'/automation-control',headers})).statusCode,200);
    assert.equal((await pause()).statusCode,403);rights.operate=true;rights.configure=false;assert.equal((await pause()).statusCode,403);
    rights.configure=true;assert.equal((await pause()).statusCode,200);
    rights.operate=false;rights.configure=false;
    const path='/sources/'+other+'/editions/'+actor+'/original';
    assert.equal((await app.inject({url:prefix+path,headers})).statusCode,200);
    assert.deepEqual(calls.at(-1),{path,actor,body:undefined});
    assert.equal((await app.inject({method:'PATCH',url:prefix+'/sources/'+other+'/label',headers,payload:{}})).statusCode,403);
    rights.operate=true;
    assert.equal((await app.inject({method:'PATCH',url:prefix+'/sources/'+other+'/label',headers,payload:{displayName:'Guide'}})).statusCode,400);
    const metadata={versionId:actor,displayName:'Guide',edition:null,publicationDate:null};
    assert.equal((await app.inject({method:'PATCH',url:prefix+'/sources/'+other+'/label',headers,payload:{displayName:'Topo',edition:'2',publicationDate:'2020',expected:metadata}})).statusCode,200);
    const assignments={categoryIds:[actor],expectedCategoryIds:[]};
    assert.equal((await app.inject({method:'PUT',url:prefix+'/sources/'+other+'/categories',headers,payload:assignments})).statusCode,200);
    assert.equal((await app.inject({method:'PUT',url:prefix+'/source-categories/'+actor,headers,payload:{}})).statusCode,403);
    const change={expectedRevision:3,replacementId:other};
    assert.equal((await app.inject({method:'POST',url:prefix+'/agent-connections/'+actor+'/replace',headers,payload:change})).statusCode,403);
    rights.configure=true;
    assert.equal((await app.inject({method:'POST',url:prefix+'/agent-connections/'+actor+'/replace',headers,payload:change})).statusCode,200);
    assert.equal((await app.inject({method:'POST',url:'/api/workspace/v1/agent-connections/'+actor+'/replace',headers,payload:change})).statusCode,404);
    assert.equal((await app.inject({method:'POST',url:prefix+'/sources/'+actor+'/climb-proposals/decisions',headers,payload:{}})).statusCode,403);
  }finally{await app.close();}
});

test('native family lists page whole families and preserve the producer category and status filters',async()=>{
  const {moduleSourceList}=await import('./rockdevIngestion.js');
  const reply=await moduleSourceList('/sources?families=1&category='+other+'&q=Guide&section=processing&offset=30',async path=>{
    const query=new URL(path,'https://example.test').searchParams;
    for(const [k,v] of Object.entries({families:'1',categories:'1',interpretation:'v3',section:'processing',category:other,offset:'30',q:'Guide'}))assert.equal(query.get(k),v);
    return Response.json({total:31,operationMode:'automatic',host:{state:'paused'},pollAfterMs:5000,sections:{processing:31,ready_for_review:0,reviewed:0,pending:0},
      categories:[],items:[{sourceId:other,documentId:actor,parentSourceId:actor,categoryIds:[other],displayName:'Guide',sourceKind:'file',processing:true,
        progress:{climbs:{listed:4,imported:0,awaitingReview:0,failed:1,open:3,delivering:1}}}]});
  });
  assert.equal(reply.total,31);assert.equal(reply.paused,true);assert.equal(reply.items[0]?.parentId,actor);assert.deepEqual(reply.items[0]?.categoryIds,[other]);
  assert.deepEqual(reply.items[0]?.climbs,{listed:4,imported:0,awaitingReview:0,failed:1,open:3,delivering:1});
});

test('native client updater status is on the existing authorized RockDev provider settings read',async()=>{
  const {RockdevIngestionAuthority,rockdevModulePrefix:prefix}=await import('./rockdevIngestion.js');
  let configure=false,reads=0;
  const native=new RockdevIngestionAuthority(async()=>Response.json({schemaVersion:1,actorId:actor,
    permissions:{view:true,operate:false,review:false,configure}}));
  const status={state:'blocked',checkedAt:'2026-12-05T16:00:00+00:00',reason:'native_client_update_unconfirmed_predecessor',
    signals:[{provider:'openai',role:'pipeline',code:'host_model_catalogue_discrepancy',model:'gpt-6.2-astra'}],catalogStatus:null};
  const app=Fastify();
  await registerEngineFacade(app,platform(),{request:async()=>Response.json({revision:4,accounts:[],options:[],tasks:[],
    nativeClientStatus:{credential:'not-authority'}})},'http://archive.invalid',native,async()=>{reads++;return status;});
  const headers={host:'rockdev.topomare.de',cookie:'__Host-topomare-session=test'};
  try{
    assert.equal((await app.inject({url:prefix+'/settings/providers',headers})).statusCode,403);
    assert.equal(reads,0);configure=true;
    const response=await app.inject({url:prefix+'/settings/providers',headers});
    assert.equal(response.statusCode,200);assert.equal(reads,1);
    assert.deepEqual(response.json().nativeClientStatus,status);
    assert.ok(!response.body.includes('not-authority'));
    assert.match(response.headers['cache-control'] as string,/no-store/);
  }finally{await app.close();}
});
