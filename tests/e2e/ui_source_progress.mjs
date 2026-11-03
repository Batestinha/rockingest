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
    const root=page.locator('.processing-source-list').first();
    assert.ok(await page.getByRole('button',{name:'Processing',exact:true}).isVisible());
    assert.ok(await root.getByText('3 / 121 pages reviewed',{exact:true}).first().isVisible());
    // Closed rows stay small enough to scan the whole queue without scrolling.
    const rows=page.locator('.processing-source-card');
    assert.equal(await page.locator('.source-row-details').count(),0,'details stay closed until asked for');
    for(const box of await rows.evaluateAll(items=>items.map(item=>item.getBoundingClientRect().height)))assert.ok(box<=(width<820?150:56),`row height ${box} at ${width}px`);
    for(const button of await page.locator('.source-row-expand').all())await button.click();
    assert.equal(await page.locator('.source-row-details').count(),await rows.count());
    assert.ok(await root.getByText('6 individual facts ready for review',{exact:true}).first().isVisible());
    assert.ok(await root.getByText('2,721 facts awaiting verification',{exact:true}).isVisible());
    assert.ok(await root.getByText('Processing failure',{exact:true}).isVisible());
    assert.ok(await root.getByText('External blocker',{exact:true}).isVisible());
    assert.ok(await root.getByText('pdf_unsupported_text_layer',{exact:true}).isVisible());
    const text=(await root.allInnerTexts()).join('\n');
    assert.match(text,/Pages fully extracted:\s*27\s*\/\s*121/u);
    assert.match(text,/Source image regions saved: 112/u);
    assert.match(text,/Page 28 in progress · 9 image regions saved/u);
    assert.match(text,/Pages fully checked:\s*5\s*\/\s*121/u);
    assert.match(text,/Next website recheck/u);
    assert.match(text,/Last progress/u);
    assert.match(text,/Linked files fully ingested: 0 \/ 2/u);
    assert.ok(await page.getByText('2 sources + 2 linked files shown',{exact:true}).isVisible());
    await page.getByRole('button',{name:'Processing status'}).click();
    await page.getByText('Processing paused',{exact:true}).first().waitFor();
    assert.equal(await root.getByText('100% ingested · 0 automated work left',{exact:true}).count(),0);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'progress remains readable without horizontal page overflow');
    if(process.env.QA_SCREENSHOT_DIR)await page.screenshot({path:`${process.env.QA_SCREENSHOT_DIR}/source-progress-${width}.png`,fullPage:true});
    await page.close();
  }
  assert.deepEqual(errors,[]);console.log('Source progress desktop/mobile browser checks passed');
}finally{await browser.close();}
