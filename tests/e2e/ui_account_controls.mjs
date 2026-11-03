/** Isolated browser controls; no production credentials, accounts or sources. */
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {chromium} from '@playwright/test';

const server=spawn(process.execPath,['node_modules/vite/bin/vite.js','apps/web','--host','127.0.0.1','--port','5174'],{stdio:'ignore'});
const origin='http://127.0.0.1:5174';let browser;
try{
  for(let attempt=0;;attempt++){
    try{if((await fetch(origin+'/test/account-controls.html')).ok)break;}catch{}
    if(attempt>100)throw new Error('fixture_server_unavailable');
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH??'/usr/bin/chromium',args:['--no-sandbox']});
  const errors=[];
  for(const [width,language] of [[1600,'en'],[390,'pt']]){
    const page=await browser.newPage({viewport:{width,height:1000}});page.on('pageerror',error=>errors.push(error.message));
    await page.goto(origin+'/test/account-controls.html?language='+language);
    const control=page.getByRole('switch');await control.waitFor();assert.equal(await control.getAttribute('aria-checked'),'true');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'account controls fit viewport');
    await control.click();await page.waitForFunction(()=>window.controlCalls.length===1);
    assert.equal(await control.getAttribute('aria-checked'),'false');
    await control.click();await page.waitForFunction(()=>window.controlCalls.length===2);
    assert.equal(await control.getAttribute('aria-checked'),'true');
    const removeAccount=language==='pt'?'Remover conta':'Remove account',cancel=language==='pt'?'Cancelar':'Cancel';
    await page.getByRole('button',{name:removeAccount,exact:true}).click();await page.getByRole('dialog').waitFor();
    await page.getByRole('button',{name:cancel,exact:true}).click();await page.getByRole('dialog').waitFor({state:'hidden'});
    assert.equal((await page.evaluate(()=>window.controlCalls)).length,2);
    await page.getByRole('button',{name:removeAccount,exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:removeAccount,exact:true}).click();
    await page.getByText('Account no longer listed',{exact:true}).waitFor();
    await page.getByRole('dialog').waitFor({state:'hidden'});
    const removeSource=language==='pt'?'Remover fonte':'Remove source';
    await page.getByRole('button',{name:removeSource,exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:removeSource,exact:true}).click();
    await page.getByText('Source no longer listed',{exact:true}).waitFor();
    const calls=await page.evaluate(()=>window.controlCalls);assert.deepEqual(calls.map(c=>c.action),['account-update','account-update','account-remove','source-remove']);
    assert.deepEqual(calls[0].input,{enabled:false,expectedRevision:7});assert.deepEqual(calls[1].input,{enabled:true,expectedRevision:7});
    assert.equal(calls[3].input.confirmSourceId,calls[3].id);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'controls fit mobile viewport');
    await page.goto(origin+'/test/account-controls.html?language='+language);
    await page.getByRole('button',{name:language==='pt'?'Testar se Fixture account responde':'Test whether Fixture account responds'}).click();
    await page.getByText(language==='pt'?/Respondeu em \d+ s/u:/Responded in \d+ sec/u).waitFor();
    await page.goto(origin+'/test/source-progress.html');
    const source=page.locator('.processing-source-card').filter({has:page.getByRole('button',{name:'Cabo da Roca',exact:true})});
    await source.waitFor();assert.equal(await page.locator('.processing-source-card').count(),4);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'source-card controls fit viewport');
    await source.locator('.source-row-expand').click();
    await source.getByRole('button',{name:'Remove source',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'Remove source',exact:true}).click();
    await page.waitForFunction(()=>document.querySelectorAll('.processing-source-card').length===3);
    assert.equal(await page.getByRole('button',{name:'Cabo da Roca',exact:true}).count(),0);
    await page.close();
  }
  const page=await browser.newPage();await page.goto(origin+'/test/account-controls.html?readOnly=1');
  assert.equal(await page.getByRole('switch').isDisabled(),true);
  assert.equal(await page.getByRole('button',{name:'Remove account',exact:true}).isDisabled(),true);
  assert.deepEqual(errors,[]);console.log('Account activation, deactivation, removal confirmation, source removal and read-only controls passed on desktop/mobile in English/Portuguese.');
}finally{await browser?.close();server.kill('SIGTERM');}
