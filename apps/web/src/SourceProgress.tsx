import {Progress,Tag,Typography} from 'antd';
import type {SourceProgress} from '@topomare/rockingest-core';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {captureBlockDetail,captureBlocked,issueMessage,websiteBlocked} from './captureBlock.js';

const {Text}=Typography;
const date=(value:string)=>new Date(value).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB');
const duration=(seconds:number)=>t('{0} h {1} min',Math.floor(seconds/3600),Math.floor(seconds/60)%60);
export function progressAge(value:string|null,now=Date.now()){
  if(!value)return t('No progress recorded yet');
  const minutes=Math.max(0,Math.floor((now-new Date(value).getTime())/60000));
  return minutes<1?t('less than a minute ago'):minutes<60?t('{0} min ago',minutes):t('{0} h {1} min ago',Math.floor(minutes/60),minutes%60);
}
function PageStage({label,stage}:{label:string;stage:SourceProgress['extraction']}){
  return <div className="source-page-stage"><Text>{t(label)}: <strong>{stage.completed}</strong>{stage.total===null?
    <> · {t('total not known yet')}</>:<> / {stage.total}</>}</Text>
    {stage.total!==null&&stage.total>0?<Progress size="small" percent={Math.min(100,stage.completed/stage.total*100)} showInfo={false}/>:null}</div>;
}
export function SourceCaptureProgress({progress:p,kind}:{progress:SourceProgress;kind:'file'|'web'}){
  const c=p.capture;
  return <div className="source-progress-stack">
    <div>{kind==='file'?<><Text strong>{t('File received')}</Text>{c.bytesReceived!==null?<Text> · {(c.bytesReceived/1048576).toLocaleString(undefined,{maximumFractionDigits:1})} MiB</Text>:null}
      <Text className="source-progress-line">{t('{0} source pages',c.pages??0)}</Text>
      {c.state!=='complete'?<Text className="source-progress-line" type={c.state==='failed'?'danger':'secondary'}>{t(c.state==='failed'?'Preparation failed':'Preparation pending')}</Text>:null}</>:
      <><Text>{t('Captured')}: <strong>{c.pages??0}</strong>{c.totalPages!==null?<> / {c.totalPages} {t('pages')}</>:<> {t('pages')} · {t('scope still being discovered')}</>}</Text>
        {c.totalPages===null&&c.discoveredPages!==null?<Text className="source-progress-line" type="secondary">{t('{0} discovered pages still to capture',Math.max(0,c.discoveredPages-(c.pages??0)))}</Text>:null}</>}
    </div>
    <PageStage label="Pages fully extracted" stage={p.extraction}/>
    {p.sourceImages&&(p.sourceImages.saved>0||p.sourceImages.currentPage!==null)?<div>
      <Text>{t('Source image regions saved: {0}',p.sourceImages.saved)}</Text>
      {p.sourceImages.currentPage!==null?<Text className="source-progress-line" type="secondary">
        {t('Page {0} in progress · {1} image regions saved',p.sourceImages.currentPage,p.sourceImages.savedOnCurrentPage)}
      </Text>:null}
    </div>:null}
    <PageStage label="Pages fully checked" stage={p.verification}/>
    <PageStage label="Pages available to view" stage={p.presentation}/>
  </div>;
}
export function SourceReviewProgress({progress:p}:{progress:SourceProgress}){
  return <div className="source-progress-stack">
    {p.proposals?<Text strong {...(p.proposals.awaiting?{type:'success' as const}:{})}>{t(p.proposals.awaiting===1?'1 climb to review':'{0} climbs to review',p.proposals.awaiting)}</Text>:
      <Text strong {...(p.facts.ready?{type:'success' as const}:{})}>{t('{0} individual facts ready for review',p.facts.ready)}</Text>}
    {p.facts.pagesWithReady!==undefined&&!p.proposals?<>
      <Text>{t('Pages with facts ready to review')}: <strong>{p.facts.pagesWithReady}</strong>
        {p.capture.totalPages!==null?` / ${p.capture.totalPages}`:null}</Text>
      <Text type="secondary">{t('A page can have reviewable facts while other content is still being processed.')}</Text>
    </>:null}
    <Text type="secondary">{t('Grouped by subject and source page.')}</Text>
    <Text>{t('{0} facts awaiting verification',p.facts.awaitingVerification)}</Text>
    <Text type="secondary">{t('{0} facts reviewed by a person',p.facts.reviewedByPerson??p.facts.reviewed)}</Text>
  </div>;
}
const issueLabels={defect:'Processing failure',external:'External blocker',wait:'Expected wait',paused:'Paused'} as const;
const issueColors={defect:'red',external:'orange',wait:'blue',paused:'gold'} as const;
const admissionReasons:Record<string,string>={memory_capacity:'Waiting for memory capacity',cpu_capacity:'Waiting for CPU capacity',
  io_pressure:'Waiting for storage pressure to recover',combined_reservation_limit:'Waiting for reserved worker memory',lane_busy:'Waiting for a processing slot',
  retry_backoff:'Waiting for the scheduled worker retry',admission_paused:'Worker launches paused by the host',
  runtime_image_unavailable:'Required processing worker image is unavailable',runtime_configuration_unavailable:'Processing worker configuration is unavailable'};
