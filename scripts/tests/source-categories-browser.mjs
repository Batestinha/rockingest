// Exercise the production UI with synthetic API responses; no live service access.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {extname,resolve} from 'node:path';
import {chromium} from '@playwright/test';

const origin='https://rockingest.test',now='2026-11-13T00:00:00Z';
const id=n=>`${String(n).repeat(8)}-${String(n).repeat(4)}-4${String(n).repeat(3)}-8${String(n).repeat(3)}-${String(n).repeat(12)}`;
const categories=[{id:id(4),name:'Topos',description:'',position:0,archived:false,revision:1},
  {id:id(5),name:'Gyms',description:'',position:1,archived:false,revision:1}];
const source=(n,name,section,categoryIds)=>({sourceId:id(n),documentId:null,displayName:name,sourceKind:'web',
  sourceUrl:'https://example.test/',status:section==='reviewed'?'approved':section,activity:'',pendingFacts:0,
  processing:section==='processing',nextCheckAt:null,lastApprovedAt:null,categoryIds,
  progress:{capture:{state:'complete',pages:1,totalPages:1,discoveredPages:1,bytesReceived:0},
    extraction:{completed:1,total:1},verification:{completed:section==='processing'?0:1,total:1},presentation:{completed:1,total:1},
    facts:{ready:section==='ready_for_review'?1:0,awaitingVerification:section==='processing'?1:0,reviewed:section==='reviewed'?1:0},
    automatedComplete:section!=='processing',activity:'',lastProgressAt:null,remaining:[],issues:[]}});
const sources=[source(1,'Processing fixture','processing',[]),source(2,'Review fixture','ready_for_review',[id(4)]),
  source(3,'Decided fixture','reviewed',[id(5)])];
