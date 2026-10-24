import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {chromium} from '@playwright/test';
const server=spawn(process.execPath,['node_modules/vite/bin/vite.js','apps/web','--host','127.0.0.1','--port','5174'],{stdio:'ignore'});
const origin='http://127.0.0.1:5174';let browser;
try{
  for(let i=0;;i++){
    try{if((await fetch(origin+'/test/working-now.html')).ok)break;}catch{}
    if(i>100)throw new Error('fixture_server_unavailable');await new Promise(r=>setTimeout(r,100));
  }
  browser=await chromium.launch({headless:true,executablePath:process.env.QA_CHROMIUM_PATH??'/usr/bin/chromium',args:['--no-sandbox']});
  const errors=[];
  for(const [width,language] of [[1600,'en'],[390,'pt']]){
    const page=await browser.newPage({viewport:{width,height:1000}});page.on('pageerror',e=>errors.push(e.message));
    await page.clock.install();await page.goto(origin+'/test/working-now.html?language='+language);
    await page.getByText('fixture-openai',{exact:true}).waitFor();await page.getByText('fixture-grok',{exact:true}).waitFor();
    await page.getByText(language==='pt'?'A verificar a fonte':'Verifying source',{exact:true}).waitFor();
    await page.getByText(language==='pt'?'A melhorar o extrator':'Improving parser',{exact:true}).waitFor();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await page.evaluate(()=>window.activityFixture.mode='failed');await page.clock.fastForward(5000);
    await page.getByText(language==='pt'?'Atividade em direto indisponível. A atualizar…':'Live activity unavailable. Refreshing…',{exact:true}).waitFor();
    assert.equal(await page.getByText('fixture-openai',{exact:true}).count(),0);
    await page.evaluate(()=>window.activityFixture.mode='idle');await page.clock.fastForward(5000);
    await page.getByText(language==='pt'?'Nenhuma chamada a modelos está em execução neste momento.':'No model calls are running right now.',{exact:true}).waitFor();
    await page.goto(origin+'/test/working-now.html?source=1&language='+language);
    await page.getByText('fixture-openai',{exact:true}).waitFor();assert.equal(await page.getByText('fixture-grok',{exact:true}).count(),0);
    assert.ok((await page.evaluate(()=>window.activityFixture.requests)).every(s=>s==='11111111-1111-4111-8111-111111111111'));
    await page.evaluate(()=>window.activityFixture.mode='paused');await page.clock.fastForward(5000);
    await page.getByText(language==='pt'?'Em pausa · a concluir as chamadas atuais':'Paused · finishing current calls',{exact:true}).waitFor();
    await page.getByText('fixture-openai',{exact:true}).waitFor();await page.close();
  }
  assert.deepEqual(errors,[]);console.log('Live models, source/task labels, source filter, stale-call removal, recovery and pause drain passed on desktop/mobile in English/Portuguese.');
}finally{await browser?.close();server.kill('SIGTERM');}
