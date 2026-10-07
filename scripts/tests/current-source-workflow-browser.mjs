// Controlled current UI states. No native source, identity or approval writes.
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {extname,resolve} from 'node:path';
const {chromium}=createRequire('/app/package.json')('@playwright/test');
const origin='https://rockingest.topomare.de';
const id=n=>`${n.repeat(8)}-${n.repeat(4)}-4${n.repeat(3)}-8${n.repeat(3)}-${n.repeat(12)}`;
const user=id('1'),source=id('2'),document=id('3'),cycle=id('4'),pageIds=[id('5'),id('6')],revision=id('7'),jobId=id('8');
const now='2026-09-28T00:00:00Z',digest='a'.repeat(64);
const detail={source:{kind:'file',id:source,displayName:'Synthetic workflow.pdf',documentId:document,
  currentDocumentId:document,monitorState:null,snapshotStatus:null,latestCheckStatus:null,latestCheckError:null},
  cycle:{id:cycle,state:'active',runStatus:'processing',createdAt:now},cycles:[{id:cycle,state:'active',runStatus:'processing',createdAt:now}],
  currentCycleId:cycle,copyReady:false,workflowBlockers:['Processing and automated review are still running'],issues:[],coverageIssues:[],revision:digest,
  ingestion:{completedPages:12,totalPages:121,checkpointAt:now},
  pages:pageIds.map((id,index)=>({id,pageNumber:index+1,sourceUrl:null,text:`Synthetic page ${index+1}`,imageUrl:null,
    sourceTables:[],evidenceSha256:digest,proposedOutputSha256:digest,decision:'pending',feedbackPrompt:null,
    decisionActorId:null,facts:[],unresolvedFacts:[]})),timeline:[],snapshots:[],snapshotTotal:0,batches:[],grouping:null,purgeReceipt:null,retired:null,
  readiness:{ready:false,processing:true,blockers:['Processing'],publishableCount:0}};
const topo={enabled:true,documentId:document,sourceKind:'pdf',sourceSha256:digest,sourceEvidenceSha256:digest,
  extractionReady:false,pages:pageIds.map((id,index)=>({id,pageNumber:index+1,imageRegions:[]})),revisionId:null,reviewSetSha256:null,
  reviewStatus:'pending',ready:false,exportReady:false,blockers:['Source capture or ingestion run is incomplete'],
  job:null,issues:[],imageAssessments:[],receipt:null,units:[],records:[],approvedRevisions:[]};
