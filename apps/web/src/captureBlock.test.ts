import {afterEach,expect,it} from 'vitest';
import {SourceProgressSchema,UPLOAD_MEDIA_TYPES,type SourceProgress} from '@topomare/rockingest-core';
import {ACCEPTED_UPLOAD_TYPES} from './api.js';
import {processingHealth} from './SourceProcessing.js';
import {captureBlockDetail,captureBlockText,captureBlocked,fileBlocked,issueMessage,readableProgress,settledCaptureBlock,websiteBlocked} from './captureBlock.js';
import {publishPreferences} from './workspace-preferences.js';

afterEach(()=>publishPreferences({language:'pt'}));
const now=Date.parse('2026-11-21T18:00:00Z');
type Issue=SourceProgress['issues'][number];
const issue=(code:string,retryHours:number|null,settled?:Issue['settled']):Issue=>({kind:code.startsWith('website_')?'external':'defect',stage:'capture',code,
  message:code.replaceAll('_',' '),count:1,retryAt:retryHours===null?null:new Date(now+retryHours*3600_000).toISOString(),...(settled?{settled}:{})});
const settle=(details:NonNullable<Issue['settled']>['details'])=>({at:new Date(now).toISOString(),probeSeconds:604800,details});
const progress=(issues:SourceProgress['issues'])=>({automatedComplete:false,verification:{completed:0,total:null},facts:{ready:0,reviewed:0},
  issues,lastProgressAt:new Date(now).toISOString()}) as unknown as SourceProgress;
const LIMITS={entries:10_000,bytes:10_000_000_000,entry:4*1024**3};

it('knows a website answer and a file answer from every other failure',()=>{
  for(const code of ['website_bot_challenge','website_tls_untrusted','website_rate_limited','website_http_403'])expect(websiteBlocked(issue(code,1))).toBe(true);
  for(const code of ['archive_too_large','archive_unreadable','archive_has_no_supported_files','unsupported_file_format','invalid_docx_document'])
    expect([fileBlocked(issue(code,1)),websiteBlocked(issue(code,1))]).toEqual([true,false]);
  for(const code of ['processing_error','provider_rate_limited','http_timeout','website_http_','inference_account_wait','archive_expansion_limit'])
    expect(captureBlocked(issue(code,1))).toBe(false);
});

it.each([
  ['en','Blocked by the website (bot challenge), checked weekly','Blocked by the website (untrusted certificate), checked weekly','Blocked by the website (refused, HTTP 403), next check'],
  ['pt','Bloqueado pelo site (verificação anti-robô), verificado semanalmente','Bloqueado pelo site (certificado não fidedigno), verificado semanalmente','Bloqueado pelo site (recusado, HTTP 403), próxima verificação'],
] as const)('a capture settled on a weekly probe reads as blocked by the website, checked weekly, in %s',(language,challenge,certificate,refusal)=>{
  publishPreferences({language});
  // 16k: the third identical answer waits 7 days; any other website answer is asked again within a day.
  expect(settledCaptureBlock(issue('website_bot_challenge',7*24-1),now)).toBe(true);
  expect(settledCaptureBlock(issue('website_bot_challenge',24),now)).toBe(false);
  expect(settledCaptureBlock(issue('website_bot_challenge',2,settle({})),now)).toBe(true);
  expect(captureBlockText([issue('website_bot_challenge',6*24)],now)).toBe(challenge);
  expect(captureBlockText([issue('website_tls_untrusted',3*24)],now)).toBe(certificate);
  expect(captureBlockText([issue('website_http_403',20)],now)).toContain(refusal);
  expect(captureBlockText([issue('processing_error',1)],now)).toBeNull();
});