export function SourceActivityProgress({progress:p,nextCheckAt}:{progress:SourceProgress;nextCheckAt:string|null}){
  return <div className="source-progress-stack">
    <Text strong>{t(p.activity)}</Text>
    {p.workflow?<>
      <Text>{t('Automated work remaining: {0}',p.workflow.remainingTasks)}</Text>
      <Text>{t('{0} ready to run · {1} running',p.workflow.readyTasks,p.workflow.runningTasks)}</Text>
      <Text>{t(p.workflow.discoveryClosed?'Source discovery closed':'Discovering source scope')}</Text>
      <Text className="source-progress-line" type="secondary">{t('This processing run started: {0}',date(p.workflow.startedAt))}</Text>
      {p.workflow.timing?<>
        <Text>{t('Since original upload: {0}',duration(p.workflow.timing.originalRealSeconds))}</Text>
        <Text>{t('This run: {0} elapsed · {1} active',duration(p.workflow.timing.runRealSeconds),duration(p.workflow.timing.runActiveSeconds))}</Text>
        <Text type="secondary">{t('Recorded pauses and downtime excluded: {0}',duration(p.workflow.timing.excludedSeconds))}</Text>
      </>:null}
      <Text className="source-progress-line">{t('Interruptions: {0} expected · {1} defective · {2} external',
        p.workflow.interruptions.working,p.workflow.interruptions.defective,p.workflow.interruptions.external)}</Text>
    </>:null}
    {p.stageProgress?.map((stage,index)=><div key={`stage-${index}`}>
      <Text>{t(stage.stage)}{stage.pageNumber!==null?` · ${t('Page {0}',stage.pageNumber)}`:''}: <strong>{stage.completedUnits}</strong>
        {stage.totalUnits!==null?` / ${stage.totalUnits}`:''}</Text>
      <Text className="source-progress-line" type="secondary">{t('Saved work; full ingestion is reported separately')}</Text>
    </div>)}
    {p.admission?.map((wait,index)=><div key={`admission-${index}`}>
      <Text>{t(wait.stage)}: {t(admissionReasons[wait.reason]??'Waiting for automatic scheduling')}</Text>
      <Text className="source-progress-line" type="secondary">{t('Waiting since {0}',date(wait.queuedAt))}</Text>
      {wait.retryAt?<Text className="source-progress-line">{t('Automatic retry: {0}',date(wait.retryAt))}</Text>:null}
      {wait.capacity?<Text className="source-progress-line">{t('{0} MiB available · {1} MiB required, including the host reserve',
        Math.floor(wait.capacity.availableMiB),Math.ceil(wait.capacity.requiredMiB))}</Text>:null}
    </div>)}
    {p.linkedSources.total>0?<Text>{t('Linked files fully ingested: {0} / {1}',p.linkedSources.complete,p.linkedSources.total)}</Text>:null}
    {p.automatedComplete?<Tag color="green">{t('Initial processing complete')}</Tag>:null}
    {p.issues.map((issue,index)=>captureBlocked(issue)?<div key={index} className="source-progress-issue source-progress-issue-settled">
      <Tag color="gold">{t(websiteBlocked(issue)?'Blocked by the website':'File cannot be read')}{issue.count>1?` × ${issue.count}`:''}</Tag>
      <Text className="source-progress-line">{t(issue.stage)}: {captureBlockDetail(issue)}</Text>
    </div>:<div key={index} className={`source-progress-issue source-progress-issue-${issue.kind}`}>
      <Tag color={issueColors[issue.kind]}>{t(issueLabels[issue.kind])}{issue.count>1?` × ${issue.count}`:''}</Tag>
      <Text className="source-progress-line">{t(issue.stage)}: {issueMessage(issue)}</Text>
      <Text className="source-progress-line" type="secondary">{issue.retryAt?t('Automatic retry: {0}',date(issue.retryAt)):
        t(issue.kind==='wait'?'Automatic scheduling; no retry time reported':'No automatic retry time reported')}</Text>
      {issue.kind==='defect'?<Text className="source-progress-line source-error-code" type="secondary">{issue.code}</Text>:null}
    </div>)}
    {p.remaining.length?<Text className="source-progress-line">{t('Work remaining')}: {p.remaining.map(item=>`${t(item.stage)}: ${item.count}`).join(' · ')}</Text>:null}
    <Text className="source-progress-line" type="secondary">{t('Last progress')}: {progressAge(p.lastProgressAt)}{p.lastProgressAt?<span className="source-progress-line">{date(p.lastProgressAt)}</span>:null}</Text>
    {nextCheckAt?<Text className="source-progress-line" type="secondary">{t('Next website recheck')}: {date(nextCheckAt)}</Text>:null}
  </div>;
}
