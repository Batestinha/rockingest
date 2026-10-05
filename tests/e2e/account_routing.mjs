#!/usr/bin/env node
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {extname,resolve} from 'node:path';

const require=createRequire(process.env.QA_TEST_PACKAGE_JSON??new URL('../../package.json',import.meta.url));
const {chromium}=require('@playwright/test');

const root=resolve(process.env.WEB_DIST_ROOT??resolve(process.cwd(),'apps/web/dist'));
const mime={'.html':'text/html','.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.png':'image/png'};
const first='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const second='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const failedTest='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const passedTest='dddddddd-dddd-4ddd-8ddd-dddddddddddd';
let revision=1,assigned=first,verifiedSecond=false,disconnectedFirst=false,saveCalls=0;
const calls=[];
const tier=(state,currentModel,candidateModel=currentModel)=>({state,currentModel,candidateModel,verifiedAt:state==='ready'?'2026-10-05T00:00:00Z':null,errorCode:null});
const connection=(id,name,suffix)=>({id,name,provider:'openai',accessType:'subscription',endpoint:null,
  enabled:!(id===first&&disconnectedFirst),health:'ready',authenticationState:id===first&&disconnectedFirst?'disconnected':'connected',
  credentialFingerprintSuffix:suffix,assignedRoutes:assigned===id?['default']:[],lastErrorCode:null,lastCheckedAt:'2026-10-05T00:00:00Z',
  capabilities:{testedModels:id===first||verifiedSecond?['gpt-6-luna']:[],credentialFingerprintSuffix:suffix,
    modelCatalog:{models:['gpt-6-luna'],fetchedAt:null,stale:true,errorCode:'agent_catalog_unavailable',source:'none'},
    ...(id===first||verifiedSecond?{tierVerifications:{efficient:{model:'gpt-6-luna',verifiedAt:'2026-10-05T00:00:00Z',registryVersion:'2026-10-05.1'}}}:{})},
  capabilityTiers:{efficient:tier(id===first||verifiedSecond?'ready':'unverified',id===first||verifiedSecond?'gpt-6-luna':null,'gpt-6-luna'),
    balanced:tier('unverified',null,'gpt-6.1-sol'),maximum:tier('unverified',null,'gpt-6-astra')}});
const settings=()=>({revision,sourceDefaults:{checkIntervalMinutes:43200,scope:'website'},
  assignments:{default:{connectionId:assigned,model:'gpt-6-luna',capabilityTier:'efficient'},overrides:{}},fallbacks:[],monthlyApiBudgetUsd:null,
  connections:[connection(first,'OpenAI primary','1111aaaa'),connection(second,'OpenAI secondary','2222bbbb')],
  usage:{apiCalls:0,subscriptionCalls:2,estimatedUsd:0,unpricedCalls:0,reservedUsd:0,monthResetsAt:'2026-11-01T00:00:00Z'},
  health:{paused:false,backupCompletedAt:'2026-10-05T00:00:00Z',backupFresh:true,pendingDeliveries:0,waitingDeliveries:0,activeCalls:0}});

