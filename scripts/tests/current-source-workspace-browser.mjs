// Controlled UI regression. All source, Platform, Catalog and device-login
// responses below are synthetic. This test makes no native service writes.
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {extname,resolve} from 'node:path';
const {chromium}=createRequire('/app/package.json')('@playwright/test');
const origin='https://rockingest.topomare.de';
const id=n=>`${String(n).repeat(8)}-${String(n).repeat(4)}-4${String(n).repeat(3)}-8${String(n).repeat(3)}-${String(n).repeat(12)}`;
const user=id(1),source=id(2),document=id(3),cycle=id(4),pages=[id(5),id(6)];
const factIds=['aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1','aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2',
  'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3','aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4'];
const now='2026-09-28T00:00:00Z',digest='a'.repeat(64),batch=id(7),login=id(8);
const fact=(index,entityType,name,parents=[])=>({id:factIds[index],entityType,displayName:name,
  payload:{name:{value:name}},citations:[{pageNumber:index===3?2:1,sourceText:`Synthetic ${name}`}],
  proposalStatus:'approved',requiredParentFactIds:parents});
const facts=[fact(0,'area','Bay'),fact(1,'crag','Wall',[factIds[0]]),
  fact(2,'sport_route','Blue Route',[factIds[1]]),fact(3,'boulder_problem','Red Problem')];
const detail={source:{kind:'file',id:source,displayName:'Synthetic Catalog guide.pdf',documentId:document,
  currentDocumentId:document,monitorState:null,snapshotStatus:null,latestCheckStatus:null,latestCheckError:null},
  cycle:{id:cycle,state:'active',runStatus:'completed',createdAt:now},
  cycles:[{id:cycle,state:'active',runStatus:'completed',createdAt:now}],currentCycleId:cycle,
  copyReady:true,workflowBlockers:[],issues:[],coverageIssues:[],revision:digest,
  pages:pages.map((id,index)=>({id,pageNumber:index+1,sourceUrl:null,text:`Synthetic page ${index+1}`,imageUrl:null,
    sourceTables:[],evidenceSha256:digest,proposedOutputSha256:digest,decision:'pending',feedbackPrompt:null,
    decisionActorId:null,facts:index===0?facts.slice(0,3):facts.slice(3),unresolvedFacts:[]})),
  timeline:[],snapshots:[],snapshotTotal:0,batches:[],grouping:null,purgeReceipt:null,retired:null,
  readiness:{ready:true,processing:false,blockers:[],publishableCount:4}};