const checks=[],mutations=[];let stage='launch';
const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/chromium'});
try {
  const context=await browser.newContext();
  await context.addCookies([{name:'__Host-topomare-csrf',value:'synthetic-ui-only',domain:'rockingest.topomare.de',path:'/',secure:true}]);
  await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());if(url.origin!==origin)return route.abort();
    const json=(status,body)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
    if(request.method()!=='GET') {
      assert.equal(url.pathname,`/api/workspace/v1/documents/${document}/topo-records/rebuild`);
      const body=request.postDataJSON();assert.deepEqual(Object.keys(body),['requestId']);mutations.push({path:url.pathname,body});
      topo.job={id:jobId,state:'queued',completedPages:0,totalPages:2,attemptCount:0,errorCode:null};
      topo.blockers=['Topo extraction is queued (0/2 pages)'];return json(202,{job:topo.job});
    }
    if(url.pathname==='/api/v1/auth/session')return json(200,{authenticated:true,user:{id:user,displayName:'Synthetic Reviewer'}});
    if(url.pathname.endsWith('-authorization')) {
      const grant=url.pathname.split('/').at(-1).replace('-authorization','');
      return json(200,{schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',
        permissionKey:`climbing_ingest.${({operation:'operate',configuration:'configure'})[grant]??grant}`,
        topomareUserId:user,accountStatus:'ACTIVE'});
    }
    if(url.pathname===`/api/workspace/v1/sources/${source}/detail`)return json(200,detail);
    if(url.pathname===`/api/workspace/v1/documents/${document}/topo-records`)return json(200,topo);
    if(url.pathname.endsWith('/image'))return route.fulfill({status:200,contentType:'image/png',
      body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6JxkAAAAASUVORK5CYII=','base64')});
    if(url.pathname.startsWith('/api/'))throw new Error(`Unexpected synthetic read ${url.pathname}`);
    const dist='/app/apps/web/dist',path=resolve(dist,url.pathname==='/'?'index.html':url.pathname.slice(1));assert.ok(path.startsWith(`${dist}/`));
    return route.fulfill({status:200,body:await readFile(path),contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css'})[extname(path)]??'application/octet-stream'});
  });
  const page=await context.newPage();page.setDefaultTimeout(30000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  stage='preparation';await page.goto(`${origin}/?view=source&source=${source}`);
  await page.getByText('12 of 121 pages prepared',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Approve page',exact:true}).count(),0);
  assert.equal(await page.getByText('Copying prepared source to RockDB',{exact:true}).count(),0);
  await page.getByText('Facts appear after source processing and automated extraction',{exact:true}).waitFor();
  checks.push({name:'durable preparation count, truthful pending facts and no premature approval or Catalog copy',passed:true});
  stage='page_navigation';await page.locator('.source-page-selector button').filter({hasText:/^Page 2 /}).click();
  assert.equal(new URL(page.url()).searchParams.get('page'),pageIds[1]);
  await page.reload();await page.getByText('Source page 2',{exact:true}).waitFor();
  await page.locator('.source-page-selector button').filter({hasText:/^Page 1 /}).click();
  await page.goBack();await page.getByText('Source page 2',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Processing history',exact:true}).click();
  assert.equal(new URL(page.url()).searchParams.get('tab'),'history');
  await page.reload();await page.getByText('Recorded events cannot be edited',{exact:true}).waitFor();
  checks.push({name:'selected source page, Back and history tab survive native URL navigation and refresh',passed:true});
  stage='incomplete_source';await page.getByRole('button',{name:'Open topo workspace',exact:true}).click();
  await page.getByRole('button',{name:'Start extraction',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Start extraction',exact:true}).isDisabled(),true);
  await page.getByText('Source preparation in progress',{exact:true}).waitFor();
  assert.equal(await page.getByText('Review pending',{exact:true}).count(),0);
  assert.equal(await page.getByRole('button',{name:'Approve immutable export',exact:true}).count(),0);
  checks.push({name:'incomplete original source disables extraction and exposes preparation instead of completed review',passed:true});
  stage='start_and_running';topo.extractionReady=true;topo.blockers=['Source inventory and records have not been built'];
  await page.reload();await page.getByText('Extraction not started',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Start extraction',exact:true}).click();
  await page.getByText('Extraction in progress',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Rebuild from source',exact:true}).isDisabled(),true);
  assert.equal(mutations.length,1);
  checks.push({name:'explicit extraction queues one bounded request and cannot start a duplicate active job',passed:true});
  stage='review_gate';topo.job={...topo.job,state:'succeeded',completedPages:2};topo.revisionId=revision;topo.reviewSetSha256=digest;
  topo.receipt={counts:{routeRows:1,verifiedRoutes:1}};topo.blockers=['A source-bound page image check is required'];
  topo.issues=[{code:'visual_verification_required',pageId:pageIds[0],message:'Inspect the source image',sha256:digest},
    {code:'image_unresolved',pageId:pageIds[1],field:'0',message:'Inspect page 2 captured image',sha256:'b'.repeat(64)}];
  await page.reload();await page.getByText('Needs source review',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Approve immutable export',exact:true}).count(),0);
  await page.getByLabel('Page image review note',{exact:true}).waitFor();
  checks.push({name:'model completion exposes source review and keeps approval blocked by an unresolved page check',passed:true});
  stage='issue_page_navigation';await page.getByLabel('Page image review note',{exact:true}).fill('Synthetic note for page 1');
  await page.getByRole('button',{name:'Assess image',exact:true}).click();
  await page.getByText('Assess image region 0',{exact:true}).waitFor();
  assert.equal(new URL(page.url()).searchParams.get('page'),pageIds[1]);
  assert.equal(await page.getByLabel('Page image review note',{exact:true}).inputValue(),'');
  await page.getByRole('button',{name:'Cancel',exact:true}).click();
  checks.push({name:'issue action opens its exact source page in the URL and clears notes from the previous page',passed:true});
  stage='ready_for_approval';topo.ready=true;topo.blockers=[];topo.issues=[];
  await page.reload();await page.getByRole('button',{name:'Approve immutable export',exact:true}).waitFor();
  assert.equal(await page.getByRole('link',{name:'Download versioned JSON',exact:true}).count(),0);
  checks.push({name:'fully reviewed but unapproved revision offers approval and withholds download',passed:true});
  stage='approved_and_rebuild_cancel';topo.reviewStatus='approved';topo.exportReady=true;
  topo.approvedRevisions=[{revisionId:revision,artifactSha256:digest,createdAt:now}];
  await page.reload();await page.getByRole('link',{name:'Download versioned JSON',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Approve immutable export',exact:true}).count(),0);
  await page.getByRole('button',{name:'Rebuild from source',exact:true}).click();
  await page.getByText('A new extraction needs its own review and approval. Existing approved downloads remain available.',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Cancel',exact:true}).click();assert.equal(mutations.length,1);
  checks.push({name:'approved download, retained revision and cancelled rebuild preserve the completed result',passed:true});
  stage='changed_source';topo.ready=false;topo.exportReady=false;topo.blockers=['Source evidence changed; rebuild the record revision'];
  await page.reload();await page.getByText('Approved revision · current source check blocked',{exact:true}).waitFor();
  assert.equal(await page.getByRole('link',{name:'Download versioned JSON',exact:true}).count(),0);
  await page.getByRole('link',{name:'Download',exact:true}).waitFor();
  checks.push({name:'changed source blocks the current download while retaining the immutable prior download',passed:true});
  stage='rockdb_source_receipt';detail.cycle.runStatus='completed';detail.ingestion.completedPages=121;
  detail.readiness.processing=false;detail.workflowBlockers=[];detail.copyReady=true;
  detail.topo={state:'completed',revisionId:revision,revisionCurrent:true,reviewStatus:'approved',recordCount:1,routeRows:1,issueCount:0,job:null};
  const receipt={contract:'topomare.rockdb.source-copy.v1',sourceDocumentId:document,sha256:digest,sizeBytes:807838,
    objectKey:`source-copies/objects/${digest}`,verifiedAt:now,receiptSha256:'c'.repeat(64)};
  detail.timeline=[{id:source,kind:'input_captured',at:now,details:{sha256:digest}},
    {id:cycle,kind:'source_copied',at:now,details:receipt}];
  await page.goto(`${origin}/?view=source&source=${source}`);
  await page.getByText('Source copy verified',{exact:true}).waitFor();
  await page.getByText(`Receipt SHA-256 ${receipt.receiptSha256}`,{exact:true}).waitFor();
  await page.getByText('0 of 0 Catalog proposals submitted in recorded batches',{exact:true}).waitFor();
  await page.getByText('Catalog proposal pending. Topo export approval is recorded; a reviewed Catalog proposal is required for RockDB publication.',{exact:true}).waitFor();
  detail.timeline[1].details={...receipt,sourceDocumentId:source};
  await page.reload();await page.getByText('Source copy verified',{exact:true}).waitFor();
  assert.equal(await page.getByText(`Receipt SHA-256 ${receipt.receiptSha256}`,{exact:true}).count(),0);
  checks.push({name:'selected-source RockDB receipt is shown separately from topo approval and no Catalog proposal is invented',passed:true});
  assert.deepEqual(errors,[]);
  const result={schemaVersion:'rockingest.controlled-source-workflow-ui.v1',checkedAt:new Date().toISOString(),
    syntheticResponses:true,nativeServiceWrites:0,checks,syntheticExtractionRequests:mutations.length};
  await writeFile(process.env.ROCKINGEST_UI_RECEIPT??'/qualification/current-source-workflow-ui-20260928.json',JSON.stringify(result,null,2)+'\n',{mode:0o600,flag:'wx'});
  console.log(JSON.stringify(result));
} catch(error) {console.error(JSON.stringify({phase:'controlled_source_workflow_failed',stage,type:error.name,message:error.message?.slice(0,400)}));process.exitCode=1;}
finally {await browser.close();}
