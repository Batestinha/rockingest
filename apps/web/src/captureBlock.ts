import type {SourceProgress} from '@topomare/rockingest-core';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';

type Issue=SourceProgress['issues'][number];
// A capture the website itself answers (bot challenge, untrusted certificate, refusal), or a file that cannot be read
// the way it is (an archive over the upload limits, unreadable, or holding no supported document), is not a Rockingest
// failure, and Rockingest never works around it. Engine 16k: such a capture settles on a weekly probe (a website after
// its third identical answer, a file at once) and records sources.capture_blocked; the source row's issue then carries
// that settle with the archive's numbers. A row without it (an older engine) is read the same way from its next try:
// any other website answer is asked again within a day, so a next try more than 36 h away is that weekly probe.
const SETTLED_AFTER_MS=36*3600_000;
const websiteReasons={website_bot_challenge:'bot challenge',website_tls_untrusted:'untrusted certificate',
  website_rate_limited:'too many requests'} as const;
const fileReasons={archive_too_large:'archive too large to read',archive_unreadable:'archive could not be unpacked',
  archive_has_no_supported_files:'no PDF, image or DOCX file in the archive',unsupported_file_format:'file type not supported',
  invalid_docx_document:'DOCX file could not be read'} as const;
// The engine's own words for two archive answers (capture.TOO_MUCH_MEMORY and the stream size check).
const engineReasons={'needs more memory than allowed; re-pack as zip':'it needs more memory to unpack than a capture may use; re-pack it as ZIP',
  'expanded past its listed size':'it unpacked past its listed size'} as const;
const http=(code:string)=>/^website_http_(\d{3})$/u.exec(code)?.[1];
const language=()=>getPreferences().language==='pt'?'pt-PT':'en-GB';
const date=(value:string)=>new Date(value).toLocaleString(language());
export function byteSize(bytes:number){
  const [unit,scale]=bytes>=1e9?['GB',1e9]:bytes>=1e6?['MB',1e6]:bytes>=1e3?['kB',1e3]:['B',1];
  return `${(bytes/scale).toLocaleString(language(),{maximumFractionDigits:1})} ${unit}`;
}

export const websiteBlocked=(issue:Issue)=>issue.code in websiteReasons||http(issue.code)!==undefined;
export const fileBlocked=(issue:Issue)=>issue.code in fileReasons;
export const captureBlocked=(issue:Issue)=>websiteBlocked(issue)||fileBlocked(issue);
export const settledCaptureBlock=(issue:Issue,now=Date.now())=>captureBlocked(issue)&&(issue.settled!==undefined
  ||(issue.retryAt!==null&&Date.parse(issue.retryAt)-now>SETTLED_AFTER_MS));

export function captureBlockReason(code:string){
  const status=http(code);
  if(status)return t('refused, HTTP {0}',status);
  if(code in fileReasons)return t(fileReasons[code as keyof typeof fileReasons]);
  return t(websiteReasons[code as keyof typeof websiteReasons]??code.replaceAll('_',' '));
}

/** What an archive's recorded numbers say, or null without them. */
export function archiveNumbers(issue:Issue){
  const d=issue.settled?.details;if(!d)return null;
  const why=d.reason?t(engineReasons[d.reason as keyof typeof engineReasons]??d.reason):null;
  if(d.memoryLimitBytes!==undefined&&d.entry!==undefined)
    return t('“{0}” needs more than {1} of memory to unpack; re-pack the archive as ZIP',d.entry,byteSize(d.memoryLimitBytes));
  if(d.ratio!==undefined&&d.bytes!==undefined)
    return t('it unpacks to {0}, {1} times its own size; at most 200 times is read',byteSize(d.bytes),d.ratio);
  if(d.entry!==undefined&&d.entryBytes!==undefined){
    if(why)return t('“{0}” ({1}): {2}',d.entry,byteSize(d.entryBytes),why);
    if(d.limits?.entry!==undefined&&d.entryBytes>d.limits.entry)
      return t('“{0}” unpacks to {1}; one file may unpack to at most {2}',d.entry,byteSize(d.entryBytes),byteSize(d.limits.entry));
    if(d.entryPacked!==undefined)
      return t('“{0}” unpacks to {1} from {2}, more than 200 times its packed size',d.entry,byteSize(d.entryBytes),byteSize(d.entryPacked));
  }
  if(d.entries!==undefined&&d.bytes!==undefined&&d.limits?.entries!==undefined&&d.limits.bytes!==undefined)
    return t('{0} files, {1} unpacked; at most {2} files and {3} are read',d.entries,byteSize(d.bytes),d.limits.entries,byteSize(d.limits.bytes));
  if(d.entry!==undefined)return why?t('“{0}”: {1}',d.entry,why):t('“{0}” could not be unpacked',d.entry);
  return why;
}

