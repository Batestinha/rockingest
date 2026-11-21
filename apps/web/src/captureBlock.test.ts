import {afterEach,expect,it} from 'vitest';
import type {SourceProgress} from '@topomare/rockingest-core';
import {processingHealth} from './SourceProcessing.js';
import {settledWebsiteBlock,websiteBlockText,websiteBlocked} from './websiteBlock.js';
import {publishPreferences} from './workspace-preferences.js';

afterEach(()=>publishPreferences({language:'pt'}));
const now=Date.parse('2026-11-21T18:00:00Z');
const issue=(code:string,retryHours:number|null)=>({kind:'external' as const,stage:'capture',code,message:code.replaceAll('_',' '),count:1,
  retryAt:retryHours===null?null:new Date(now+retryHours*3600_000).toISOString()});
const progress=(issues:SourceProgress['issues'])=>({automatedComplete:false,verification:{completed:0,total:null},facts:{ready:0,reviewed:0},
  issues,lastProgressAt:new Date(now).toISOString()}) as unknown as SourceProgress;

it('knows a website answer from every other failure',()=>{
  for(const code of ['website_bot_challenge','website_tls_untrusted','website_rate_limited','website_http_403'])expect(websiteBlocked(issue(code,1))).toBe(true);
  for(const code of ['processing_error','provider_rate_limited','http_timeout','website_http_','inference_account_wait'])expect(websiteBlocked(issue(code,1))).toBe(false);
});

it.each([
  ['en','Blocked by the website (bot challenge), checked weekly','Blocked by the website (untrusted certificate), checked weekly','Blocked by the website (refused, HTTP 403), next check'],
  ['pt','Bloqueado pelo site (verificação anti-robô), verificado semanalmente','Bloqueado pelo site (certificado não fidedigno), verificado semanalmente','Bloqueado pelo site (recusado, HTTP 403), próxima verificação'],
] as const)('a capture settled on a weekly probe reads as blocked by the website, checked weekly, in %s',(language,challenge,certificate,refusal)=>{
  publishPreferences({language});
  // 16k: the third identical answer waits 7 days; any other website answer is asked again within a day.
  expect(settledWebsiteBlock(issue('website_bot_challenge',7*24-1),now)).toBe(true);
  expect(settledWebsiteBlock(issue('website_bot_challenge',24),now)).toBe(false);
  expect(websiteBlockText([issue('website_bot_challenge',6*24)],now)).toBe(challenge);
  expect(websiteBlockText([issue('website_tls_untrusted',3*24)],now)).toBe(certificate);
  expect(websiteBlockText([issue('website_http_403',20)],now)).toContain(refusal);
  expect(websiteBlockText([issue('processing_error',1)],now)).toBeNull();
});

it('the source health states the settled block instead of asking for attention, and a real failure still comes first',()=>{
  publishPreferences({language:'en'});
  const blocked=processingHealth(progress([issue('website_bot_challenge',6*24)]),now);
  expect(blocked).toEqual({tone:'warning',text:'Blocked by the website (bot challenge), checked weekly'});
  const failing=processingHealth(progress([issue('website_bot_challenge',6*24),{...issue('processing_error',1),kind:'defect'}]),now);
  expect(failing.tone).toBe('danger');expect(failing.text).toBe('Needs attention: processing error');
});
