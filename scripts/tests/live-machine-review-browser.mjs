#!/usr/bin/env node
// Read-only browser qualification against the canonical Rockingest deployment.
import {createHmac} from 'node:crypto';
import {constants} from 'node:fs';
import {mkdir,open,stat,writeFile} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import puppeteer from 'puppeteer';

const issuer='https://auth.topomare.de/realms/topomare';
const allowedOrigins=new Set(['https://rockingest.topomare.de']);
const arguments_=process.argv.slice(2),options={};
if(arguments_.length%2)throw Error('Every option requires a value');
for(let index=0;index<arguments_.length;index+=2){
  const name=arguments_[index],value=arguments_[index+1];
  if(!/^--(?:credentials|origin|output|viewport)$/u.test(name)||!value||options[name.slice(2)])
    throw Error('Unknown, duplicate, or empty browser option');
  options[name.slice(2)]=value;
}
if(!options.credentials||!options.output||!allowedOrigins.has(options.origin)||
  !['desktop','mobile'].includes(options.viewport)||
  ![options.credentials,options.output].every(path=>path.startsWith('/')&&resolve(path)===path))
  throw Error('Usage: live-machine-review-browser.mjs --credentials PRIVATE_FILE --origin https://rockingest.topomare.de --output NEW_PRIVATE_DIR --viewport desktop|mobile');
process.umask(0o077);
if(await stat(options.output).then(()=>true,()=>false))throw Error('Evidence directory must be new');
await mkdir(options.output,{mode:0o700});

async function privateCredential(){
  const handle=await open(options.credentials,constants.O_RDONLY|constants.O_NOFOLLOW);
  try{
    const valueStat=await handle.stat();
    if(!valueStat.isFile()||valueStat.nlink!==1||(valueStat.mode&0o077)!==0||valueStat.uid!==process.geteuid()||valueStat.size>4096)
      throw Error('Browser credential file is not private');
    const value=JSON.parse(await handle.readFile('utf8'));
    if(typeof value.username!=='string'||typeof value.password!=='string'||typeof value.totpSeed!=='string'||value.issuer!==issuer)
      throw Error('Browser credential is invalid');
    return value;
  }finally{await handle.close();}
}
function base32Decode(value){
  const alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';let bits=0,accumulator=0;const bytes=[];
  for(const character of value.replace(/=+$/u,'').toUpperCase()){
    const digit=alphabet.indexOf(character);if(digit<0)throw Error('TOTP seed is invalid');
    accumulator=(accumulator<<5)|digit;bits+=5;
    if(bits>=8){bytes.push((accumulator>>>(bits-=8))&255);accumulator&=(1<<bits)-1;}
  }
  return Buffer.from(bytes);
}
function totp(seed){
  const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));
  const digest=createHmac('sha1',base32Decode(seed)).update(counter).digest(),offset=digest.at(-1)&15;
  return String((digest.readUInt32BE(offset)&0x7fffffff)%1_000_000).padStart(6,'0');
}
function cleanUrl(value){try{const parsed=new URL(value);return `${parsed.origin}${parsed.pathname}`;}catch{return 'invalid-url';}}
const wait=milliseconds=>new Promise(resolve_=>setTimeout(resolve_,milliseconds));

const credential=await privateCredential();
const report={startedAt:new Date().toISOString(),origin:options.origin,viewport:options.viewport,authenticated:false,
  authorization:null,mutations:[],consoleErrors:[],requestFailures:[],journeys:[],passed:false};
