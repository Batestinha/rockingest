/** Isolated browser fixture only: never submits to live review routes. */
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(process.env.QA_TEST_PACKAGE_JSON??new URL('../../package.json',import.meta.url));
const {chromium}=require('@playwright/test');
const browser=process.env.QA_CDP?await chromium.connectOverCDP(process.env.QA_CDP):await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH});
const origin=process.env.QA_ORIGIN??'http://127.0.0.1:5174';
const errors=[];
const context=await browser.newContext({viewport:{width:1700,height:1050},hasTouch:true});
const page=await context.newPage();page.on('pageerror',error=>errors.push(error.message));
const button=(name,root=page)=>root.getByRole('button',{name,exact:true});
const row=number=>page.locator(`.review-grid [data-row-number="${number}"]`);
const viewport=()=>page.locator('.source-page-viewport');
const sourceState=()=>viewport().evaluate(e=>({left:e.scrollLeft,top:e.scrollTop,width:e.clientWidth,height:e.clientHeight,scrollWidth:e.scrollWidth,scrollHeight:e.scrollHeight,zoom:e.closest('aside').querySelector('.source-zoom').textContent}));
const settled=()=>page.waitForTimeout(200);
const open=async(query='')=>{await page.goto(`${origin}/test/fact-review.html${query}`);await page.getByRole('heading',{name:'Source review fixture.pdf'}).waitFor();};
const noOverflow=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),'the page never requires horizontal scrolling');
const highlightVisible=async()=>assert.ok(await viewport().evaluate(e=>{const a=e.getBoundingClientRect(),b=e.querySelector('.source-fact-highlight')?.getBoundingClientRect();return b&&b.left<a.right&&b.right>a.left&&b.top<a.bottom&&b.bottom>a.top;}),'selecting a fact reveals its highlight after the zoom/rotation layout commits');
try{
  await open();
  await page.getByText('No extracted facts on this page.',{exact:true}).waitFor();
  assert.equal(await page.locator('.adaptive-fact-row').count(),0);
  await button('Next page').click();
  assert.deepEqual(await page.locator('.adaptive-fact-row').evaluateAll(rows=>rows.map(r=>r.dataset.rowNumber)),['1','2']);
  await button('2. Trikini').click();await settled();await highlightVisible();
  assert.ok((await sourceState()).scrollWidth>900,'reading scale allows source panning');
  await button('Zoom in').click();await settled();const zoom=(await sourceState()).zoom;
  await button('1. Sensual Visions').click();await settled();
  assert.equal((await sourceState()).zoom,zoom,'changing rows retains manual zoom');await highlightVisible();
  await page.getByLabel('Select Grade for Trikini',{exact:true}).check();
  await button('Reject selected').click();
  let instructions=page.getByLabel('Rejection instructions (optional)',{exact:true});
  await instructions.pressSequentially('Compare @1');
  await page.getByText('@1b · Sensual Visions · Name',{exact:true}).click();
  assert.match(await instructions.inputValue(),/@1b/u);
  await instructions.fill('Compare @1b with @2c');await button('Reject and repair').click();
  await page.waitForFunction(()=>window.submitted?.decisions[0]?.field==='grade');
  let sent=await page.evaluate(()=>window.submitted);
  assert.deepEqual(sent.feedback.mentions,['@1b','@2c']);assert.equal(sent.decisions.length,1);assert.equal(sent.decisions[0].subjectKey,'trikini');
  await page.getByLabel('Select Name for Trikini',{exact:true}).check();await button('Reject selected').click();
  assert.equal(await instructions.inputValue(),'');await button('Reject and repair').click();
  await page.waitForFunction(()=>window.submitted?.decisions[0]?.field==='name');
  assert.equal((await page.evaluate(()=>window.submitted)).feedback.prompt,'');
  await button('Next page').click();await button('3. Across pages').click();await settled();
  assert.equal(await page.locator('.source-rendered-page').count(),1,'one readable page is shown at a time');
  assert.equal(await page.locator('.evidence-pages button').count(),2);
  await button('Page 4',page.locator('.evidence-pages')).click();await settled();await highlightVisible();
  await button('Next page').click();await button('4. Last row').waitFor();
  await page.getByLabel('Search facts',{exact:true}).fill('Last');assert.equal(await row(4).count(),1,'search preserves source numbering');

  await open('?fixture=long');
  assert.equal(await page.getByText('Unnamed subject',{exact:true}).count(),0);
  assert.ok((await row(1).boundingBox()).height<500,'a text-only row does not reserve a table-height empty area');
  const preview=row(1).locator('.fact-preview');assert.ok((await preview.boundingBox()).height<=75);
  await button('Read more',row(1)).click();assert.equal(await preview.count(),0);
  await button('Show less',row(1)).click();await button('More fields (1)',row(1)).click();
  await row(1).getByLabel('Select Kind for ACESSO:',{exact:true}).waitFor();
  await button('1. ACESSO:').click();await settled();
  assert.equal(await page.locator('.source-rendered-page').getAttribute('data-rotation'),'90');await highlightVisible();
  for(let turn=0;turn<4;turn++){await button('Rotate right').click();await settled();await highlightVisible();}
  await button('Focus on evidence').click();await settled();
  const resize=page.getByRole('separator',{name:'Resize review panes'});await resize.focus();await resize.press('ArrowRight');
  assert.equal(await resize.getAttribute('aria-valuenow'),'42');
  await page.getByLabel('Search facts',{exact:true}).fill('Sector 5');assert.equal(await row(6).count(),1);

  for(const width of [320,390,768,1024]){
    console.log('Checking mobile width',width);
    await page.setViewportSize({width,height:844});await open('?fixture=long');await noOverflow();
    const listTop=await row(1).boundingBox();assert.ok(listTop.width<=width);
    await button('1. ACESSO:').click();await page.locator('.focused-source .ant-drawer-content').waitFor();await settled();
    const focused=page.locator('.focused-source');await highlightVisible();assert.ok((await sourceState()).height>=230);
    await focused.getByLabel('Select displayed fact',{exact:true}).check();
    await button('Zoom in',focused).click();await settled();
    await viewport().evaluate(e=>{e.scrollTop=Math.max(0,e.scrollTop-25);e.scrollLeft+=20;});await settled();
    const saved=await sourceState();
    await button('Back to facts',focused).click();await row(1).getByLabel('Select Text for ACESSO:',{exact:true}).waitFor();
    assert.equal(await row(1).getByLabel('Select Text for ACESSO:',{exact:true}).isChecked(),true);
    await button('1. ACESSO:').click();await settled();
    const restored=await sourceState();assert.equal(restored.zoom,saved.zoom);assert.ok(Math.abs(restored.top-saved.top)<2);assert.ok(Math.abs(restored.left-saved.left)<2);
    await button('Fact details',focused).click();await focused.getByLabel('Select Kind for ACESSO:',{exact:true}).waitFor();
    await button('Hide details',focused).click();
    await button('Next row',focused).click();await focused.getByText('2 · Sector 1',{exact:true}).waitFor();await highlightVisible();
    await button('Previous row',focused).click();
    if(width===390){
      const cdp=await context.newCDPSession(page),box=await viewport().boundingBox(),x=box.x+box.width/2,y=box.y+100;
      const before=parseInt((await sourceState()).zoom);
      await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:x-30,y,id:1},{x:x+30,y,id:2}]});
      await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:x-55,y,id:1},{x:x+55,y,id:2}]});
      await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await settled();
      assert.ok(parseInt((await sourceState()).zoom)>before,'a two-finger gesture zooms the source');await cdp.detach();
      await button('Reject selected',focused).click();await page.setViewportSize({width:390,height:500});
      instructions=page.getByLabel('Rejection instructions (optional)',{exact:true});await instructions.pressSequentially('Check @1');
      await page.getByText('@1d · ACESSO: · Text',{exact:true}).click();await instructions.fill('Compare @1d and @2b');
      const submit=await button('Reject and repair').boundingBox();assert.ok(submit.y+submit.height<=500,'submit stays reachable with reduced keyboard space');
      await button('Reject and repair').click();await page.waitForFunction(()=>window.submitted);
      sent=await page.evaluate(()=>window.submitted);assert.equal(sent.decisions.length,1);assert.equal(sent.decisions[0].field,'text');
      assert.deepEqual(sent.feedback.mentions,['@1d','@2b']);await page.setViewportSize({width:390,height:844});
      if(process.env.QA_SCREENSHOT)await page.screenshot({path:process.env.QA_SCREENSHOT,fullPage:false});
      await button('Next page',focused).click();await focused.getByText('Choose a fact from the list',{exact:true}).waitFor();
      await button('Next row',focused).click();await focused.getByText('7 · Sensual Visions',{exact:true}).waitFor();await highlightVisible();
    }
    await button('Back to facts',focused).click();await noOverflow();
  }
  await page.setViewportSize({width:844,height:390});await open('?fixture=long');await button('1. ACESSO:').click();await settled();
  assert.ok((await sourceState()).width>400);assert.ok((await sourceState()).height>170);await highlightVisible();await noOverflow();
  await page.setViewportSize({width:1700,height:1050});await open('?fixture=long&theme=light');
  assert.equal(await page.locator('html').getAttribute('data-theme'),'light');await button('1. ACESSO:').click();await settled();await highlightVisible();
  const contrast=await page.locator('.fact-reference').first().evaluate(e=>{
    const rgb=s=>s.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;});
    const lum=s=>{const [r,g,b]=rgb(s);return .2126*r+.7152*g+.0722*b;};
    const fg=lum(getComputedStyle(e).color),bg=lum(getComputedStyle(e.closest('article')).backgroundColor);return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
  });assert.ok(contrast>=4.5,'reference labels retain readable contrast');
  assert.deepEqual(errors,[]);
  console.log('Review browser checks passed: ordering, page groups, highlights and rotation, resizable panes, readable rows, touch zoom, state restoration at 320–1024px, landscape, light theme, keyboard space and optional mention prompts.');
}catch(error){console.log('Failed source view',await sourceState().catch(()=>null));console.log('Highlight',await page.locator('.source-fact-highlight').first().boundingBox({timeout:1000}).catch(()=>null));throw error;}finally{await context.close();await browser.close();}