const server=createServer(async(request,response)=>{
  const pathname=new URL(request.url??'/',`http://${request.headers.host}`).pathname;
  const path=resolve(root,pathname==='/'?'index.html':pathname.slice(1));
  if(!path.startsWith(root)){response.writeHead(404).end();return;}
  try{const bytes=await readFile(path);response.writeHead(200,{'content-type':mime[extname(path)]??'application/octet-stream'}).end(bytes);}
  catch{const bytes=await readFile(resolve(root,'index.html'));response.writeHead(200,{'content-type':'text/html'}).end(bytes);}
});
await new Promise(resolveListen=>server.listen(0,'127.0.0.1',resolveListen));
const address=server.address();if(!address||typeof address==='string')throw new Error('browser fixture did not bind');
const browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH||'/usr/bin/chromium',args:['--no-sandbox']});
try{
  const page=await browser.newPage({viewport:{width:1280,height:900}});
  await page.addInitScript(()=>{
    localStorage.setItem('topomare-ui-preferences-v1',JSON.stringify({version:1,theme:'light',language:'en'}));
    Object.defineProperty(Document.prototype,'cookie',{configurable:true,get:()=> '__Host-topomare-csrf=fixture-csrf',set:()=>undefined});
  });
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),method=request.method();calls.push({method,path:url.pathname});
    const json=(value,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(value)});
    if(url.pathname==='/api/v1/auth/session')return json({authenticated:true,user:{id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',displayName:'Account tester'}});
    const permission=url.pathname.match(/\/api\/v1\/integrations\/climbing-ingest\/(view|review|operation|configuration)-authorization$/u)?.[1];
    if(permission)return json({schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',permissionKey:`climbing_ingest.${permission==='operation'?'operate':permission==='configuration'?'configure':permission}`,
      topomareUserId:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',accountStatus:'ACTIVE'});
    if(url.pathname==='/api/workspace/v1/processing-settings'&&method==='GET')return json(settings());
    if(url.pathname==='/api/workspace/v1/processing-settings'&&method==='PUT'){
      const body=request.postDataJSON();assert.equal(request.headers()['x-topomare-csrf'],'fixture-csrf');
      assert.equal(body.assignments.default.connectionId,second);saveCalls++;
      if(saveCalls===1)return json({state:'verifying',tests:[{state:'queued',testId:failedTest,model:'gpt-6-luna',connectionId:second,tier:'efficient'}]});
      if(saveCalls===2)return json({state:'verifying',tests:[{state:'queued',testId:passedTest,model:'gpt-6-luna',connectionId:second,tier:'efficient'}]});
      assigned=second;verifiedSecond=true;revision++;return json({state:'saved',revision});
    }
    if(url.pathname.endsWith(`/tests/${failedTest}`))return json({testId:failedTest,model:'gpt-6-luna',state:'failed',errorCode:'agent_vision_test_failed',createdAt:'2026-10-05T00:00:00Z'});
    if(url.pathname.endsWith(`/tests/${passedTest}`))return json({testId:passedTest,model:'gpt-6-luna',state:'succeeded',errorCode:null,createdAt:'2026-10-05T00:00:00Z'});
    if(url.pathname===`/api/workspace/v1/agent-connections/${first}/disconnect`&&method==='POST'){
      assert.equal(request.headers()['x-topomare-csrf'],'fixture-csrf');disconnectedFirst=true;return json({id:first,state:'disconnected'});
    }
    return json({error:'fixture_route_missing',message:`${method} ${url.pathname}`},404);
  });
  await page.goto(`http://127.0.0.1:${address.port}/?view=settings`);
  await page.getByText('AI accounts',{exact:true}).waitFor();
  assert.equal(await page.locator('.connection-card').count(),2);
  await page.getByText('OpenAI primary',{exact:true}).waitFor();await page.getByText('OpenAI secondary',{exact:true}).waitFor();
  await page.getByText('…1111aaaa',{exact:true}).waitFor();await page.getByText('…2222bbbb',{exact:true}).waitFor();
  const secondary=page.locator('.connection-card').filter({hasText:'OpenAI secondary'});
  await secondary.locator('.ant-descriptions-item').filter({hasText:'Assigned routes'}).getByText('None',{exact:true}).waitFor();
  await page.getByLabel('Default processing account').first().click({force:true});
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'OpenAI secondary'}).click();
  await page.getByRole('button',{name:'Save routing',exact:true}).click();
  await page.getByText('agent_vision_test_failed',{exact:true}).waitFor();
  assert.equal(assigned,first,'failed canary changed the committed route');
  await page.getByRole('button',{name:'Save routing',exact:true}).click();
  await page.getByText('Routing saved. New attempts use these account and tier assignments.',{exact:true}).waitFor();
  assert.equal(assigned,second);assert.equal(saveCalls,3);
  const primary=page.locator('.connection-card').filter({hasText:'OpenAI primary'});
  await primary.getByText('Manage account',{exact:true}).click();
  await primary.getByRole('button',{name:'Disconnect',exact:true}).click();
  await primary.getByText('Disconnected',{exact:true}).waitFor();
  assert.equal(await page.locator('.connection-card').count(),2,'archived account disappeared');
  assert.ok(!calls.some(call=>call.method==='DELETE'),'browser issued DELETE');
  await page.getByLabel('Language').first().click({force:true});
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'Português'}).click();
  await page.getByText('Contas de IA',{exact:true}).waitFor();await page.getByRole('button',{name:'Guardar encaminhamento',exact:true}).waitFor();
  await page.setViewportSize({width:390,height:844});
  const columns=await page.locator('.tier-grid').first().evaluate(element=>getComputedStyle(element).gridTemplateColumns);
  assert.ok(!columns.includes(' '),`mobile tier grid was not one column: ${columns}`);
  console.log(JSON.stringify({schemaVersion:'rockingest.account-routing-browser.v1',accounts:2,failedSavePreserved:true,successfulSave:true,
    disconnectPost:true,englishAndPortuguese:true,desktopAndMobile:true}));
}finally{await browser.close();await new Promise(resolveClose=>server.close(resolveClose));}