function summary(blocked:Issue[],now:number){
  const at=blocked.map(issue=>issue.retryAt).filter((value):value is string=>value!==null).sort()[0];
  return {reason:[...new Set(blocked.map(issue=>captureBlockReason(issue.code)))].join(', '),
    weekly:blocked.every(issue=>settledCaptureBlock(issue,now)),at:at?date(at):null};
}
/** One line for a source whose website blocks its capture, or whose file cannot be read; null when neither. */
export function captureBlockText(issues:readonly Issue[],now=Date.now()){
  const parts:string[]=[],website=issues.filter(websiteBlocked),file=issues.filter(fileBlocked);
  if(website.length){const s=summary(website,now);parts.push(s.weekly?t('Blocked by the website ({0}), checked weekly',s.reason)
    :s.at?t('Blocked by the website ({0}), next check {1}',s.reason,s.at):t('Blocked by the website ({0})',s.reason));}
  if(file.length){const s=summary(file,now);parts.push(s.weekly?t('The file cannot be read ({0}), checked weekly',s.reason)
    :s.at?t('The file cannot be read ({0}), next check {1}',s.reason,s.at):t('The file cannot be read ({0})',s.reason));}
  return parts.length?parts.join(' · '):null;
}
export function captureBlockDetail(issue:Issue,now=Date.now()){
  const numbers=fileBlocked(issue)?archiveNumbers(issue):null;
  const reason=numbers?`${captureBlockReason(issue.code)}: ${numbers}`:captureBlockReason(issue.code);
  if(!issue.retryAt)return reason;
  return settledCaptureBlock(issue,now)?t('{0} · checked weekly, next check {1}',reason,date(issue.retryAt))
    :t('{0} · next check {1}',reason,date(issue.retryAt));
}

// Expected waits the engine names by their code alone (its message is the code's words).
const waitMessages={archive_in_progress:'Unpacking the archive; it continues on its own'} as const;
// An operator's audited hold on a unit (operator_held:<reason>, e.g. operator_held:capture_oom_20261121 with its next try
// 12 h ahead, while the cause is fixed) is a pause, not a failure: the engine's issue_kind has no rule for it and calls it
// a defect, which read "Needs attention" with the code as its message and sorted the source first (2026-11-21).
export const operatorHeld=(issue:Issue)=>issue.code.startsWith('operator_held');
const heldMessage=(issue:Issue)=>issue.stage==='capture'||issue.stage==='file'||issue.code.includes('capture')
  ?'Paused while a capture problem is fixed':'Paused while a problem is fixed';
/** An issue's sentence: a known wait or hold in words, otherwise the engine's message. */
export const issueMessage=(issue:Issue)=>t(operatorHeld(issue)?heldMessage(issue)
  :waitMessages[issue.code as keyof typeof waitMessages]??issue.message);
/** The progress Sources shows: an operator's hold as a pause, with the hold's words wherever its code stood. */
export function readableProgress(p:SourceProgress):SourceProgress{
  const held=p.issues.find(operatorHeld);
  if(!held)return p;
  return {...p,activity:p.activity===held.message?heldMessage(held):p.activity,
    issues:p.issues.map(issue=>operatorHeld(issue)?{...issue,kind:'paused' as const,message:heldMessage(issue)}:issue)};
}
