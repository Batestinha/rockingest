// Runs against a built UI in isolated QA. API responses are explicit fixtures;
// these review clicks never approve a production source.
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');
const {mkdirSync} = require('node:fs');
const {createRequire} = require('node:module');
const {chromium} = createRequire(process.env.QA_TEST_PACKAGE_JSON || require.resolve('@playwright/test/package.json'))('@playwright/test');
const origin = process.env.UNATTENDED_UI_ORIGIN;
assert.ok(origin, 'Set the isolated built UI origin.');
const artifacts = process.env.UNATTENDED_UI_ARTIFACTS || '/tmp/unattended-ui';
mkdirSync(artifacts, {recursive:true});
const actor=randomUUID(),document=randomUUID(),source=randomUUID(),pageId=randomUUID(),runId=randomUUID(),connection=randomUUID();
const hash='a'.repeat(64),now=new Date().toISOString(),next=new Date(Date.now()+86400000).toISOString();
const fact=(field,value)=>({key:`route-7/${field}`,field,value,factSha256:hash,citation:{sourceDocumentId:document,pageId,pageNumber:1,
  sourceText:'7 Atlantic 6b EXPO!',imageUrl:null,locator:{printedLabel:7},evidenceSha256:hash},decision:'pending',reviewerUserId:null,
  approval:null,removed:false,uncertain:false,ready:true,verificationNote:null});
const workspace={sourceId:source,documentId:document,runId,displayName:'Baía do Mexilhoeiro',status:'ready_for_review',activity:'Verifying other pages',
  processing:true,pendingFacts:2,nextCheckAt:next,subjects:[{key:'route-7',kind:'sport_route',name:'Atlantic',section:'Sea cliff · Page 1',
    ready:true,waitingReason:null,facts:[fact('grade','6b'),fact('safetyNotes','EXPO!')]}],
  pages:[{id:pageId,pageNumber:1,text:'Sea cliff\n7 Atlantic 6b EXPO!',sourceUrl:null,imageUrl:null}],versions:[],deliveries:[]};
let settings={revision:1,sourceDefaults:{scope:'website',checkIntervalMinutes:43200},
  assignments:{default:{connectionId:connection,model:'gpt-5.6-luna'},overrides:{extraction:{connectionId:connection,model:'gpt-5.6-sol'}}},
  fallbacks:[],monthlyApiBudgetUsd:null,connections:[{id:connection,name:'Existing OpenAI subscription',provider:'openai',accessType:'subscription',
    endpoint:null,enabled:true,health:'ready',capabilities:{testedModels:['gpt-5.6-luna','gpt-5.6-sol'],vision:true,structuredOutput:true},lastErrorCode:null,lastCheckedAt:now}],
  usage:{apiCalls:0,subscriptionCalls:2,estimatedUsd:0,unpricedCalls:0,reservedUsd:0,monthResetsAt:next},
  health:{paused:false,backupCompletedAt:now,backupFresh:true,pendingDeliveries:0,waitingDeliveries:0,activeCalls:1}};
const overview={items:[{sourceId:source,documentId:document,displayName:'Baía do Mexilhoeiro',sourceKind:'file',sourceUrl:null,
  status:'ready_for_review',activity:'Verifying other pages',pendingFacts:2,processing:true,nextCheckAt:null,lastApprovedAt:null},
  {sourceId:randomUUID(),documentId:randomUUID(),displayName:'Cabo da Roca',sourceKind:'file',sourceUrl:null,status:'processing',activity:'Verifying source coverage',pendingFacts:0,processing:true,nextCheckAt:null,lastApprovedAt:null},
  {sourceId:randomUUID(),documentId:randomUUID(),displayName:'Monitored sector',sourceKind:'web',sourceUrl:'https://example.invalid/sector',status:'approved',activity:'No new facts await review',pendingFacts:0,processing:false,nextCheckAt:next,lastApprovedAt:now}],total:3,pollAfterMs:15000};
