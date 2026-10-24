/** Read-only journey over a disposable copy of production (see readonly-stack/run.sh).
 * Every non-GET request is aborted and reported: the browser can neither approve,
 * submit nor change anything, even in the copy. Real API, engine and evidence. */
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {writeFile} from 'node:fs/promises';

const require=createRequire('/checkout/package.json');
const {chromium}=require('@playwright/test');
const origin='https://rockingest.topomare.de';
const output=process.env.QA_UI_OUTPUT_DIR??'/tmp';
// Opening Settings refreshes each account's model catalog; that request is expected.
const expectedWrites=[/^POST \/api\/workspace\/v1\/agent-connections\/[0-9a-f-]+\/model-catalog\/refresh$/u];
const slowReviewMs=Number(process.env.QA_SLOW_REVIEW_MS??15000);
const browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH??'/usr/bin/chromium',
  args:['--no-sandbox','--host-resolver-rules=MAP rockingest.topomare.de tls','--ignore-certificate-errors']});
const report={sources:[],writes:[],errors:[],failures:[]};

async function session(width,language){
  const context=await browser.newContext({viewport:{width,height:1000}});
  await context.addInitScript(value=>localStorage.setItem('topomare-ui-preferences-v1',value),
    JSON.stringify({version:1,theme:'dark',language}));
  await context.route('**/*',route=>{
    const request=route.request(),path=new URL(request.url()).pathname;
    if(request.method()==='GET'||request.method()==='HEAD')return route.continue();
    report.writes.push(`${request.method()} ${path}`);return route.abort();
  });
  const page=await context.newPage();
  page.on('pageerror',error=>report.errors.push(`${width}/${language}: ${error.message}`));
  page.on('response',response=>{const path=new URL(response.url()).pathname;
    // The archive belongs to the previous engine and is not part of this stack.
    if(response.status()>=400&&!path.startsWith('/api/archive/'))report.failures.push(`${response.status()} ${path}`);});
  await page.goto(origin+'/api/v1/auth/login?returnTo=/');
  // On phones the signed-in name sits in the closed menu drawer.
  await page.getByText('E2E Operator',{exact:true}).first().waitFor({state:'attached',timeout:30000});
  return {context,page};
}
const noOverflow=async(page,what)=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),`${what} fits the viewport`);

try{
  const {context,page}=await session(1600,'en');
  await page.getByRole('heading',{name:'Sources',exact:true}).waitFor();
  const reviews=page.getByRole('button',{name:'Review facts',exact:true});
  await reviews.first().waitFor();
  const count=await reviews.count();assert.ok(count>0,'at least one source is ready for review');
  await noOverflow(page,'sources home');
  for(let index=0;index<count;index++){
    await page.goto(origin+'/?view=queue');await reviews.nth(index).waitFor();
    const started=Date.now();
    const facts=page.waitForResponse(response=>/\/api\/workspace\/v1\/sources\/[0-9a-f-]+\/facts/u.test(response.url()),{timeout:120000});
    await reviews.nth(index).click();
    const response=await facts;assert.equal(response.status(),200,'source facts load');
    const evidence=page.getByRole('button',{name:/^Show evidence for /u}).first();
    await evidence.waitFor({timeout:120000});
    const loadedMs=Date.now()-started;
    const name=(await page.locator('.review-heading h2, h2').first().innerText()).trim();
    await evidence.click();
    const image=page.locator('.review-evidence img').first();
    await image.waitFor({timeout:30000});
    await page.waitForFunction(()=>[...document.querySelectorAll('.review-evidence img')].some(i=>i.complete&&i.naturalWidth>0),null,{timeout:30000});
    const highlighted=await page.locator('.source-fact-highlight').count();
    await page.screenshot({path:`${output}/review-${index}.png`});
    report.sources.push({name,loadedMs,highlighted});
    assert.ok(highlighted>0,`${name}: the first fact's evidence is highlighted`);
    assert.ok(loadedMs<slowReviewMs,`${name}: review loads within ${slowReviewMs} ms (took ${loadedMs} ms)`);
  }
  await page.goto(origin+'/?view=settings');
  await page.getByRole('heading',{name:'Settings',exact:true}).waitFor();
  await page.getByRole('tab',{name:'Accounts'}).click();await page.waitForTimeout(1000);
  await page.screenshot({path:`${output}/settings.png`});
  await context.close();

  for(const [width,language] of [[390,'pt'],[1600,'pt']]){
    const {context,page}=await session(width,language);
    await page.getByRole('heading',{name:'Fontes',exact:true}).waitFor();await noOverflow(page,`home ${width}/${language}`);
    // Status copy that used to stay in English in Portuguese mode.
    const body=await page.locator('body').innerText();
    for(const english of ['Pages captured','Processing paused','Ingestion in progress','individual facts','Last progress'])
      assert.ok(!body.includes(english),`${english} is translated in Portuguese`);
    await page.getByRole('button',{name:'Rever factos',exact:true}).first().click();
    await page.getByRole('button',{name:/^Mostrar evidência de /u}).first().waitFor({timeout:120000});
    await noOverflow(page,`review ${width}/${language}`);
    await page.screenshot({path:`${output}/review-${width}-${language}.png`});
    await context.close();
  }
  const unexpected=report.writes.filter(write=>!expectedWrites.some(pattern=>pattern.test(write)));
  assert.deepEqual(unexpected,[],'no unexpected write was attempted');
  assert.deepEqual(report.errors,[],'no page errors');
  assert.deepEqual([...new Set(report.failures)],[],'no failed requests');
  console.log('Read-only journey passed',JSON.stringify(report.sources));
}finally{
  await writeFile(`${output}/report.json`,JSON.stringify(report,null,1));
  await browser.close();
}