const sectionOf=row=>row.processing?'processing':row.progress.facts.ready?'ready_for_review':'reviewed';
const matches=(row,category)=>!category||category==='uncategorised'?!category||!row.categoryIds.length:row.categoryIds.includes(category);
const browser=await chromium.launch({headless:true,args:['--disable-dev-shm-usage']});
let stage='start';
try{
  const context=await browser.newContext({viewport:{width:1365,height:900}});
  await context.addCookies([{name:'__Host-topomare-csrf',value:'synthetic-only',domain:'rockingest.test',path:'/',secure:true}]);
  await context.addInitScript(()=>localStorage.setItem('topomare-ui-preferences-v1',JSON.stringify({version:1,theme:'light',language:'en'})));
  const mutations=[],errors=[];
  await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.origin!==origin)return route.abort();
    const json=(status,body)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
    if(request.method()==='GET'){
      if(url.pathname==='/api/v1/auth/session')return json(200,{authenticated:true,user:{id:id(9),displayName:'Category reviewer'}});
      if(url.pathname.endsWith('-authorization')){
        const grant=url.pathname.split('/').at(-1).replace('-authorization','');
        return json(200,{schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',
          permissionKey:`climbing_ingest.${({operation:'operate',configuration:'configure'})[grant]??grant}`,topomareUserId:id(9),accountStatus:'ACTIVE'});
      }
      if(url.pathname.endsWith('/source-categories'))return json(200,{items:categories});
      if(url.pathname.endsWith('/categories')){const row=sources.find(row=>url.pathname.includes(row.sourceId));assert.ok(row);return json(200,{sourceId:row.sourceId,categoryIds:row.categoryIds});}
      if(url.pathname.endsWith('/sources-overview/v2')){
        assert.equal(url.searchParams.get('categories'),'1');
        const section=url.searchParams.get('section'),rows=sources.filter(row=>sectionOf(row)===section);
        const chosen=rows.filter(row=>matches(row,url.searchParams.get('category')));
        return json(200,{schemaVersion:2,observedAt:now,host:{state:'idle',observedAt:now},items:chosen,total:chosen.length,pollAfterMs:30000,
          categories,categoryCounts:Object.fromEntries(['uncategorised',...categories.map(item=>item.id)].map(key=>[key,rows.filter(row=>matches(row,key)).length])),
          sections:{processing:1,ready_for_review:1,reviewed:1,pending:0}});
      }
      if(url.pathname.endsWith('/processing-activity'))return json(200,{schemaVersion:1,observedAt:now,paused:false,calls:[]});
      if(url.pathname.startsWith('/api/'))return json(403,{error:'unused_fixture_endpoint'});
      const dist=resolve('apps/web/dist'),path=resolve(dist,url.pathname==='/'?'index.html':url.pathname.slice(1));
      assert.ok(path.startsWith(dist+'/'));
      return route.fulfill({status:200,body:await readFile(path),contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css'})[extname(path)]??'application/octet-stream'});
    }
    assert.equal(request.method(),'PUT');
    const body=request.postDataJSON();mutations.push({path:url.pathname,body});
    assert.equal(request.headers()['x-topomare-csrf'],'synthetic-only');
    assert.ok(!('userId' in body)&&!('submittedByUserId' in body));
    if(url.pathname.includes('/source-categories/')){
      const key=url.pathname.split('/').at(-1),current=categories.find(item=>item.id===key);
      assert.equal(body.expectedRevision,current?.revision??null);
      const {expectedRevision,...input}=body;
      const saved={id:key,...input,revision:(current?.revision??0)+1};
      if(current)Object.assign(current,saved);else categories.push(saved);
      return json(200,saved);
    }
    if(url.pathname.endsWith('/categories')){
      const row=sources.find(row=>url.pathname.includes(row.sourceId));assert.ok(row);
      assert.deepEqual(body.expectedCategoryIds,row.categoryIds);row.categoryIds=body.categoryIds;
      return json(200,{sourceId:row.sourceId,categoryIds:row.categoryIds});
    }
    throw Error(`Unexpected fixture write ${url.pathname}`);
  });
  const page=await context.newPage();page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
  const option=label=>page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').getByText(label,{exact:true});
  const filter=()=>page.locator('.ant-tabs-tabpane-active .source-category-filter');
  const selectFilter=async label=>{await filter().locator('.ant-select-selector').click();await option(label).click();await page.locator('.ant-select-dropdown:visible').waitFor({state:'hidden'});};
  await page.goto(origin);await page.getByRole('article',{name:'Processing fixture',exact:true}).waitFor();
  assert.equal(await page.getByRole('tab').count(),3);
  assert.ok((await page.getByRole('tab',{name:'Processing 1',exact:true}).boundingBox()).y<(await filter().boundingBox()).y);
  stage='create arbitrary category';
  await filter().getByRole('button',{name:'Manage categories',exact:true}).click();
  await page.getByRole('button',{name:'Add category',exact:true}).click();
  await page.getByLabel('Category name',{exact:true}).fill('Climbing clubs');
  await page.getByLabel('Category description',{exact:true}).fill('Membership and activities');
  await page.getByRole('button',{name:'Save category',exact:true}).click();
  await page.getByRole('button',{name:'Edit category Climbing clubs',exact:true}).waitFor();
  const club=categories.find(item=>item.name==='Climbing clubs');assert.ok(club);
  await page.getByRole('dialog').getByRole('button',{name:'Close',exact:true}).click();
  stage='assign and filter';
  await page.getByRole('button',{name:'Processing details for Processing fixture',exact:true}).click();
  const editor=page.locator('.source-category-editor');
  stage='keep an explicitly empty category selection';
  await editor.getByText('Sources are categorised automatically. Saving here keeps your selection, including no categories.',{exact:true}).waitFor();
  await Promise.all([page.waitForResponse(response=>response.url().includes('/overview')&&response.request().method()==='GET'),
    page.waitForResponse(response=>response.url().endsWith('/categories')&&response.request().method()==='PUT'),
    editor.getByRole('button',{name:'Save categories',exact:true}).click()]);
  await page.waitForFunction(()=>!document.querySelector('.source-category-editor .ant-btn-loading'));
  assert.deepEqual(mutations.at(-1).body,{categoryIds:[],expectedCategoryIds:[]});
  await page.getByRole('article',{name:'Processing fixture',exact:true}).waitFor();
  if(!await editor.count())await page.getByRole('button',{name:'Processing details for Processing fixture',exact:true}).click();
  stage='assign and filter';
  await editor.locator('.ant-select-selector').click();await option('Climbing clubs').click();await page.keyboard.press('Escape');
  await editor.getByRole('button',{name:'Save categories',exact:true}).click();
  await page.locator('.source-row-name .ant-tag').getByText('Climbing clubs',{exact:true}).waitFor();
  await selectFilter('Climbing clubs (1)');
  await page.getByRole('article',{name:'Processing fixture',exact:true}).waitFor();
  await page.getByRole('tab',{name:'Processing 1',exact:true}).waitFor();
  stage='processing states keep independent filters';
  await page.getByRole('tab',{name:'Processed, ready for review 1',exact:true}).click();
  await filter().getByText('All categories (1)',{exact:true}).waitFor();
  await selectFilter('Topos (1)');await page.getByRole('article',{name:'Review fixture',exact:true}).waitFor();
  await page.getByRole('tab',{name:'Processing 1',exact:true}).click();
  await filter().getByText('Climbing clubs (1)',{exact:true}).waitFor();
  await page.reload();await filter().getByText('Climbing clubs (1)',{exact:true}).waitFor();
  stage='rename and archive retain membership';
  await filter().getByRole('button',{name:'Manage categories',exact:true}).click();
  await page.getByRole('button',{name:'Edit category Climbing clubs',exact:true}).click();
  await page.getByLabel('Category name',{exact:true}).fill('Clubs and associations');
  await page.getByRole('switch',{name:'Archived category',exact:true}).click();
  await page.getByRole('button',{name:'Save category',exact:true}).click();
  await page.getByRole('button',{name:'Edit category Clubs and associations',exact:true}).waitFor();
  await page.getByRole('dialog').getByRole('button',{name:'Close',exact:true}).click();
  await filter().getByText('Clubs and associations (archived) (1)',{exact:true}).waitFor();
  assert.deepEqual(sources[0].categoryIds,[club.id]);
  await selectFilter('Gyms (0)');await page.getByText('No sources in this category and processing state',{exact:true}).waitFor();
  await selectFilter('Clubs and associations (archived) (1)');
  stage='mobile layout';
  await page.setViewportSize({width:390,height:844});await page.getByRole('article',{name:'Processing fixture',exact:true}).waitFor();
  if(process.env.CATEGORY_SCREENSHOT)await page.screenshot({path:process.env.CATEGORY_SCREENSHOT,fullPage:true});
  const overflow=await page.evaluate(()=>({width:document.documentElement.scrollWidth,viewport:window.innerWidth,
    elements:[...document.querySelectorAll('body *')].filter(element=>{const rect=element.getBoundingClientRect();return rect.width&&rect.right>window.innerWidth+1&&getComputedStyle(element).visibility!=='hidden';})
      .slice(0,12).map(element=>({tag:element.tagName,class:element.className,width:element.getBoundingClientRect().width}))}));
  assert.ok(overflow.width<=overflow.viewport,`mobile page must not overflow: ${JSON.stringify(overflow)}`);
  assert.deepEqual(errors,[]);
  assert.equal(mutations.length,4);
  console.log(JSON.stringify({passed:true,checks:['status-first hierarchy','create arbitrary category','manual empty override','assign source','filter and per-state persistence','rename and archive','empty state','mobile layout'],mutations:mutations.length}));
}catch(error){console.error(JSON.stringify({stage,error:error.message}));process.exitCode=1;}
finally{await browser.close();}
