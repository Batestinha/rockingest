/** Completed processing and current rechecks remain distinct on desktop and mobile. */
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(process.env.QA_TEST_PACKAGE_JSON??new URL('../../package.json',import.meta.url));
const {chromium}=require('@playwright/test');
const browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH});
const errors=[];
try{
  for(const width of [1700,390]){
    const page=await browser.newPage({viewport:{width,height:1000}});
    page.on('pageerror',error=>errors.push(error.message));
    await page.goto(`${process.env.QA_ORIGIN??'http://127.0.0.1:5174'}/test/source-progress.html?rechecks=1`);
    const row=page.getByRole('article',{name:'Cabo da Roca'});
    for(const text of ['121 / 121 pages processed','116 pages awaiting rechecks','3 / 121 pages reviewed']){
      await row.getByText(text,{exact:true}).waitFor({state:'visible'});
    }
    assert.ok(await page.getByRole('tab',{name:'Ready for review',exact:true}).isVisible());
    assert.equal(await page.getByText('Automated work is finished. Extracted facts need a human decision.',{exact:true}).count(),0);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'recheck text must fit on mobile');
    if(process.env.QA_SCREENSHOT_DIR)await page.screenshot({path:`${process.env.QA_SCREENSHOT_DIR}/source-rechecks-${width}.png`,fullPage:true});
    await page.close();
  }
  assert.deepEqual(errors,[]);
  console.log('Completed processing and recheck browser checks passed at 1700px and 390px');
}finally{await browser.close();}