const mutations=[],errors=[],unexpected=[];
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH || '/usr/bin/chromium',headless:true,
    args:['--no-sandbox',`--unsafely-treat-insecure-origin-as-secure=${origin}`]});
  try{
    const context=await browser.newContext({viewport:{width:1440,height:1000}});
    await context.addInitScript(()=>Object.defineProperty(document,'cookie',{get:()=> '__Host-topomare-csrf=isolated-fixture-only'}));
    const page=await context.newPage();page.setDefaultTimeout(15000);page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/api/**',async route=>{
      const request=route.request(),url=new URL(request.url()),path=url.pathname;
      const json=body=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
      if(path==='/api/v1/auth/session')return json({authenticated:true,user:{id:actor,displayName:'Source reviewer'}});
      const permission=path.match(/\/(view|review|operation|configuration)-authorization$/)?.[1];
      if(permission)return json({schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',permissionKey:`climbing_ingest.${{operation:'operate',configuration:'configure'}[permission] || permission}`,topomareUserId:actor,accountStatus:'ACTIVE'});
      if(path.endsWith('/sources-overview'))return json({...overview,items:overview.items.filter(item=>item.displayName.toLowerCase().includes((url.searchParams.get('q')||'').toLowerCase()))});
      if(path.endsWith('/source-defaults'))return json(settings.sourceDefaults);
      if(path.endsWith('/facts'))return json(workspace);
      if(request.method()!=='GET'){
        assert.equal(request.headers()['x-topomare-csrf'],'isolated-fixture-only');
        const input=request.postDataJSON();mutations.push({path,input});
        if(path.endsWith('/fact-decisions')){
          for(const decision of input.decisions){const f=workspace.subjects[0].facts.find(f=>f.field===decision.field);f.decision=decision.decision;}
          workspace.pendingFacts=workspace.subjects[0].facts.filter(f=>f.decision==='pending').length;
          return json({decisionIds:input.decisions.map(()=>randomUUID()),deliveryIds:input.decisions.some(d=>d.decision==='approved')?[randomUUID()]:[]});
        }
        if(path.endsWith('/processing-settings')){settings={...settings,...input,revision:settings.revision+1};delete settings.requestId;delete settings.expectedRevision;return json({revision:settings.revision});}
      }
      if(path.endsWith('/processing-settings'))return json(settings);
      unexpected.push(path);return route.fulfill({status:404,contentType:'application/json',body:'{"error":"unexpected_fixture_request"}'});
    });
    await page.goto(origin);
    await page.getByRole('heading',{name:'Sources',exact:true}).waitFor();
    for(const label of ['Ready for review','Processing','Approved'])await page.getByRole('heading',{name:new RegExp(`^${label}`)}).waitFor();
    assert.equal(await page.getByRole('button',{name:/Start|Retry|Advance|Repair/}).count(),0);
    await page.screenshot({path:`${artifacts}/sources-desktop.png`,fullPage:true});
    await page.getByRole('button',{name:'Add sources',exact:true}).click();
    await page.getByLabel('URLs to monitor').fill('https://example.invalid/sector');
    await page.getByLabel('URLs to monitor').blur();
    await page.getByText('Name, edition and source options',{exact:true}).click();
    await page.getByLabel('Days between checks').waitFor();
    assert.equal(await page.getByLabel('Days between checks').inputValue(),'30');
    assert.equal(await page.getByRole('button',{name:'Add and process',exact:true}).isEnabled(),true);
    await page.screenshot({path:`${artifacts}/intake.png`,fullPage:true});
    await page.getByRole('button',{name:'Close',exact:true}).click();
    await page.getByRole('button',{name:'Review facts',exact:true}).click();
    await page.getByRole('heading',{name:'Baía do Mexilhoeiro',exact:true}).waitFor();
    await page.getByRole('heading',{name:'Source evidence',exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Approve and submit',exact:true}).isEnabled(),false);
    await page.getByRole('button',{name:'Select visible facts',exact:true}).click();
    await page.screenshot({path:`${artifacts}/review-desktop.png`,fullPage:true});
    await page.getByRole('button',{name:'Approve and submit',exact:true}).click();
    await page.waitForFunction(()=>document.body.textContent.includes('0 facts selected'));
    const approval=mutations.find(m=>m.path.endsWith('/fact-decisions'));
    assert.equal(approval.input.runId,runId);assert.equal(approval.input.decisions.length,2);
    assert.ok(approval.input.decisions.every(d=>d.decision==='approved'&&d.factSha256===hash&&d.evidenceSha256===hash));
    assert.equal(Object.hasOwn(approval.input,'reviewerUserId'),false);
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByText('Source defaults',{exact:true}).waitFor();
    for(const label of ['AI processing','Usage','System health'])await page.getByText(label,{exact:true}).waitFor();
    assert.equal(await page.getByLabel('Monthly API budget in USD').inputValue(),'');
    await page.getByLabel('Monthly API budget in USD').fill('25');
    await page.getByRole('button',{name:'Save settings',exact:true}).click();
    await page.getByText('Settings saved. New attempts use these assignments.',{exact:true}).waitFor();
    const change=mutations.find(m=>m.path.endsWith('/processing-settings'));
    assert.equal(change.input.monthlyApiBudgetUsd,25);assert.equal(change.input.assignments.default.model,'gpt-5.6-luna');
    await page.screenshot({path:`${artifacts}/settings-desktop.png`,fullPage:true});
    await page.setViewportSize({width:390,height:844});
    await page.getByRole('button',{name:'Sources',exact:true}).click();
    await page.getByRole('heading',{name:'Sources',exact:true}).waitFor();
    await page.screenshot({path:`${artifacts}/sources-mobile.png`,fullPage:true});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,'The mobile page should fit the viewport.');
    assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
    console.log(JSON.stringify({ok:true,screenshots:5,checked:['source states','mixed intake defaults','quoted evidence','selected fact approval','reviewer identity boundary','optional budget','preserved model','mobile viewport']}));
  }catch(error){
    const failed=browser.contexts()[0]?.pages()[0];
    if(failed){console.error((await failed.locator('body').innerText()).slice(0,4000));await failed.screenshot({path:`${artifacts}/failure.png`,fullPage:true});}
    console.error(JSON.stringify({errors,unexpected}));throw error;
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
