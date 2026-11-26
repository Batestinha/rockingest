#!/usr/bin/env node
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {extname,resolve} from 'node:path';
import {chromium} from '@playwright/test';
import {defaultRouting} from '../../packages/core/dist/routing.js';
const root=resolve('apps/web/dist'),calls=[];
const first='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',second='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',third='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const activity={attempts:2,succeeded:2,failed:0,active:0,inputTokens:null,outputTokens:null,averageDurationMs:null,lastAttemptAt:null};
const account=(id,name,provider='openai',accessType='subscription')=>({id,name,provider,accessType,endpoint:null,enabled:true,health:'ready',authenticationState:'connected',
  credentialFingerprintSuffix:null,assignedRoutes:[],lastErrorCode:null,lastCheckedAt:null,activity,
  providerStatus:{state:'available',source:'observed',observedAt:null,usedPercent:null,resetAt:null,detail:null},
  capabilities:{accountIdentity:{email:accessType==='subscription'?`${name.toLowerCase()}.very.long.account.address@example.org`:null,source:accessType==='subscription'?'provider':'user',plan:accessType==='subscription'?'plus':null},
    modelCatalog:{models:provider==='openai'?['gpt-6-luna','gpt-6.1-sol','gpt-6-astra','gpt-5.6-terra','uncategorized-new-model']:['deepseek-v4-flash'],
      entries:provider==='openai'?[{model:'gpt-6-luna',displayName:'GPT-6 Luna',reasoningEfforts:['low','medium','high']},{model:'uncategorized-new-model',displayName:'New model'}]:[],fetchedAt:new Date().toISOString(),stale:false,errorCode:null,source:accessType==='subscription'?'subscription_client':'provider_api'},
    verifiedConfigurations:[{model:'gpt-6-luna',reasoningEffort:'medium',verifiedAt:new Date().toISOString(),vision:true}]}});
let settings={revision:1,routing:defaultRouting(),sourceDefaults:{checkIntervalMinutes:43200,scope:'website'},connections:[account(first,'Primary'),account(second,'Secondary'),account(third,'API','deepseek','api')],checks:[],activity,
  health:{paused:false,backupCompletedAt:null,backupFresh:false,pendingDeliveries:0,waitingDeliveries:0,activeCalls:0}};
