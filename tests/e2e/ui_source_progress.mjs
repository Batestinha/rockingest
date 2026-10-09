/** Isolated UI fixture; no live source mutations. */
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(process.env.QA_TEST_PACKAGE_JSON??new URL('../../package.json',import.meta.url));
const {chromium}=require('@playwright/test');
const browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH});
const errors=[];
try{
  for(const width of [1700,390]){
    const page=await browser.newPage({viewport:{width,height:1100}});page.on('pageerror',e=>errors.push(e.message));
    await page.goto(`${process.env.QA_ORIGIN??'http://127.0.0.1:5174'}/test/source-progress.html`);
    await page.getByRole('heading',{name:'Sources',exact:true}).waitFor();
    const root=page.locator(width>1000?'.desktop-source-table:visible':'.mobile-source-list:visible');
    assert.ok(await root.getByText('6 ready for human review',{exact:true}).isVisible());
    assert.ok(await root.getByText('2721 awaiting verification',{exact:true}).isVisible());
    assert.ok(await root.getByText('Processing failure',{exact:true}).isVisible());
    assert.ok(await root.getByText('External blocker',{exact:true}).isVisible());
    assert.ok(await root.getByText('pdf_unsupported_text_layer',{exact:true}).isVisible());
    const text=(await root.allInnerTexts()).join('\n');
    assert.match(text,/Extracted:\s*27\s*\/\s*121\s*pages/u);
    assert.match(text,/Source image regions saved: 112/u);
    assert.match(text,/Page 28 in progress · 9 image regions saved/u);
    assert.match(text,/Page checks complete:\s*5\s*\/\s*121\s*pages/u);
    assert.match(text,/Next website recheck/u);
    assert.match(text,/Last progress/u);
    assert.match(text,/Linked files fully ingested: 0 \/ 2/u);
    assert.ok(await page.getByText('2 sources + 2 linked files shown',{exact:true}).isVisible());
    assert.ok(await page.getByText('Host scheduling paused · resource protection',{exact:true}).isVisible());
    assert.equal(await root.getByText('100% ingested · 0 automated work left',{exact:true}).count(),0);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'progress remains readable without horizontal page overflow');
    if(process.env.QA_SCREENSHOT_DIR)await page.screenshot({path:`${process.env.QA_SCREENSHOT_DIR}/source-progress-${width}.png`,fullPage:true});
    await page.close();
  }
  assert.deepEqual(errors,[]);console.log('Source progress desktop/mobile browser checks passed');
}finally{await browser.close();}
