import assert from 'node:assert/strict';
import test from 'node:test';
import {SOURCE_ID,successfulCaptureSettings} from './cabo-capture-settings.mjs';
const hosts=['6f37544d-9d1d-42ec-80d7-21cf269c41a2.filesusr.com',
  'd3d2052d-474d-4ec5-8029-0fad6323396d.usrfiles.com','spbotanica.pt','static.wixstatic.com','theuiaa.org'];
function fixture(){return {manifest:{schemaVersion:'web-capture-v1',sourceUrl:'https://cabodaroca.pt/',status:'completed',warnings:[],
  capture:{discoveryMode:'sitemap',followNext:true,captureAssets:true,maxPages:500,maxResponseBytes:134217728,
    maxTotalBytes:2147483648,maxTotalAssetBytes:2130706432,allowUnavailableAssetRobots:true,wixOriginalFallback:true},
  pages:Array.from({length:121},()=>({links:{assets:[]},relevantAssets:hosts.map(host=>({url:`https://${host}/image.jpg`,finalUrl:`https://${host}/image.jpg`}))}))},
  current:{id:SOURCE_ID,normalizedUrl:'https://cabodaroca.pt/',monitoringStatus:'active',
    crawlConfig:{allowedHosts:['cabodaroca.pt'],maxSitemaps:32,maxSitemapDepth:3,captureMode:'http_ssr'}}};}
test('uses the successful capture settings and only its observed external asset hosts',()=>{
  const {manifest,current}=fixture(),settings=successfulCaptureSettings(manifest,current);
  assert.equal(settings.checkIntervalMinutes,43200);
  assert.equal(settings.crawlConfig.maxPages,500);assert.equal(settings.crawlConfig.maxResponseBytes,134217728);
  assert.equal(settings.crawlConfig.maxAssetBytes,134217728);assert.equal(settings.crawlConfig.maxTotalBytes,2147483648);
  assert.equal(settings.crawlConfig.maxTotalAssetBytes,2130706432);assert.equal(settings.crawlConfig.maxAssetsPerPage,200);
  assert.deepEqual(settings.crawlConfig.allowedAssetHosts,hosts);
  assert.deepEqual(settings.crawlConfig.allowedHosts,['cabodaroca.pt']);assert.equal(settings.crawlConfig.maxSitemaps,32);
  assert.deepEqual(Object.keys(settings).sort(),['checkIntervalMinutes','crawlConfig']);
});
test('rejects another source, a paused source, a partial manifest, or changed successful limits',()=>{
  for(const edit of [f=>{f.current.id='00000000-0000-4000-8000-000000000000';},
    f=>{f.current.monitoringStatus='paused';},f=>{f.manifest.status='partial';},
    f=>{f.manifest.pages.pop();},f=>{f.manifest.capture.maxTotalBytes=250000000;}]){
    const f=fixture();edit(f);assert.throws(()=>successfulCaptureSettings(f.manifest,f.current));
  }
});
test('rejects an unobserved host or an asset URL carrying credentials',()=>{
  for(const url of ['https://unreviewed.example/image.jpg','https://username:password@static.wixstatic.com/image.jpg']){
    const f=fixture();f.manifest.pages[0].relevantAssets[0].url=url;
    assert.throws(()=>successfulCaptureSettings(f.manifest,f.current));
  }
});
