/** Isolated visual fixture: no live requests, authentication or approvals. */
import assert from 'node:assert/strict';
import {chromium} from '@playwright/test';
const browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH??'/usr/bin/chromium',args:['--no-sandbox']});
const page=await browser.newPage({viewport:{width:1700,height:1050}});
const errors=[];page.on('pageerror',error=>errors.push(error.message));
const origin=process.env.QA_ORIGIN??'http://127.0.0.1:5174';
const button=name=>page.getByRole('button',{name,exact:true});
try{
  await page.goto(origin+'/test/fact-review.html?fixture=topo');
  await page.getByRole('button',{name:/^Show (1|[0-9]+) hidden details?/}).click();
  await page.getByRole('button',{name:'Show evidence for Topo line · Trikini',exact:true}).click();
  const markings=page.getByRole('img',{name:'Linked topo markings'});
  await markings.waitFor();
  assert.equal(await markings.locator('polyline').getAttribute('points'),'300,800 350,500 400,200');
  await page.getByRole('button',{name:'Show evidence for Access · Trikini',exact:true}).click();
  await page.locator('.source-fact-highlight').first().waitFor();
  assert.equal(await markings.count(),0,'a highlighted text fact does not also outline its loose region box');
  assert.equal(await page.locator('.source-fact-highlight').count(),1);
  assert.equal(await page.locator('.source-fact-highlight.approximate').count(),0,'words located exactly are never labelled approximate');
  await page.getByRole('button',{name:'Show evidence for Hazard · Trikini',exact:true}).click();
  await page.locator('.source-fact-highlight.approximate').waitFor();
  assert.equal(await page.locator('.source-fact-approximate-label').innerText(),'Approximate area');
  assert.equal(await page.locator('.source-fact-highlight.approximate').evaluate(e=>getComputedStyle(e).outlineStyle),'dashed');
  await page.getByRole('button',{name:'Show evidence for Topo line · Trikini',exact:true}).click();await markings.waitFor();
  assert.equal(await page.getByText('12 m',{exact:true}).count(),1);
  assert.equal(await page.getByText('15 m',{exact:true}).count(),1);
  assert.equal(await page.getByText('Source uncertainty',{exact:true}).count(),1);
  if(await button('Rotate right').count())await button('Rotate right').click();
  else{await button('More source controls').click();await page.getByRole('menuitem',{name:'Rotate right',exact:true}).click();}
  assert.equal(await markings.locator('xpath=..').getAttribute('class'),'source-page-coordinate-plane');
  await page.locator('.source-page-viewport').evaluate(e=>{e.scrollTop=200;e.scrollLeft=100;});
  assert.equal(await page.evaluate(()=>scrollY),0,'source scrolling stays inside the pane');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight+1),'desktop review fits the viewport');
  await page.setViewportSize({width:390,height:844});
  await page.goto(origin+'/test/fact-review.html?fixture=topo');
  await page.getByRole('button',{name:/^Show (1|[0-9]+) hidden details?/}).click();
  await page.getByRole('button',{name:'Show evidence for Topo line · Trikini',exact:true}).click();
  await page.locator('.focused-source').waitFor();await markings.waitFor();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'mobile has no horizontal page overflow');
  assert.ok((await page.locator('.source-page-viewport').boundingBox()).height>200,'mobile source remains readable');
  await button('Back to facts').click();
  assert.deepEqual(errors,[]);
  console.log('Passed: linked geometry, rotation, explicit alternatives, fixed desktop viewport and mobile evidence.');
}finally{await browser.close();}
