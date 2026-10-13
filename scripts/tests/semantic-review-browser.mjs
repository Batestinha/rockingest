// Read-only UI qualification using an exported workspace and its original page
// images. Platform grants are simulated; no request reaches a live service.
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {extname,resolve} from 'node:path';
const {chromium}=createRequire('/app/package.json')('@playwright/test');
const workspace=JSON.parse(await readFile(process.env.QUALITY_WORKSPACE??'/audit/expected-workspace.json','utf8'));
const output=process.env.QUALITY_SCREENSHOT??'/audit/semantic-review.png';
const origin='https://rockingest.topomare.de',user='11111111-1111-4111-8111-111111111111';
const boulder=workspace.subjects.find(s=>s.kind==='boulder'&&s.sourceLabel==='S');
const logical=workspace.subjects.find(s=>s.name==='Logical Progression');
const traseiro=workspace.subjects.find(s=>s.name==='Traseiro');
assert.ok(boulder&&logical&&traseiro,'required source entries are present');
assert.equal(logical.parentKey,boulder.key);assert.equal(traseiro.parentKey,boulder.key);
const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/chromium',args:['--disable-dev-shm-usage']});
const errors=[],mutations=[];
try{
  const context=await browser.newContext({viewport:{width:1745,height:1038}});
  await context.addInitScript(()=>localStorage.setItem('topomare-ui-preferences-v1',JSON.stringify({version:1,theme:'dark',language:'en'})));
  await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.origin!==origin)return route.abort();
    if(request.method()!=='GET'){mutations.push(url.pathname);return route.abort();}
    const json=body=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
    if(url.pathname==='/api/v1/auth/session')return json({authenticated:true,user:{id:user,displayName:'UI qualification'}});
    if(url.pathname.endsWith('-authorization')){
      const grant=url.pathname.split('/').at(-1).replace('-authorization','');
      return json({schemaVersion:1,authorized:true,applicationKey:'climbing-ingest',
        permissionKey:`climbing_ingest.${({operation:'operate',configuration:'configure',submission:'submit'})[grant]??grant}`,
        topomareUserId:user,accountStatus:'ACTIVE'});
    }
    if(url.pathname===`/api/workspace/v1/sources/${workspace.sourceId}/facts`)return json(workspace);
    const imagePage=workspace.pages.find(p=>p.imageUrl===url.pathname);
    if(imagePage)return route.fulfill({status:200,contentType:'image/png',body:await readFile(`/audit/expected-page-${imagePage.pageNumber}.png`)});
    if(url.pathname.startsWith('/api/'))throw new Error(`Unexpected API read: ${url.pathname}`);
    const dist='/app/apps/web/dist',path=resolve(dist,url.pathname==='/'?'index.html':url.pathname.slice(1));
    assert.ok(path.startsWith(dist+'/'));
    return route.fulfill({status:200,body:await readFile(path),contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css'})[extname(path)]??'application/octet-stream'});
  });
  const page=await context.newPage();page.on('pageerror',error=>errors.push(error.message));
  await page.goto(`${origin}/?view=source&source=${workspace.sourceId}`);
  await page.getByRole('heading',{name:workspace.displayName}).waitFor();
  await page.locator('.source-page-navigation .ant-select-selector').click();
  // Full guides virtualize options; page 12 need not be mounted initially.
  const targetIndex=[...workspace.pages].sort((a,b)=>a.pageNumber-b.pageNumber).findIndex(p=>p.pageNumber===12);
  assert.ok(targetIndex>=0);
  const picker=page.locator('.source-page-navigation input[role="combobox"]');
  for(let index=0;index<targetIndex;index++)await picker.press('ArrowDown');
  await picker.press('Enter');
  const parent=page.locator(`article[data-subject-key="${boulder.key}"]`);
  assert.equal(await parent.locator(`.adaptive-fact-children article[data-subject-key="${logical.key}"]`).count(),1);
  assert.equal(await parent.locator(`.adaptive-fact-children article[data-subject-key="${traseiro.key}"]`).count(),1);
  const child=parent.locator(`article[data-subject-key="${logical.key}"]`);
  await child.locator('.adaptive-row-title').click();
  await page.getByRole('img',{name:'Captured source page 12',exact:true}).waitFor();
  await page.locator('.source-fact-highlight').first().waitFor();
  assert.ok((await child.innerText()).includes("start can't be done"),'the qualification remains visible');
  const boxes=await page.locator('.source-fact-highlight').evaluateAll(nodes=>nodes.map(n=>{
    const r=n.getBoundingClientRect(),s=getComputedStyle(n);return {x:r.x,y:r.y,height:r.height,width:r.width,border:s.borderTopWidth,outline:s.outlineWidth};
  }));
  assert.ok(boxes.length>0&&boxes.length<12,'highlights are grouped by line');
  assert.ok(boxes.every(b=>b.height>12&&b.border==='0px'&&b.outline==='1px'),'outline has usable height and lies outside text');
  for(const [index,a] of boxes.entries())for(const b of boxes.slice(index+1))assert.ok(
    Math.min(a.x+a.width,b.x+b.width)<=Math.max(a.x,b.x)||Math.min(a.y+a.height,b.y+b.height)<=Math.max(a.y,b.y),
    'row selection does not stack outlines through another fact’s text');
  await page.screenshot({path:output,fullPage:true});
  await page.getByPlaceholder('Search subjects and facts').fill('Logical Progression');
  assert.equal(await parent.count(),1);assert.equal(await child.count(),1);
  assert.equal(await parent.locator(`article[data-subject-key="${traseiro.key}"]`).count(),0);
  await page.setViewportSize({width:390,height:844});
  assert.equal(await child.count(),1);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'mobile layout stays within viewport');
  assert.deepEqual(errors,[]);assert.deepEqual(mutations,[]);
  const result={workspace:workspace.sourceId,checkedAt:new Date().toISOString(),checks:['nested children','full description','line highlight padding','parent retained during search','mobile viewport'],highlightBoxes:boxes,liveMutations:0};
  await writeFile(output+'.json',JSON.stringify(result,null,2)+'\n');
  console.log(JSON.stringify(result));
}catch(error){
  for(const context of browser.contexts())for(const page of context.pages()){
    await page.screenshot({path:output+'.failure.png',fullPage:true});
    console.error((await page.locator('body').innerText()).slice(0,3500));
    console.error(await page.locator('.source-page-navigation').innerHTML().catch(()=>''));
  }
  throw error;
}finally{await browser.close();}