let stale=true,retries=0,session=null,searchFailure=true;
const parent='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',target='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const mutations=[],checks=[];
const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/chromium'});
let page,stage='start';
try {
  const context=await browser.newContext();
  await context.addCookies([{name:'__Host-topomare-csrf',value:'synthetic-ui-only',domain:'rockingest.topomare.de',path:'/',secure:true}]);
  await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());if(url.origin!==origin)return route.abort();
    const json=(status,body)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
    if(request.method()==='GET') {
      if(url.pathname==='/api/v1/auth/session')return json(200,{authenticated:true,user:{id:user,displayName:'Synthetic Reviewer'}});
      if(url.pathname.endsWith('-authorization')) {
        const grant=url.pathname.split('/').at(-1).replace('-authorization','');
        return json(200,{schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',
          permissionKey:`climbing_ingest.${({operation:'operate',configuration:'configure',submission:'submit'})[grant]??grant}`,
          topomareUserId:user,accountStatus:'ACTIVE'});
      }
      if(url.pathname==='/api/workspace/v1/source-queue')return json(200,{items:[],total:0,pollAfterMs:30000});
      if(url.pathname==='/api/workspace/v1/automation-control')return json(200,{state:'active',revision:0});
      if(url.pathname===`/api/workspace/v1/sources/${source}/detail`)return json(200,detail);
      if(url.pathname==='/api/workspace/v1/catalog/search'){
        if(searchFailure){searchFailure=false;return json(503,{error:'catalog_unavailable',message:'Synthetic RockDB unavailable'});}
        const route=url.searchParams.get('entityKind')==='ROUTE';
        const common={ancestors:[],visibility:'MEMBERS',updatedAt:now,rank:1,characteristics:[]};
        const result=route?{...common,id:target,name:'Blue Route',entityKind:'ROUTE',routeType:'SPORT',version:7,lengthMetres:20}:
          {...common,id:parent,name:'Existing Boulder',entityKind:'PLACE',placeKind:'BOULDER',version:3};
        const wrong={...common,id:id(9),name:'Wrong Catalog kind',entityKind:'PLACE',placeKind:'CRAG',version:2};
        return json(200,{results:route?[result]:[wrong,result],total:route?1:2,limit:20,offset:0});
      }
      if(url.pathname==='/api/workspace/v1/source-settings')return json(200,{readiness:{status:'ready',lastCheckedAt:now,errorCode:null},installed:null});
      if(url.pathname==='/api/workspace/v1/operations/codex-auth')return json(200,{session,installed:null,canStart:!session||session.status==='cancelled'});
      if(url.pathname.startsWith('/api/'))throw new Error(`Unexpected fixture read ${url.pathname}`);
      const dist='/app/apps/web/dist',path=resolve(dist,url.pathname==='/'?'index.html':url.pathname.slice(1));
      assert.ok(path.startsWith(`${dist}/`));
      return route.fulfill({status:200,body:await readFile(path),contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css'})[extname(path)]??'application/octet-stream'});
    }
    const body=request.postDataJSON();mutations.push({path:url.pathname,body});
    assert.ok(!('submittedByUserId' in body)&&!('userId' in body),'UI must not invent an actor');
    if(url.pathname===`/api/workspace/v1/sources/${source}/groups`) {
      assert.equal(body.expectedRevision,digest);
      if(stale){stale=false;return json(409,{error:'stale_source',message:'Synthetic stale source; reload'});}
      assert.equal(body.groups.flatMap(group=>group.memberIds).length,4);
      detail.grouping={revision:1,groups:body.groups};
      return json(200,{revision:1,groups:body.groups,publication:{state:'waiting',blockers:['Approve both synthetic pages']}});
    }
    if(url.pathname.includes('/pages/')&&url.pathname.endsWith('/decision')) {
      assert.equal(body.expectedRevision,digest);assert.equal(body.evidenceSha256,digest);assert.equal(body.proposedOutputSha256,digest);
      const selected=detail.pages.find(item=>url.pathname.includes(item.id));assert.ok(selected);
      selected.decision=body.decision;selected.decisionActorId=user;selected.feedbackPrompt=body.feedbackPrompt??null;
      let publication;
      if(detail.pages.every(item=>item.decision==='approved')) {
        detail.batches=[{id:batch,total:1,succeeded:0}];publication={state:'failed',code:'synthetic_catalog_offline'};
      }
      return json(200,{id:selected.id,decision:body.decision,...(publication?{publication}:{})});
    }
    if(url.pathname===`/api/workspace/v1/sources/${source}/batches/${batch}/retry`) {
      retries++;const succeeded=retries>1;
      if(succeeded)detail.batches[0].succeeded=1;
      return json(200,{id:batch,attempts:[{state:succeeded?'succeeded':'failed'}],state:succeeded?'succeeded':'failed'});
    }
    if(url.pathname==='/api/workspace/v1/operations/codex-auth/sessions') {
      session={id:login,status:'awaiting_user',verificationUri:'https://auth.openai.com/codex/device',userCode:'SYNTHETIC-ONLY',
        accountFingerprint:null,errorCode:null,requestedAt:now,startedAt:now,expiresAt:now,completedAt:null,updatedAt:now};
      return json(202,{session});
    }
    if(url.pathname===`/api/workspace/v1/operations/codex-auth/sessions/${login}/cancel`) {
      session={...session,status:'cancelled',verificationUri:null,userCode:null,completedAt:now};return json(200,{session});
    }
    throw new Error(`Unexpected synthetic mutation ${url.pathname}`);
  });
  page=await context.newPage();page.setDefaultTimeout(30000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  const select=async(label,option)=>{await page.locator(`[aria-label="${label}"].ant-select .ant-select-selector`).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({hasText:new RegExp(`^${option}$`)}).click();};
  await page.goto(`${origin}/?view=source&source=${source}`);await page.getByText('Catalog fact groups',{exact:true}).waitFor();
  stage='group_dependencies';assert.equal(await page.locator('.source-batch').count(),2);
  await select('Move Blue Route · page 1','Split into new batch');
  await page.getByText('Finish grouping before saving',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Save groups and submit when ready',exact:true}).isDisabled(),true);
  await select('Merge batch 3 into','Merge into batch 1');
  await page.getByText('Finish grouping before saving',{exact:true}).waitFor({state:'hidden'});
  stage='catalog_parent_search';await page.getByLabel('Red Problem · page 2 find parent in RockDB',{exact:true}).click();
  await page.getByRole('dialog').getByLabel('RockDB search query',{exact:true}).fill('Existing Boulder');
  await page.getByRole('button',{name:'Search RockDB',exact:true}).click();
  await page.getByText('Synthetic RockDB unavailable',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Search RockDB',exact:true}).click();
  await page.getByRole('button',{name:'Use Existing Boulder version 3',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Use Wrong Catalog kind version 2',exact:true}).count(),0);
  await page.getByRole('button',{name:'Use Existing Boulder version 3',exact:true}).click();
  assert.equal(await page.getByLabel('Red Problem · page 2 parent Catalog ID',{exact:true}).inputValue(),parent);
  assert.equal(await page.getByLabel('Red Problem · page 2 parent version',{exact:true}).inputValue(),'3');
  await page.locator('.source-batch').first().locator('summary').click();
  await page.getByLabel('Blue Route · page 1 find existing fact in RockDB',{exact:true}).click();
  await page.getByRole('dialog').getByLabel('RockDB search query',{exact:true}).fill('Blue Route');
  await page.getByRole('button',{name:'Search RockDB',exact:true}).click();
  await page.getByRole('button',{name:'Use Blue Route version 7',exact:true}).click();
  assert.equal(await page.getByLabel('Blue Route · page 1 target Catalog ID',{exact:true}).inputValue(),target);
  assert.equal(await page.getByLabel('Blue Route · page 1 target version',{exact:true}).inputValue(),'7');
  checks.push({name:'split/merge preserves source-parent grouping; external parent and Catalog update controls',passed:true});
  checks.push({name:'RockDB search error/retry, wrong-parent exclusion and exact published identity/version selection',passed:true});
  stage='stale_groups';await page.getByRole('button',{name:'Save groups and submit when ready',exact:true}).click();
  await page.getByText('Synthetic stale source; reload',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Save groups and submit when ready',exact:true}).click();
  await page.getByText('Fact groups saved. Approve both synthetic pages',{exact:true}).waitFor();
  const saved=detail.grouping.groups;
  assert.deepEqual(saved.flatMap(group=>group.parents),[{factId:factIds[3],catalogEntityId:parent,catalogVersion:3}]);
  assert.deepEqual(saved.flatMap(group=>group.targets),[{factId:factIds[2],catalogEntityId:target,baseCatalogVersion:7}]);
  checks.push({name:'stale-save rejection, current grouping retry and review-blocked submission feedback',passed:true});
  stage='page_feedback';await page.getByLabel('Feedback for page 1',{exact:true}).fill('Synthetic citation needs a correction');
  await page.getByRole('button',{name:'Send back with feedback',exact:true}).click();
  await page.locator('.source-page-selector button').filter({hasText:/^Page 1 /}).click();
  await page.getByText('Feedback sent',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Approve page',exact:true}).click();
  await page.getByText('Source page 2',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Approve page',exact:true}).click();
  await page.getByText('Submission needs attention',{exact:true}).waitFor();
  checks.push({name:'source-bound reviewer feedback and both page approvals expose failed Catalog receipt',passed:true});
  stage='catalog_retry';await page.getByRole('button',{name:'Retry submission',exact:true}).click();
  await page.getByText('Catalog submission failed again. The attempt is saved for retry.',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Retry submission',exact:true}).click();
  await page.getByText('Submitted to RockDB',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Retry submission',exact:true}).count(),0);
  await page.reload();await page.getByText('Submitted to RockDB',{exact:true}).waitFor();
  checks.push({name:'failed retry, successful receipt, completed controls and retained receipt after reopen',passed:true});
  stage='synthetic_device_controls';await page.locator('.workspace-nav').getByRole('button',{name:'Settings',exact:true}).click();
  await page.getByText('Commissioned subscription ready',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Change ChatGPT account',exact:true}).click();
  await page.getByText('Finish ChatGPT device login',{exact:true}).waitFor();
  await page.getByText('SYNTHETIC-ONLY',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Cancel login',exact:true}).click();
  await page.getByText('Finish ChatGPT device login',{exact:true}).waitFor({state:'hidden'});
  assert.equal(await page.getByRole('button',{name:'Cancel login',exact:true}).count(),0);
  checks.push({name:'synthetic device-login waiting/cancel controls; no actual sign-in or credential access',passed:true});
  assert.deepEqual(errors,[]);
  const result={schemaVersion:'rockingest.controlled-current-ui-regression.v1',checkedAt:new Date().toISOString(),
    syntheticResponses:true,nativeServiceWrites:0,realCodexSignins:0,checks,mutationCount:mutations.length};
  await writeFile(process.env.ROCKINGEST_UI_RECEIPT??'/qualification/current-source-workspace-ui-20260928.json',JSON.stringify(result,null,2)+'\n',{mode:0o600,flag:'wx'});
  console.log(JSON.stringify(result));
} catch(error) {console.error(JSON.stringify({phase:'controlled_current_ui_failed',stage,type:error.name,message:error.message?.slice(0,350)}));process.exitCode=1;}
finally {await browser.close();}