let failSave=false;
const preview=task=>{const c={connectionId:first,provider:'openai',model:'gpt-6-luna',accessType:'subscription',endpoint:null,reasoningSettings:{'reasoning.effort':'medium'},position:0,accessChecked:true,available:true,preferred:false,basis:'primary',assessed:0,passed:0,failed:0,reason:'Starting recommendation',configurationKey:'fixture'};return {task,asOf:new Date().toISOString(),next:c,candidates:[c],excluded:[]};};
const server=createServer(async(request,response)=>{const pathname=new URL(request.url??'/',`http://${request.headers.host}`).pathname,path=resolve(root,pathname==='/'?'index.html':pathname.slice(1));if(!path.startsWith(root+'/')&&path!==root+'/index.html'){response.writeHead(404).end();return;}try{const bytes=await readFile(path);response.writeHead(200,{'content-type':{'.html':'text/html','.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml'}[extname(path)]??'application/octet-stream'}).end(bytes);}catch{response.writeHead(200,{'content-type':'text/html'}).end(await readFile(resolve(root,'index.html')));}});
await new Promise(done=>server.listen(0,'127.0.0.1',done));
const browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH??'/usr/bin/chromium',args:['--no-sandbox']});
let activePage;
try{
 const page=await browser.newPage({viewport:{width:1280,height:960}}),errors=[];activePage=page;page.on('pageerror',error=>(errors.push(error.message),console.error('Browser error:',error.message)));
 await page.addInitScript(()=>{localStorage.setItem('topomare-ui-preferences-v1',JSON.stringify({version:1,theme:'light',language:'en'}));Object.defineProperty(Document.prototype,'cookie',{configurable:true,get:()=> '__Host-topomare-csrf=fixture-csrf',set:()=>undefined});});
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),method=req.method();const body=method==='GET'?null:req.postDataJSON();calls.push({method,path:url.pathname,body});
  const json=(value,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(value)});
  if(url.pathname==='/api/v1/auth/session')return json({authenticated:true,user:{id:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',displayName:'Settings tester'}});
  const permission=url.pathname.match(/\/api\/v1\/integrations\/climbing-ingest\/(view|review|operation|configuration)-authorization$/u)?.[1];
  if(permission)return json({schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',permissionKey:`climbing_ingest.${permission==='operation'?'operate':permission==='configuration'?'configure':permission}`,topomareUserId:'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',accountStatus:'ACTIVE'});
  if(url.pathname.endsWith('/model-settings'))return json(settings);
  if(url.pathname.endsWith('/routing-preview'))return json({previews:['topo_extraction','topo_verification','runtime_review','candidate_review','fact_correction','parser_repair','targeted_repair'].map(preview)});
  if(url.pathname.endsWith('/model-results'))return json({asOf:new Date().toISOString(),total:0,items:[]});
  if(url.pathname.endsWith('/task-routing')){assert.equal(req.headers()['x-topomare-csrf'],'fixture-csrf');if(failSave)return json({message:'Fixture save unavailable',code:'fixture_failure'},503);assert.equal(body.expectedRevision,settings.revision);settings={...settings,routing:body.routing,revision:settings.revision+1};return json({revision:settings.revision,checksQueued:true});}
  if(url.pathname.endsWith('/source-defaults')&&method==='PUT'){assert.ok(!('routing' in body));settings={...settings,sourceDefaults:body.sourceDefaults,revision:settings.revision+1};return json({revision:settings.revision});}
  if(url.pathname.endsWith('/model-catalog/refresh'))return json({state:'ready',modelCount:5,errorCode:null});
  if(url.pathname.endsWith('/disconnect')){const id=url.pathname.split('/').at(-2);settings.connections=settings.connections.map(c=>c.id===id?{...c,authenticationState:'disconnected',enabled:false}:c);settings.revision++;return json({id,state:'disconnected',revision:settings.revision});}
  if(method==='PATCH'&&url.pathname.includes('/agent-connections/')){assert.deepEqual(Object.keys(body),['accountEmail']);const id=url.pathname.split('/').at(-1);settings.connections=settings.connections.map(c=>c.id===id?{...c,capabilities:{...c.capabilities,accountIdentity:{email:body.accountEmail,source:'user',plan:null}}}:c);return json({id});}
  return json({},404);
 });
 const origin=`http://127.0.0.1:${server.address().port}`;
 await page.goto(origin+'/?view=settings');await page.getByText('Task configurations',{exact:true}).waitFor();
 assert.equal(await page.getByText('Default processing',{exact:true}).count(),0);
 assert.equal(await page.locator('.task-policy-card').count(),Object.keys(defaultRouting().tasks).length);
 assert.equal(await page.getByText('Starting category',{exact:true}).count(),0);
 await page.getByRole('combobox',{name:'Topo extraction add configuration',exact:true}).click();await page.locator('.ant-select-dropdown:visible').getByText('gpt-6-luna · OpenAI · Subscription sign-in',{exact:true}).click();
 await page.getByRole('combobox',{name:'Topo extraction · Primary reasoning.effort',exact:true}).click();await page.locator('.ant-select-dropdown:visible').getByText('high',{exact:true}).click();
 await page.getByRole('tab',{name:'Sources & system',exact:true}).click();await page.getByLabel('Default days between checks').fill('20');await page.getByRole('button',{name:'Save defaults',exact:true}).click();
 await page.getByText('Source defaults saved.',{exact:true}).waitFor();await page.getByRole('tab',{name:/^Tasks/}).click();
 assert.equal(await page.getByText('Save task configurations',{exact:true}).locator('..').isEnabled(),true);
 failSave=true;await page.getByText('Save task configurations',{exact:true}).locator('..').click();await page.getByRole('alert').filter({hasText:'Fixture save unavailable'}).waitFor();assert.equal(await page.getByRole('button',{name:'Discard draft',exact:true}).isVisible(),true);
 failSave=false;await page.getByText('Save task configurations',{exact:true}).locator('..').click();await page.getByText('Task configurations saved. Access checks run in the background.',{exact:true}).waitFor();assert.deepEqual(settings.routing.tasks.topo_extraction.primary.reasoningSettings,{'reasoning.effort':'high'});assert.equal(settings.routing.preferredAccountId,null);
 await page.getByLabel('Topo extraction · Primary preferred accounts').first().click();
 await page.locator('.ant-select-dropdown:visible').getByText('Primary',{exact:true}).click();await page.locator('.ant-select-dropdown:visible').getByText('Secondary',{exact:true}).click();await page.getByRole('combobox',{name:'Topo extraction · Primary preferred accounts'}).press('Escape');
 await page.getByLabel('Move account up').nth(1).click();await page.getByText('Save task configurations',{exact:true}).locator('..').click();await page.getByText('Save task configurations',{exact:true}).locator('..').waitFor({state:'visible'});
 await page.waitForFunction(()=>!document.querySelector('.ant-btn-loading'));assert.deepEqual(settings.routing.tasks.topo_extraction.primary.accountPreferences,[second,first]);
 await page.getByRole('combobox',{name:'Topo extraction add configuration',exact:true}).click();await page.locator('.ant-select-dropdown:visible').getByText('gpt-6.1-sol · OpenAI · Subscription sign-in',{exact:true}).click();
 await page.getByRole('combobox',{name:'Topo extraction add configuration',exact:true}).click();await page.locator('.ant-select-dropdown:visible').getByText('gpt-6-astra · OpenAI · Subscription sign-in',{exact:true}).click();
 await page.getByLabel('Move configuration up').nth(2).click();
 await page.getByRole('button',{name:'Save task configurations',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('.ant-btn-loading'));
 assert.deepEqual(settings.routing.tasks.topo_extraction.fallbacks.map(c=>c.model),['gpt-6-astra','gpt-6.1-sol']);
 assert.equal(settings.routing.tasks.runtime_review.primary,null);
 await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),'task controls overflow on mobile');
 await page.setViewportSize({width:1280,height:960});
 await page.getByRole('tab',{name:'Accounts',exact:true}).click();await page.getByText('primary.very.long.account.address@example.org',{exact:true}).first().waitFor();assert.ok(page.url().includes('settingsTab=accounts'));
 assert.notEqual(await page.locator('.connection-card').nth(2).getByRole('img',{name:'DeepSeek',exact:true}).evaluate(el=>getComputedStyle(el).maskImage),'none','provider logo mask is valid CSS');
 await page.locator('.connection-card').nth(2).getByText('Manage account',{exact:true}).click();await page.getByLabel('Edit account email').fill('updated@example.org');await page.getByRole('button',{name:'Save email',exact:true}).click();await page.getByText('updated@example.org',{exact:true}).first().waitFor();
 await page.locator('.connection-card').first().getByText('Manage account',{exact:true}).click();await page.locator('.connection-card').first().getByRole('button',{name:'Disconnect',exact:true}).click();await page.locator('.connection-card').first().getByText('Disconnected',{exact:true}).waitFor();
 assert.equal(await page.getByRole('tab',{name:'Models & results',exact:true}).count(),0);
 assert.equal(await page.getByRole('button',{name:'Test all accounts',exact:true}).count(),0);
 assert.ok((await page.getByRole('link',{name:'Import processing in RockDev'}).getAttribute('href')).includes('adminView=imports'));
 assert.ok(!calls.some(call=>call.path.endsWith('/test')),'opening settings ran inference');
 await page.getByRole('tab',{name:'Accounts',exact:true}).click();await page.setViewportSize({width:390,height:844});await page.screenshot({path:'node_modules/.native-accounts-mobile.png',fullPage:true,animations:'disabled'});
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),'mobile horizontal overflow');
 await page.getByLabel('Language').first().click({force:true});await page.locator('.ant-select-dropdown:visible').getByText('Português',{exact:true}).click();await page.getByRole('tab',{name:'Contas',exact:true}).waitFor();
 await page.getByRole('tab',{name:'Tarefas',exact:true}).click();await page.getByText('Configurações de tarefas',{exact:true}).waitFor();await page.screenshot({path:'node_modules/.native-tasks-portuguese-mobile.png',fullPage:true,animations:'disabled'});
 assert.deepEqual(errors,[]);console.log(JSON.stringify({tabs:3,tasks:Object.keys(defaultRouting().tasks).length,orderedFallbacks:true,nativeReasoning:true,independentSourceSave:true,draftRetainedAfterFailure:true,orderedPreferences:true,emailEditingWithoutKey:true,disconnect:true,browsingWithoutInference:true,mobile:true,portuguese:true}));
}catch(error){if(activePage){console.log((await activePage.locator('body').innerText()).slice(0,6000));console.log(await activePage.getByText('Save task configurations',{exact:true}).evaluateAll(items=>items.map(item=>({html:item.closest('button')?.outerHTML,hidden:item.closest('[aria-hidden]')?.outerHTML.slice(0,300),inert:item.closest('[inert]')?.outerHTML.slice(0,100)}))));await activePage.screenshot({path:'node_modules/.native-browser-failure.png',fullPage:true});}throw error;}finally{await browser.close();await new Promise(done=>server.close(done));}
