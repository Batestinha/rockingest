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
const open=async(query='')=>{await page.goto(`${origin}/test/fact-review.html${query}`);await page.getByRole('heading',{level:1}).waitFor();};
// Search lives in the Filters drawer.
const search=async text=>{await page.getByRole('button',{name:/^Filters/u}).click();await page.getByLabel('Search facts',{exact:true}).fill(text);await button('Done').click();await settled();};
const noOverflow=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),'the page never requires horizontal scrolling');
// A narrow evidence toolbar keeps rotation in its overflow menu.
const rotateRight=async()=>{const direct=button('Rotate right');if(await direct.count()&&await direct.isVisible())return direct.click();
  await button('More source controls').click();await page.getByRole('menuitem',{name:'Rotate right'}).click();};
const highlightVisible=async()=>assert.ok(await viewport().evaluate(e=>{const a=e.getBoundingClientRect(),b=e.querySelector('.source-fact-highlight')?.getBoundingClientRect();return b&&b.left<a.right&&b.right>a.left&&b.top<a.bottom&&b.bottom>a.top;}),'selecting a fact reveals its highlight after the zoom/rotation layout commits');
try{
  // A source opens on its first page with facts, and the arrows skip pages without any.
  await open();
  assert.equal(await button('Previous page').isDisabled(),true,'no earlier page has facts');
  await page.locator('.review-navigation-bar .source-page-navigation .ant-select-selector').click();await page.locator('.ant-select-item-option[title="No facts · Page 1 of 4"]').click();
  await page.getByText('No extracted facts on this page.',{exact:true}).waitFor();
  assert.equal(await page.locator('.adaptive-fact-row').count(),0);
  await button('Next page').click();
  assert.deepEqual(await page.locator('.adaptive-fact-row').evaluateAll(rows=>rows.map(r=>r.dataset.rowNumber)),['1','2']);
  const trikiniGrade=page.getByLabel('Show evidence for Grade · Trikini',{exact:true});
  await trikiniGrade.click();await settled();await highlightVisible();
  await trikiniGrade.click();await settled();assert.equal(await page.locator('.source-fact-highlight').count(),0,'clicking the active PDF fact again removes its source highlight');
  assert.equal(await page.locator('.adaptive-fact.active').count(),0,'clicking the active fact again clears its active state');
  await button('2. Trikini').click();await settled();await highlightVisible();
  await button('2. Trikini').click();await settled();assert.equal(await page.locator('.source-fact-highlight').count(),0,'clicking the active PDF row again removes its source highlights');
  await button('2. Trikini').click();await settled();await highlightVisible();
  assert.ok((await sourceState()).scrollWidth>900,'reading scale allows source panning');
  await button('Zoom in').click();await settled();const zoom=(await sourceState()).zoom;
  await button('1. Sensual Visions').click();await settled();
  assert.equal((await sourceState()).zoom,zoom,'changing rows retains manual zoom');await highlightVisible();
  // Bulk selection covers the source page, and each fact can be approved or rejected directly.
  assert.ok(await button('Select all 4 facts on this page').count(),'bulk selection names the page it covers');
  await page.getByLabel('Select Grade for Trikini',{exact:true}).check();
  await button('Reject selected').click();
  await page.locator('.rejected-fact-list').getByText('Trikini · Grade:',{exact:false}).waitFor();
  let instructions=page.getByLabel('Rejection instructions (optional)',{exact:true});
  await instructions.pressSequentially('Compare @1');
  await page.getByText('@1b · Sensual Visions · Name',{exact:true}).click();
  assert.match(await instructions.inputValue(),/@1b/u);
  await instructions.fill('Compare @1b with @2c');await button('Reject and repair').click();
  await page.waitForFunction(()=>window.submitted?.decisions[0]?.field==='grade');
  let sent=await page.evaluate(()=>window.submitted);
  assert.deepEqual(sent.feedback.mentions,['@1b','@2c']);assert.equal(sent.decisions.length,1);assert.equal(sent.decisions[0].subjectKey,'trikini');
  // The name is an ordinary fact with its own actions.
  await button('Reject Name · Trikini').click();
  assert.equal(await instructions.inputValue(),'');await button('Reject and repair').click();
  await page.waitForFunction(()=>window.submitted?.decisions[0]?.field==='name');
  assert.equal((await page.evaluate(()=>window.submitted)).feedback.prompt,'');
  await button('Next page').click();await button('3. Across pages').click();await settled();
  assert.equal(await page.locator('.source-rendered-page').count(),1,'one readable page is shown at a time');
  assert.equal(await page.locator('.evidence-pages button').count(),2);
  await button('Page 4',page.locator('.evidence-pages')).click();await settled();await highlightVisible();
  await button('Next page').click();await button('4. Last row').waitFor();
  await search('Last');assert.equal(await row(4).count(),1,'search preserves source numbering');

  // One pagination system: a source page shows all of its subjects, mounting more as the list scrolls.
  await open('?fixture=many');
  assert.equal(await page.locator('.review-row-pagination,.fact-field-pagination').count(),0,'no nested pagination');
  assert.equal(await page.locator('.review-grid .adaptive-fact-row').count(),30,'the first rows mount immediately');
  for(let step=0;step<10&&await page.locator('.review-more-rows').count();step++){
    await page.locator('.review-grid').evaluate(e=>{e.scrollTop=e.scrollHeight;});await settled();}
  assert.equal(await page.locator('.review-grid .adaptive-fact-row').count(),82,'scrolling reveals every subject on the page');
  assert.ok(await button('Select all 164 facts on this page').count());
  await page.locator('.review-grid').evaluate(e=>{e.scrollTop=0;});

  // Facts that only use a guidebook page as supporting evidence sit in a collapsed section.
  await open('?fixture=legend');
  assert.deepEqual(await page.locator('.review-grid > .review-list-content > .adaptive-facts .adaptive-fact-row').evaluateAll(rows=>rows.map(r=>r.dataset.rowNumber)),['1']);
  const supportToggle=page.getByRole('button',{name:'Also uses this page as evidence (2 facts)'});
  assert.equal(await supportToggle.getAttribute('aria-expanded'),'false');
  await supportToggle.click();
  await page.getByLabel('Show evidence for Protection · Route 1',{exact:true}).click();await settled();await highlightVisible();
  await page.getByLabel('Select Protection for Route 2',{exact:true}).check();await settled();
  await page.getByText('1 fact selected',{exact:true}).waitFor();
  assert.ok(await button('Select 1 fact on this page').count(),'bulk selection covers the page\'s own facts');
  await button('Next page').click();
  assert.equal(await page.locator('.supporting-facts').count(),0,'a sector page shows its routes as its own facts');
  assert.equal(await page.locator('.review-grid .adaptive-fact-row').count(),2);

  // A fact extracted twice is one review item; approving it decides both stored copies.
  await open('?fixture=repeat');
  await page.getByText('Also extracted from 1 other place. Your decision covers both.',{exact:true}).waitFor();
  assert.equal(await page.locator('[data-field="grade"][data-fact-key^="sensual/"]').count(),1,'the repeated grade is listed once');
  await page.evaluate(()=>{window.submitted=undefined;});
  await button('Approve Grade · Sensual Visions').click();await page.waitForFunction(()=>window.submitted);
  assert.deepEqual((await page.evaluate(()=>window.submitted)).decisions.map(d=>d.decision),['approved','approved']);

  await open('?fixture=web');
  const webGrade=page.getByLabel('Show evidence for Grade · Trikini',{exact:true});
  await webGrade.click();await settled();
  const webHighlight=page.locator('.source-text-highlight');
  assert.equal(await webHighlight.count(),1,'a retained web citation is highlighted without image coordinates');
  assert.match(await webHighlight.textContent(),/Trikini.*6c\+\/7a/u);
  assert.equal(await page.locator('.source-passage-overlay').count(),1,'the cited web passage overlays the captured source page');
  assert.equal(await page.locator('.source-fact-highlight').count(),0,'web citations do not receive invented geometric regions');
  assert.equal(await page.getByRole('link',{name:'Open original source'}).getAttribute('href'),'https://www.cabodaroca.pt/sectores/bikini');
  await webGrade.click();await settled();assert.equal(await webHighlight.count(),0,'clicking the active web fact again removes its text highlight');

  await open('?fixture=long');
  assert.equal(await page.getByText('Unnamed subject',{exact:true}).count(),0);
  assert.ok((await row(1).boundingBox()).height<500,'a text-only row does not reserve a table-height empty area');
  const preview=row(1).locator('.fact-preview');assert.ok((await preview.boundingBox()).height<=75);
  await button('Read more',row(1)).click();assert.equal(await preview.count(),0);
  await button('Show less',row(1)).click();await button('1 more detail',row(1)).click();
  await row(1).getByLabel('Select Kind for ACESSO:',{exact:true}).waitFor();
  await button('1. ACESSO:').click();await settled();
  assert.equal(await page.locator('.source-rendered-page').getAttribute('data-rotation'),'90');await highlightVisible();
  const desktopList=page.locator('.review-grid'),desktopEvidence=page.locator('.review-evidence');
  await button('Fit width').click();await settled();
  await desktopList.evaluate(e=>{e.scrollTop=640;});await settled();
  const retainedScroll=await desktopList.evaluate(e=>e.scrollTop),wideHeight=(await desktopEvidence.boundingBox()).height;
  const wideSource=await viewport().evaluate(e=>e.scrollHeight);
  assert.ok(retainedScroll>300,'the facts pane can scroll independently of the source');
  await rotateRight();await settled();
  // Panes keep a fixed height and scroll internally; the rotated page changes the source's own extent.
  assert.equal(Math.round((await desktopEvidence.boundingBox()).height),Math.round(wideHeight),'the evidence pane keeps its fixed height');
  assert.notEqual(await viewport().evaluate(e=>e.scrollHeight),wideSource,'the source extent follows the current orientation');
  assert.ok(Math.abs((await desktopList.evaluate(e=>e.scrollTop))-retainedScroll)<2,'the facts position survives a source-size transition');
  assert.equal(await viewport().evaluate(e=>e.scrollHeight),await page.locator('.source-rendered-page').evaluate(e=>Math.ceil(e.getBoundingClientRect().height)),'the source viewport ends with the rendered page');
  await page.evaluate(()=>scrollTo(0,0));const factsBox=await desktopList.boundingBox(),factsBeforeWheel=await desktopList.evaluate(e=>e.scrollTop);
  await page.mouse.move(factsBox.x+factsBox.width/2,factsBox.y+Math.min(200,factsBox.height/2));await page.mouse.wheel(0,-300);await settled();
  const factsAfterWheel=await desktopList.evaluate(e=>e.scrollTop);
  assert.ok(factsAfterWheel<factsBeforeWheel-200,'vertical wheel input over the facts scrolls the facts pane');
  assert.equal(await page.evaluate(()=>scrollY),0,'scrolling the facts does not move the web page');
  const sourceBox=await viewport().boundingBox(),before=await sourceState();
  await page.mouse.move(sourceBox.x+sourceBox.width/2,sourceBox.y+Math.min(200,sourceBox.height/2));await page.mouse.wheel(0,360);await settled();
  if(before.scrollHeight-before.height-before.top>360)
    assert.ok((await sourceState()).top>before.top+250,'vertical wheel input over the source scrolls the source pane');
  assert.equal(await page.evaluate(()=>scrollY),0,'the fixed review layout does not scroll the web page');
  assert.ok(Math.abs((await desktopList.evaluate(e=>e.scrollTop))-factsAfterWheel)<2,'page scrolling over the source does not move the facts');
  await page.evaluate(()=>scrollTo(0,0));
  for(let turn=0;turn<3;turn++){await rotateRight();await settled();await highlightVisible();}
  await button('Focus on evidence').click();await settled();
  const resize=page.getByRole('separator',{name:'Resize review panes'});await resize.focus();await resize.press('ArrowRight');
  assert.equal(await resize.getAttribute('aria-valuenow'),'42');
  await search('Sector 5');assert.equal(await row(6).count(),1);

  // The narrow (drawer) layout applies while the review area is under 960 px wide.
  for(const width of [320,390,768,900]){
    console.log('Checking mobile width',width);
    await page.setViewportSize({width,height:844});await open('?fixture=long');await noOverflow();
    const listTop=await row(1).boundingBox();assert.ok(listTop.width<=width);
    await button('1. ACESSO:').click();await page.locator('.focused-source .ant-drawer-content').waitFor();await settled();
    const focused=page.locator('.focused-source');await highlightVisible();assert.ok((await sourceState()).height>=230);
    await focused.getByLabel('Select displayed fact',{exact:true}).check();
    await button('Zoom in',focused).click();await settled();
    await viewport().evaluate(e=>{e.scrollTop=Math.max(0,e.scrollTop-25);e.scrollLeft+=20;});await settled();
    const saved=await sourceState();
    // The focused view opens on the subject's first fact in source order (its heading).
    await button('Back to facts',focused).click();await row(1).getByLabel('Select Heading for ACESSO:',{exact:true}).waitFor();
    assert.equal(await row(1).getByLabel('Select Heading for ACESSO:',{exact:true}).isChecked(),true);
    await button('1. ACESSO:').click();await settled();
    const restored=await sourceState();assert.equal(restored.zoom,saved.zoom);assert.ok(Math.abs(restored.top-saved.top)<2);assert.ok(Math.abs(restored.left-saved.left)<2);
    await button('Fact details',focused).click();await focused.getByLabel('Select Kind for ACESSO:',{exact:true}).waitFor();
    await button('Hide details',focused).click();
    // Focused navigation steps fact by fact and continues into the next subject.
    const focusedTitle=()=>focused.locator('.focused-fact-heading strong').innerText();
    for(let step=0;step<6&&await focusedTitle()!=='Sector 1';step++){
      await button('Next fact',focused).click();await settled();}
    assert.equal(await focusedTitle(),'Sector 1');await highlightVisible();
    await button('Previous fact',focused).click();await settled();assert.equal(await focusedTitle(),'ACESSO:');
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
      sent=await page.evaluate(()=>window.submitted);assert.equal(sent.decisions.length,1);assert.equal(sent.decisions[0].field,'heading');
      assert.deepEqual(sent.feedback.mentions,['@1d','@2b']);await page.setViewportSize({width:390,height:844});
      if(process.env.QA_SCREENSHOT)await page.screenshot({path:process.env.QA_SCREENSHOT,fullPage:false});
      await button('Next page',focused).click();await focused.getByText('Choose a fact from the list',{exact:true}).waitFor();
      for(let step=0;step<4&&await focusedTitle()!=='Sensual Visions';step++){
        await button('Next fact',focused).click();await settled();}
      assert.equal(await focusedTitle(),'Sensual Visions');await highlightVisible();
    }
    await button('Back to facts',focused).click();await noOverflow();
  }
  await page.setViewportSize({width:844,height:390});await open('?fixture=long');await button('1. ACESSO:').click();await settled();
  assert.ok((await sourceState()).width>400);assert.ok((await sourceState()).height>170);await highlightVisible();await noOverflow();
  await page.setViewportSize({width:1700,height:1050});await open('?fixture=long&theme=light');
  assert.equal(await page.locator('html').getAttribute('data-theme'),'light');await button('1. ACESSO:').click();await settled();await highlightVisible();
  const contrast=await page.locator('.adaptive-row-context').first().evaluate(e=>{
    const rgb=s=>s.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;});
    const lum=s=>{const [r,g,b]=rgb(s);return .2126*r+.7152*g+.0722*b;};
    let host=e;while(host.parentElement&&/rgba\(0, 0, 0, 0\)|transparent/u.test(getComputedStyle(host).backgroundColor))host=host.parentElement;
    const fg=lum(getComputedStyle(e).color),bg=lum(getComputedStyle(host).backgroundColor);return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
  });assert.ok(contrast>=4.5,'secondary row context retains readable contrast');
  assert.deepEqual(errors,[]);
  console.log('Review browser checks passed: ordering, page groups, toggleable PDF and web-source highlights, rotation, resizable panes, readable rows, touch zoom, state restoration at 320–1024px, landscape, light theme, keyboard space and optional mention prompts.');
}catch(error){console.log('Failed source view',await sourceState().catch(()=>null));console.log('Highlight',await page.locator('.source-fact-highlight').first().boundingBox({timeout:1000}).catch(()=>null));throw error;}finally{await context.close();await browser.close();}
