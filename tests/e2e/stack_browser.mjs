import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire('/app/package.json');
const {chromium}=require('@playwright/test');
const origin='https://rockingest.topomare.de';
const browser=await chromium.launch({executablePath:process.env.QA_CHROMIUM_PATH,headless:true});
const context=await browser.newContext({ignoreHTTPSErrors:true,locale:'en-GB',viewport:{width:1600,height:1000}});
await context.addCookies([{name:'topomare-ui-preferences-v1',
  value:encodeURIComponent(JSON.stringify({version:1,theme:'dark',language:'en'})),
  domain:'rockingest.topomare.de',path:'/',secure:true}]);
const page=await context.newPage();
const errors=[];page.on('pageerror',error=>errors.push(error.message));
try{
  const privateRoute=await context.request.get(`${origin}/api/internal/sources-overview`);
  assert.equal(privateRoute.status(),404,'private APIs remain closed at the real gateway');
  const denied=await context.request.get(`${origin}/api/workspace/v1/sources-overview/v2`);
  assert.equal(denied.status(),401,'unauthenticated browsers cannot read source evidence');
  await page.goto(`${origin}/api/v1/auth/login?returnTo=/`);
  await page.getByRole('heading',{name:'Sources',exact:true}).waitFor({timeout:60000});
  if(process.argv[2]==='intake'){
    const forged=await context.request.post(`${origin}/api/workspace/v1/web-sources`,{
      headers:{origin,'x-topomare-csrf':'incorrect'},data:{startUrl:'http://fixture.rockingest.test/guide'}});
    assert.equal(forged.status(),403,'CSRF is required for source creation');
    await page.getByRole('button',{name:'Add sources',exact:true}).click();
    await page.getByLabel('Choose source files',{exact:true}).setInputFiles('/fixtures/qualification-topo.pdf');
    await page.getByLabel('URLs to monitor',{exact:true}).fill('http://fixture.rockingest.test/guide');
    await page.getByRole('button',{name:'Add and process',exact:true}).click();
    await page.getByText('Processing',{exact:true}).first().waitFor({timeout:60000});
    await page.getByRole('button',{name:'Close',exact:true}).click();
    await page.getByRole('heading',{name:/Processing/}).waitFor({timeout:60000});
    assert.equal(await page.getByText('100% ingested · 0 automated work left',{exact:true}).count(),0);
    assert.equal(await page.getByRole('button',{name:/Begin ingestion|Start processing|Retry processing/}).count(),0,
      'source reviewers are not required to start technical work');
  }else if(process.argv[2]==='review'){
    const response=await context.request.get(`${origin}/api/workspace/v1/sources-overview/v2`);
    const data=await response.json();assert.ok(data.items.every(row=>row.progress.automatedComplete));
    for(const kind of ['file','web']){
      const source=data.items.find(row=>row.sourceKind===kind);assert.ok(source);
      await page.getByRole('button',{name:source.displayName,exact:true}).first().click();
      await page.locator('.adaptive-fact-row').first().waitFor({timeout:30000});
      const evidence=page.locator('[aria-label^="Show evidence for"]').first();
      await evidence.click();
      await page.locator('.source-fact-highlight,.source-text-highlight').first().waitFor();
      assert.ok(await page.locator('.source-fact-highlight,.source-text-highlight').first().isVisible(),
        `${kind} fact selection highlights retained evidence`);
      await page.goto(origin);await page.getByRole('heading',{name:'Sources',exact:true}).waitFor();
    }
    for(const width of [1600,390]){
      await page.setViewportSize({width,height:1000});
      await page.getByText(/ready for human review/).first().waitFor({timeout:30000});
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2));
      assert.ok(await page.getByText(/ready for human review/).first().isVisible());
    }
  }else if(process.argv[2]==='approve'){
    const data=await (await context.request.get(`${origin}/api/workspace/v1/sources-overview/v2`)).json();
    const source=data.items.find(row=>row.sourceKind==='file'&&!row.parentSourceId);assert.ok(source);
    await page.getByRole('button',{name:source.displayName,exact:true}).first().click();
    await page.getByRole('button',{name:'Select visible facts',exact:true}).click();
    const saved=page.waitForResponse(response=>response.url().includes('fact-decisions')&&response.request().method()==='POST');
    await page.getByRole('button',{name:'Approve and submit',exact:true}).click();
    const response=await saved;assert.equal(response.status(),200,await response.text());
    await page.getByText('Delivery to RockDB',{exact:true}).click();
    for(let n=0;n<45;n++){
      if(await page.getByText('Delivered',{exact:true}).count())break;
      await page.waitForTimeout(1000);
    }
    await page.getByText('Delivered',{exact:true}).first().waitFor({timeout:5000});
    const delivered=await (await fetch('http://rockdb-api:3200/__state')).json();
    assert.ok(delivered.copied.length>0);assert.ok(delivered.deliveries.length>0);
    for(const row of delivered.deliveries){
      assert.equal(row.submittedByUserId,'11111111-1111-4111-8111-111111111111');assert.ok(row.factCount>0);
      assert.match(row.payloadSha256,/^[a-f0-9]{64}$/u);
    }
  }else throw new Error('Unknown browser qualification phase');
  assert.deepEqual(errors,[]);console.log(JSON.stringify({browser:process.argv[2],passed:true}));
}catch(error){
  console.log(JSON.stringify({url:page.url(),browserErrors:errors,visibleText:(await page.locator('body').innerText()).slice(0,8000)}));
  throw error;
}finally{await context.close();await browser.close();}
