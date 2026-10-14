// Uses isolated lifecycle-test exports. Every request is intercepted; no live
// service, agent, user review or source record can be changed by this check.
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {extname,resolve} from 'node:path';
const {chromium,expect}=createRequire('/app/package.json')('@playwright/test');
const directory=process.env.QUALITY_DIRECTORY??'/tmp';
const fixtures=Object.fromEntries(await Promise.all(['pt','en'].map(async language=>[
  language,JSON.parse(await readFile(`${directory}/guidebook-workspace-${language}.json`,'utf8'))
])));
const progress=JSON.parse(await readFile(`${directory}/guidebook-progress.json`,'utf8'));
const origin='https://rockingest.topomare.de',user='11111111-1111-4111-8111-111111111111';
const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/chromium',args:['--disable-dev-shm-usage']});
const errors=[],mutations=[],measurements=[];
async function setup(width){
  const context=await browser.newContext({viewport:{width,height:900},reducedMotion:'reduce'});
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
    if(url.pathname===`/api/workspace/v1/sources/${fixtures.en.sourceId}/facts`)return json(fixtures[url.searchParams.get('language')??'en']);
    if(url.pathname==='/api/workspace/v1/sources-overview/v2')return json(progress.overview);
    if(url.pathname.endsWith('/processing-history'))return json(progress.history);
    if(url.pathname.includes('/processing-history/'))return json(progress.changes[url.pathname.split('/').at(-1)]);
    if(url.pathname.startsWith('/api/')){errors.push(`Unexpected API read: ${url.pathname}`);return route.abort();}
    const dist='/app/apps/web/dist',path=resolve(dist,url.pathname==='/'?'index.html':url.pathname.slice(1));
    assert.ok(path.startsWith(dist+'/'));
    return route.fulfill({status:200,body:await readFile(path),contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css'})[extname(path)]??'application/octet-stream'});
  });
  const page=await context.newPage();page.on('pageerror',error=>errors.push(error.message));
  await page.goto(`${origin}/?view=source&source=${fixtures.en.sourceId}`);
  await expect(page.getByRole('heading',{name:'Guide',exact:true})).toBeVisible();
  await expect(page.getByText('2 guidebook pages',{exact:true})).toBeVisible();
  return {page,context};
}
async function fit(page,label){
  const viewport=page.locator('.source-page-viewport:visible');
  await expect(viewport).toBeVisible();
  await expect.poll(async()=>viewport.evaluate(node=>{
    const image=node.querySelector('img');return image?Math.abs(image.getBoundingClientRect().width-node.clientWidth):Infinity;
  })).toBeLessThan(2);
  const measured=await viewport.evaluate(node=>({viewport:node.clientWidth,image:node.querySelector('img').getBoundingClientRect().width,scrollWidth:node.scrollWidth}));
  assert.ok(measured.scrollWidth<=measured.viewport+1,'default fit width has no horizontal overflow');
  measurements.push({label,...measured});
}
async function noOverflow(page){
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'layout stays within the viewport');
}
try{
  const {page,context}=await setup(1440);
  await expect(page.locator('.source-page-navigation')).toContainText('1 · welcome');
  await fit(page,'desktop welcome');
  assert.equal(await page.locator('.source-page-viewport').evaluate(node=>node.scrollTop),0);
  await page.locator('.adaptive-row-title').first().click();
  await expect(page.locator('.source-fact-highlight').first()).toBeVisible();
  await fit(page,'selected fact retains default width');
  await page.getByRole('button',{name:'Zoom in',exact:true}).click();
  const zoom=await page.locator('.source-zoom').textContent();
  await page.setViewportSize({width:1360,height:900});
  await expect(page.locator('.source-zoom')).toHaveText(zoom);
  await page.getByRole('button',{name:'Contents',exact:true}).click();
  await page.locator('.ant-drawer-open .ant-tree-title').filter({hasText:'Moedinhas'}).last().click();
  await expect(page.locator('.source-page-navigation')).toContainText('2 · Moedinhas');
  await fit(page,'next guidebook page');
  await page.getByRole('button',{name:'Previous page',exact:true}).click();
  await expect(page.locator('.source-zoom')).toHaveText(zoom);
  await page.getByRole('button',{name:'Fit width',exact:true}).click();
  await fit(page,'explicit fit width');
  await page.locator('.guidebook-navigation .ant-select-selector').click();
  await page.getByTitle('Português',{exact:true}).click();
  await expect(page.locator('.source-page-navigation')).toContainText('1 · welcome');
  const ptId=fixtures.pt.guidebook.document.pages[0].id;
  await expect(page.locator('.source-page-surface:visible')).toHaveAttribute('data-evidence-page',ptId);
  await expect(page.locator('.adaptive-row-title')).toHaveCount(1);
  await fit(page,'Portuguese edition');
  assert.equal(await page.locator('.source-page-viewport').evaluate(node=>node.scrollTop),0,'a new edition opens at the top of its first page');
  await noOverflow(page);
  await page.screenshot({path:`${directory}/guidebook-desktop.png`,fullPage:true});
  await context.close();
  for(const width of [390,320]){
    const {page,context}=await setup(width);
    await noOverflow(page);
    await page.screenshot({path:`${directory}/guidebook-mobile-${width}-facts.png`,fullPage:true});
    await page.getByRole('button',{name:'View source',exact:true}).click();
    await fit(page,`mobile ${width}`);
    await expect.poll(async()=>page.locator('.focused-source .ant-drawer-content-wrapper').evaluate(node=>Math.abs(node.getBoundingClientRect().top))).toBeLessThan(1);
    await noOverflow(page);
    await expect(page.getByRole('button',{name:'Back to facts',exact:true})).toBeVisible();
    const backBox=await page.getByRole('button',{name:'Back to facts',exact:true}).boundingBox();
    assert.ok(backBox.y>=0&&backBox.y+backBox.height<=901,'mobile controls remain on screen');
    await page.screenshot({path:`${directory}/guidebook-mobile-${width}-evidence.png`,fullPage:true});
    await page.getByRole('button',{name:'Back to facts',exact:true}).click();
    await page.locator('.adaptive-row-title').first().click();
    await expect(page.locator('.source-fact-highlight').first()).toBeVisible();
    await fit(page,`mobile ${width} selected fact`);
    await page.getByRole('button',{name:'Back to facts',exact:true}).click();
    await page.goto(origin+'/?view=sources');
    await expect(page.locator('.processing-source-card')).toHaveCount(1);
    await expect(page.locator('.processing-stage')).toHaveCount(5);
    await expect(page.getByText('Pages ready for review',{exact:true})).toBeVisible();
    await noOverflow(page);
    await page.screenshot({path:`${directory}/guidebook-mobile-${width}-progress.png`,fullPage:true});
    await page.getByRole('button',{name:'Processing history',exact:true}).click();
    await expect(page.locator('.processing-history-list>li')).toHaveCount(25);
    const changedIndex=progress.history.items.filter(entry=>entry.hasChanges).findIndex(entry=>progress.changes[entry.id]?.items.length);
    assert.ok(changedIndex>=0,'the fixture contains a recorded correction');
    await page.getByText('Inspect before and after',{exact:true}).nth(changedIndex).click();
    await expect(page.locator('.processing-change').first()).toBeVisible();
    await noOverflow(page);
    await page.screenshot({path:`${directory}/guidebook-mobile-${width}-history.png`,fullPage:true});
    await context.close();
  }
  assert.deepEqual(errors,[]);assert.deepEqual(mutations,[]);
  const result={checkedAt:new Date().toISOString(),measurements,liveMutations:0,
    checks:['welcome first','consecutive page navigation','verified contents','language edition evidence','shared fact displayed once',
      'fit width by default','manual zoom preserved','mobile evidence and fact selection','five-stage progress','recorded correction diffs','no horizontal overflow']};
  await writeFile(`${directory}/guidebook-browser-result.json`,JSON.stringify(result,null,2)+'\n');
  console.log(JSON.stringify(result));
}catch(error){
  for(const context of browser.contexts())for(const page of context.pages()){
    await page.screenshot({path:`${directory}/guidebook-browser-failure.png`,fullPage:true}).catch(()=>{});
    console.error((await page.locator('body').innerText()).slice(0,4500));
  }
  throw error;
}finally{await browser.close();}