let browser,page,authenticated=false;
async function snapshot(name){
  const file=`${String(report.journeys.length+1).padStart(2,'0')}-${name}.png`;
  await page.screenshot({path:join(options.output,file),fullPage:false});return file;
}
async function openSource(query,expectedKind){
  const search='.source-search input';
  await page.waitForSelector(search,{visible:true,timeout:30000});
  await page.click(search,{clickCount:3});await page.type(search,query);
  await page.waitForFunction(value=>[...document.querySelectorAll('.source-name')].some(node=>node.textContent?.toLocaleLowerCase().includes(value)),
    {timeout:30000},query.toLocaleLowerCase());
  const choices=await page.$$('.source-name');let chosen=null;
  for(const choice of choices){const state=await choice.evaluate(node=>{const style=getComputedStyle(node),rect=node.getBoundingClientRect();return {
      text:(node.textContent??'').trim(),visible:style.visibility!=='hidden'&&style.display!=='none'&&rect.width>0&&rect.height>0};});
    if(state.visible&&state.text.toLocaleLowerCase().includes(query.toLocaleLowerCase())){chosen={choice,text:state.text};break;}}
  if(!chosen)throw Error(`Source ${query} was not found`);
  await chosen.choice.click();
  await page.waitForSelector('.fact-workspace .source-page-navigation',{visible:true,timeout:45000});
  await page.waitForFunction(()=>!document.querySelector('.fact-workspace .ant-spin-spinning'),{timeout:30000});
  for(let pageAttempt=0;pageAttempt<12&&!await page.$('.fact-workspace .adaptive-fact-row');pageAttempt++){
    const next=await page.$('.fact-workspace .source-page-navigation button:last-of-type');
    if(!next||await next.evaluate(node=>node.matches(':disabled')))break;
    await next.click();await wait(300);
  }
  await page.waitForSelector('.fact-workspace .adaptive-fact-row',{visible:true,timeout:10000});
  const result={query,displayName:chosen.text,expectedKind,candidates:[],highlighted:false,dehighlighted:false};
  const buttons=await page.$$('.adaptive-fact [role="button"]');
  for(const button of buttons.slice(0,16)){
    const reference=await button.evaluate(node=>node.getAttribute('aria-label'));
    await button.evaluate(node=>node.scrollIntoView({block:'center'}));await button.click();await wait(500);
    const state=await page.evaluate(()=>({
      activeFacts:document.querySelectorAll('.adaptive-fact.active').length,
      imageHighlights:document.querySelectorAll('.source-fact-highlight').length,
      visibleImageHighlights:[...document.querySelectorAll('.source-fact-highlight')].filter(node=>{const rect=node.getBoundingClientRect();
        return rect.right>0&&rect.bottom>0&&rect.left<innerWidth&&rect.top<innerHeight;}).length,
      textHighlights:document.querySelectorAll('.source-text-highlight').length,
      floatingPassages:document.querySelectorAll('.source-passage-overlay').length,
      passages:document.querySelectorAll('.evidence-passage').length,
      notice:(document.querySelector('.evidence-notice')?.textContent??'').trim(),
      sourcePage:(document.querySelector('.source-page-navigation .ant-select-selection-item')?.textContent??'').trim(),
      evidenceText:(document.querySelector('.review-evidence')?.textContent??'').replace(/\s+/gu,' ').trim().slice(0,500)
    }));
    result.candidates.push({reference,...state});
    const count=state.imageHighlights+state.textHighlights;
    if(count>0&&(!state.imageHighlights||state.visibleImageHighlights>0)){
      result.highlighted=true;result.highlightKind=state.imageHighlights?'image':'text';result.reference=reference;
      result.highlightScreenshot=await snapshot(`${query.toLocaleLowerCase().normalize('NFD').replace(/[^a-z0-9]+/gu,'-')}-highlighted`);
      if(options.viewport==='mobile'){
        const details=await page.$('.focused-fact-controls button');if(!details)throw Error('Mobile fact details control is missing');
        await details.click();await wait(200);
        const activeValue=await page.$('.focused-fact-details .adaptive-fact.active [role="button"]');
        if(!activeValue)throw Error('Active mobile fact is missing from its detail view');
        await activeValue.click();
      }else await button.click();
      await wait(400);
      const after=await page.evaluate(()=>({activeFacts:document.querySelectorAll('.adaptive-fact.active').length,
        imageHighlights:document.querySelectorAll('.source-fact-highlight').length,textHighlights:document.querySelectorAll('.source-text-highlight').length}));
      result.afterSecondClick=after;result.dehighlighted=after.activeFacts===0&&after.imageHighlights===0&&after.textHighlights===0;
      result.dehighlightScreenshot=await snapshot(`${query.toLocaleLowerCase().normalize('NFD').replace(/[^a-z0-9]+/gu,'-')}-dehighlighted`);
      break;
    }
  }
  result.passed=result.highlighted&&result.dehighlighted&&result.highlightKind===expectedKind&&
    result.candidates.every(candidate=>candidate.floatingPassages===0);
  report.journeys.push(result);
  if(options.viewport==='mobile'){
    const backToFacts=await page.$('.focused-row-navigation button:nth-child(2)');if(backToFacts)await backToFacts.click();
    await page.waitForSelector('.focused-source .ant-drawer-content',{hidden:true,timeout:5000});
  }
  const back=await page.$('.fact-workspace > button');if(back)await back.click();
  await page.waitForSelector(search,{visible:true,timeout:30000});
  return result;
}
try{
  browser=await puppeteer.launch({headless:true,executablePath:'/usr/bin/chromium',args:['--no-sandbox','--disable-dev-shm-usage'],
    defaultViewport:options.viewport==='mobile'?{width:390,height:844,deviceScaleFactor:2,isMobile:true,hasTouch:true}:{width:1440,height:1000,deviceScaleFactor:1}});
  page=await browser.newPage();
  page.on('console',message=>{if(authenticated&&message.type()==='error')report.consoleErrors.push(message.text().replace(/https?:\/\/\S+/gu,cleanUrl).slice(0,240));});
  page.on('requestfailed',request=>{if(authenticated)report.requestFailures.push({url:cleanUrl(request.url()),reason:request.failure()?.errorText??'unknown'});});
  page.on('request',request=>{if(authenticated&&new URL(request.url()).origin===options.origin&&['POST','PUT','PATCH','DELETE'].includes(request.method()))
    report.mutations.push({method:request.method(),url:cleanUrl(request.url())});});
  await page.goto(options.origin,{waitUntil:'domcontentloaded',timeout:45000});
  await page.waitForSelector('#username',{visible:true,timeout:45000});
  await page.type('#username',credential.username);await page.type('#password',credential.password);await page.click('#kc-login');
  await page.waitForSelector('#topomare-mfa-select-form',{visible:true,timeout:30000});
  await page.click('input[name="method"][value="totp"]');await page.click('#topomare-mfa-continue');
  await page.waitForSelector('#topomare-mfa-code-form',{visible:true,timeout:30000});
  await page.type('#topomare-mfa-code',totp(credential.totpSeed));await page.click('#topomare-mfa-verify');
  await page.waitForFunction(origin=>location.origin===origin&&Boolean(document.querySelector('.source-search input')),
    {timeout:60000},options.origin);
  authenticated=true;report.authenticated=true;
  report.authorization=await page.evaluate(async()=>{
    const read=async path=>{const response=await fetch(path,{credentials:'same-origin',cache:'no-store'});return {status:response.status,body:await response.json().catch(()=>null)};};
    const session=await read('/api/v1/auth/session'),review=await read('/api/v1/integrations/climbing-ingest/review-authorization');
    return {sessionStatus:session.status,reviewStatus:review.status,sameUser:Boolean(session.body?.user?.id&&session.body.user.id===review.body?.topomareUserId)};
  });
  await openSource('Cabo','image');
  await openSource('Baía','image');
  report.passed=report.authenticated&&report.authorization?.sessionStatus===200&&report.authorization?.reviewStatus===200&&
    report.authorization?.sameUser&&report.mutations.length===0&&report.journeys.every(journey=>journey.passed);
}catch(error){report.failure={name:error?.name??'Error',message:String(error?.message??error).slice(0,500),url:page?cleanUrl(page.url()):null};
  if(page)await page.screenshot({path:join(options.output,'failure.png'),fullPage:false}).catch(()=>undefined);
}finally{
  report.finishedAt=new Date().toISOString();
  await writeFile(join(options.output,'report.json'),`${JSON.stringify(report,null,2)}\n`,{mode:0o600});
  if(browser)await browser.close();
}
if(!report.passed){console.error(`Rockingest browser qualification failed; see ${join(options.output,'report.json')}`);process.exitCode=1;}
else console.log(`Rockingest browser qualification passed: ${join(options.output,'report.json')}`);