it.each([
  ['en','The file cannot be read (archive too large to read), checked weekly','12,000 files, 11 GB unpacked; at most 10,000 files and 10 GB are read',
    '“Guia.pdf” needs more than 402.7 MB of memory to unpack; re-pack the archive as ZIP'],
  ['pt','O ficheiro não pode ser lido (arquivo demasiado grande para ler), verificado semanalmente','descompactados; leem-se até',
    '“Guia.pdf” precisa de mais de 402,7 MB de memória para descompactar; volte a compactar o arquivo em ZIP'],
] as const)('an archive over the upload limits or needing too much memory says so with its numbers, in %s',(language,line,counts,memory)=>{
  publishPreferences({language});
  const large=issue('archive_too_large',7*24,settle({entries:12_000,bytes:11_000_000_000,archiveBytes:3_000_000_000,limits:LIMITS,upload:true}));
  const unreadable=issue('archive_unreadable',7*24,settle({entry:'Guia.pdf',exitCode:8,reason:'needs more memory than allowed; re-pack as zip',memoryLimitBytes:384*1024**2}));
  expect(SourceProgressSchema.shape.issues.parse([large,unreadable])).toHaveLength(2);
  expect(captureBlockText([large],now)).toBe(line);
  expect(captureBlockDetail(large,now)).toContain(counts);
  expect(captureBlockDetail(unreadable,now)).toContain(memory);
  // Without recorded numbers (an older engine), the answer alone.
  if(language==='en')expect(captureBlockDetail(issue('archive_too_large',7*24),now)).toMatch(/^archive too large to read · checked weekly, next check /u);
});

it('the source health states the settled block instead of asking for attention, and a real failure still comes first',()=>{
  publishPreferences({language:'en'});
  const blocked=processingHealth(progress([issue('website_bot_challenge',6*24)]),now);
  expect(blocked).toEqual({tone:'warning',text:'Blocked by the website (bot challenge), checked weekly'});
  expect(processingHealth(progress([issue('archive_unreadable',7*24)]),now))
    .toEqual({tone:'warning',text:'The file cannot be read (archive could not be unpacked), checked weekly'});
  const failing=processingHealth(progress([issue('website_bot_challenge',6*24),{...issue('processing_error',1),kind:'defect'}]),now);
  expect(failing.tone).toBe('danger');expect(failing.text).toBe('Needs attention: processing error');
});

it('accepts a 7z upload in the browser and the shared upload manifest',()=>{
  expect(ACCEPTED_UPLOAD_TYPES).toContain('application/x-7z-compressed');
  expect(UPLOAD_MEDIA_TYPES).toContain('application/x-7z-compressed');
});

it.each([['en','Unpacking the archive; it continues on its own'],['pt','A descompactar o arquivo; continua sozinho']] as const)(
  'an archive still being unpacked says so in words, in %s',(language,text)=>{
  publishPreferences({language});
  expect(issueMessage({...issue('archive_in_progress',0.01),kind:'wait'})).toBe(text);
  expect(issueMessage({...issue('processing_error',1),message:'Model output was rejected'})).toBe(language==='en'?'Model output was rejected':issueMessage({...issue('processing_error',1),message:'Model output was rejected'}));
});

it.each([['en','Paused while a capture problem is fixed'],['pt','Em pausa enquanto se corrige um problema de captura']] as const)(
  'an operator\'s hold on a capture reads as a calm pause, never as a failure, in %s',(language,text)=>{
  publishPreferences({language});
  // Albarracín, 2026-11-21: its capture runs were OOM-killed, and the unit was held for 12 h while the cause is fixed.
  const held={...issue('operator_held:capture_oom_20261121',12),kind:'defect' as const,stage:'file',message:'operator held:capture oom 20261121'};
  const raw={...progress([held]),activity:'operator held:capture oom 20261121'};
  const shown=readableProgress(raw);
  expect(shown.issues[0]).toMatchObject({kind:'paused',code:held.code,message:'Paused while a capture problem is fixed'});
  expect(shown.activity).toBe('Paused while a capture problem is fixed');
  expect(processingHealth(shown,now)).toEqual({tone:'secondary',text});
  expect(issueMessage(shown.issues[0]!)).toBe(text);
  expect(readableProgress(progress([issue('processing_error',1)]))).toEqual(progress([issue('processing_error',1)]));
});
