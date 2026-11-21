import type {SourceProgress} from '@topomare/rockingest-core';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';

type Issue=SourceProgress['issues'][number];
// A website answering a capture itself (bot challenge, untrusted certificate, refusal) is not a Rockingest failure, and
// Rockingest never works around it. Engine 16k (30406a15): after the third identical answer the capture settles, records
// sources.capture_blocked with the answer as its reason, and probes once a week. Any other website answer is asked
// again within a day (capture.EXTERNAL_RETRY_SECONDS), so a next try more than 36 h away is that settled weekly probe.
const SETTLED_AFTER_MS=36*3600_000;
const reasons={website_bot_challenge:'bot challenge',website_tls_untrusted:'untrusted certificate',
  website_rate_limited:'too many requests'} as const;
const http=(code:string)=>/^website_http_(\d{3})$/u.exec(code)?.[1];
const date=(value:string)=>new Date(value).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB');

export const websiteBlocked=(issue:Issue)=>issue.code in reasons||http(issue.code)!==undefined;
export const settledWebsiteBlock=(issue:Issue,now=Date.now())=>websiteBlocked(issue)&&issue.retryAt!==null
  &&Date.parse(issue.retryAt)-now>SETTLED_AFTER_MS;
export function websiteBlockReason(code:string){
  const status=http(code);
  return status?t('refused, HTTP {0}',status):t(reasons[code as keyof typeof reasons]??code.replaceAll('_',' '));
}
/** One line for a source whose website blocks its capture, or null when none does. */
export function websiteBlockText(issues:readonly Issue[],now=Date.now()){
  const blocked=issues.filter(websiteBlocked);
  if(!blocked.length)return null;
  const reason=[...new Set(blocked.map(issue=>websiteBlockReason(issue.code)))].join(', ');
  if(blocked.every(issue=>settledWebsiteBlock(issue,now)))return t('Blocked by the website ({0}), checked weekly',reason);
  const next=blocked.map(issue=>issue.retryAt).filter((value):value is string=>value!==null).sort()[0];
  return next?t('Blocked by the website ({0}), next check {1}',reason,date(next)):t('Blocked by the website ({0})',reason);
}
export function websiteBlockDetail(issue:Issue,now=Date.now()){
  const reason=websiteBlockReason(issue.code);
  if(!issue.retryAt)return reason;
  return settledWebsiteBlock(issue,now)?t('{0} · checked weekly, next check {1}',reason,date(issue.retryAt))
    :t('{0} · next check {1}',reason,date(issue.retryAt));
}
