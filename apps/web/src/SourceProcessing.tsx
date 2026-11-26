import {Alert,Button,Collapse,Drawer,Empty,Pagination,Progress,Select,Spin,Tag,Typography} from 'antd';
import {Check,Clock3,History,LoaderCircle,RefreshCw} from 'lucide-react';
import {useEffect,useMemo,useState} from 'react';
import type {ProcessingChanges,ProcessingDetails,ProcessingHistory,SourceProgress} from '@topomare/rockingest-core';
import {ingestApi} from './api.js';
import {latestReading} from './latestReading.js';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {SourceCaptureProgress,SourceReviewProgress,SourceActivityProgress,progressAge} from './SourceProgress.js';
import {hasBackgroundWork,queuePages,recheckingPages} from './sourceQueue.js';
import {climbCounts,hasClimbs} from './climbStates.js';
import {captureBlockDetail,captureBlockText,captureBlocked,fileBlocked,websiteBlocked} from './captureBlock.js';

const {Text,Paragraph}=Typography;
const labels={ocr:'OCR and text cleanup',conversion:'HTML page reconstruction',capture:'Pages captured',extraction:'Pages fully extracted',
  verification:'Pages with current checks complete',correction:'Corrections',parser_improvement:'Improving extraction',patch:'Software changes'} as const;
const states={pending:'Pending',running:'In progress',complete:'Complete',not_needed:'Not needed',unrecorded:'Not recorded'} as const;
const outcomes={deployed:'Deployed',replaced:'Superseded',rejected:'Correction requested',accepted:'Verified',failed:'Attempt failed',
  completed:'Completed',in_progress:'In progress',awaiting_worker:'Awaiting worker'} as const;
const date=(value:string|null)=>value?new Date(value).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB'):t('Not recorded');
export function processingDuration(seconds:number|null){
  if(seconds===null)return t('Not recorded');
  if(seconds<60)return t('{0} sec',seconds);
  if(seconds<3600)return t('{0} min {1} sec',Math.floor(seconds/60),seconds%60);
  if(seconds<86400)return t('{0} h {1} min',Math.floor(seconds/3600),Math.floor(seconds/60)%60);
  return t('{0} d {1} h',Math.floor(seconds/86400),Math.floor(seconds/3600)%24);
}
function Timing({value}:{value:ProcessingDetails['totalTiming']}){
  return <span className="processing-timing">
    {value.startedAt?<span>{t('First recorded: {0}',date(value.startedAt))}</span>:null}
    <span>{t('Elapsed across recorded history: {0}',processingDuration(value.elapsedSeconds))}</span>
    <span>{value.activeSeconds===null?t('Active time was not recorded'):t('Recorded active time: {0}',processingDuration(value.activeSeconds))}
      {value.activeCoverage==='partial'?` · ${t('partial history')}`:''}</span></span>;
}
export function ProcessingTimingHistory({details:d}:{details:ProcessingDetails}){
  return <>
    <Paragraph>{t('Stage times include earlier runs of this captured version. Overall source history starts when the source was first added.')}</Paragraph>
    <dl className="processing-time-details">{d.stages.map(stage=><div key={stage.key}><dt>{t(labels[stage.key])}</dt><dd><Timing value={stage.timing}/></dd></div>)}
      <div><dt>{t('All checks and corrections')}</dt><dd><Timing value={d.reviewTiming}/></dd></div>
      <div><dt>{t('Overall source history')}</dt><dd><Timing value={d.totalTiming}/></dd></div></dl>
    <Paragraph type="secondary">{t('Elapsed time includes pauses and waits. Active time records worker execution; gaps before timing was introduced are not estimated. Overlapping work is counted once.')}</Paragraph>
  </>;
}
// Website capture counts documents; every other stage counts guidebook pages.
const stageOrder=['ocr','capture','conversion','extraction','verification','correction','parser_improvement','patch'];
function Stage({value,index,kind}:{value:ProcessingDetails['stages'][number];index:number;kind:'file'|'web'}){
  // A stage whose count is moving is in progress even between page attempts.
  const state=value.state==='pending'&&value.completed>0&&(value.total===null||value.completed<value.total)?'running':value.state;
  const done=['complete','not_needed'].includes(state);
  const documents=kind==='web'&&value.key==='capture';
  const title=documents?'Website documents captured':labels[value.key];
  const count=state==='not_needed'?t('Native text is readable'):state==='unrecorded'?t('Earlier cleanup was not recorded'):
    t(documents?'{0} / {1} documents':'{0} / {1} pages',value.completed,value.total??'…');
  return <li className={`processing-stage processing-stage-${state}`}>
    <span className="processing-stage-icon" aria-hidden="true">{done?<Check size={16}/>:state==='running'?<LoaderCircle size={16}/>:index+1}</span>
    <div className="processing-stage-content"><Text className="processing-stage-title" strong>{t(title)}</Text>
      <Text type="secondary" className="processing-state">{t(states[state])}</Text>
      <Text className="processing-page-count">{count}</Text>
      {value.total!==null&&value.total>0?<Progress percent={Math.min(100,value.completed/value.total*100)} showInfo={false} size="small"
        aria-label={t('{0}: {1} of {2}',t(title),value.completed,value.total)}
        status={done?'success':'normal'}/>:null}
    </div></li>;
}
const waitReasons={administrative_pause:'Processing is paused',inference_workers_unavailable:'No AI worker is connected',
  inference_capacity:'Waiting for a free AI worker',inference_cpu_capacity:'Waiting for the server CPU to free up',
  inference_memory_capacity:'Waiting for free server memory',host_maintenance:'Server maintenance in progress',
  host_state_unavailable:'Server load is not being reported',host_state_stale:'Server load report is out of date',
  host_io_pressure:'Waiting for disk activity to calm down',host_capacity_paused:'Server paused heavy work',
  host_io_emergency:'Disk is overloaded',host_storage_emergency:'Server storage is nearly full'} as const;
const sentence=(value:string)=>value.charAt(0).toUpperCase()+value.slice(1);
export function waitReasonText(code:string){
  const known=(waitReasons as Record<string,string>)[code];
  return known?t(known):sentence(code.replaceAll('_',' '));
}
/** Pages verified and reopened in the last hour, and the time left at the net pace.
 *  Both counts are shown: a new comparison round reopens many verified pages at
 *  once, and a net figure alone then read as "nothing verified" (2026-11-01). */
export function processingPace(p:SourceProgress,fullyProcessed:number){
  const total=p.verification.total;
  const remaining=total===null?null:Math.max(0,total-fullyProcessed);
  const hour=p.interpretation?.throughput?.windows.find(window=>window.minutes===60);
  const perHour=hour?hour.verification.net:null;
  const verified=hour?hour.verification.completed:null,reopened=hour?hour.verification.reopened:null;
  const secondsLeft=remaining!==null&&perHour!==null&&perHour>0?Math.round(remaining/perHour*3600):null;
  return {remaining,perHour,verified,reopened,secondsLeft};
}
export function paceText(pace:ReturnType<typeof processingPace>){
  if(pace.verified===null||pace.reopened===null)return t('Pace not measured yet');
  const counts=pace.reopened>0
    ?t('In the last hour: {0} pages verified · {1} reopened for another check',pace.verified,pace.reopened)
    :t('{0} pages verified in the last hour',pace.verified);
  return counts+(pace.secondsLeft!==null?` · ${t('about {0} left at this pace',processingDuration(pace.secondsLeft))}`:'');
}
type Health={tone:'success'|'warning'|'danger'|'secondary';text:string};
export function processingHealth(p:SourceProgress,now=Date.now(),waitingTurn=false):Health{
  if(p.automatedComplete&&p.followUp?.delivery.failed)return {tone:'warning',text:t('Review available · delivery retrying')};
  if(p.automatedComplete&&hasBackgroundWork(p))return {tone:'success',text:t('Review available · background activity')};
  if(p.automatedComplete){
    const pages=queuePages(p);
    // The workflow can be finished while the page counter is still short (Bloco, 21 of 23).
    if(pages.total>0&&pages.completed<pages.total)return {tone:'warning',text:t('{0} / {1} pages processed',pages.completed,pages.total)};
    return {tone:'success',text:t('Processing complete')};
  }
  // A website blocking its capture, or a file that cannot be read as it is, is settled and shown as such, never as a
  // Rockingest failure (16k).
  const blocking=p.issues.find(issue=>(issue.kind==='defect'||issue.kind==='external')&&!captureBlocked(issue));
  if(blocking)return {tone:'danger',text:t('Needs attention: {0}',t(blocking.message))};
  const settled=captureBlockText(p.issues,now);
  if(settled)return {tone:'warning',text:settled};
  if(p.issues.some(issue=>issue.kind==='paused'))return {tone:'warning',text:t('Processing is paused')};
  if(waitingTurn)return {tone:'secondary',text:t('Queued: waiting its turn')};
  const idleMinutes=p.lastProgressAt?(now-Date.parse(p.lastProgressAt))/60000:null;
  if(idleMinutes!==null&&idleMinutes>=60)return {tone:'warning',text:t('No progress for {0}',processingDuration(Math.round(idleMinutes*60)))};
  const wait=p.interpretation?.throughput?.waitReason;
  if(wait&&!p.details?.current.length)return {tone:'secondary',text:t('Waiting: {0}',waitReasonText(wait))};
  return {tone:'success',text:t('Running')};
}

const followUpLabels={map:'Refining map positions',access:'Checking access and parking',topo:'Refining topo details',recheck:'Rechecking source evidence'} as const;
export function SourceFollowUp({progress:p}:{progress:SourceProgress}){
  const next=p.followUp;if(!next||(!next.delivery.pending&&!next.work.length))return null;
  return <div role="group" aria-label={t('Background activity')} className="processing-review-summary"><div>
    <Text strong>{t('Background activity')}</Text>
    {p.automatedComplete?<Text className="source-progress-line">{t('Your facts and review decisions remain available.')}</Text>:null}
    {next.delivery.pending?<Text type={next.delivery.failed?'warning':'secondary'} className="source-progress-line">
      {t('{0} climbs waiting for delivery',next.delivery.pending)}
      {next.delivery.failed?` · ${t('{0} retrying automatically',next.delivery.failed)}`:''}
    </Text>:null}
    {next.work.map(work=><Text key={work.kind} type={work.failed?'warning':'secondary'} className="source-progress-line">
      {t(followUpLabels[work.kind])} · {t('{0} tasks remaining',work.pending)}
      {work.pages?` · ${t('{0} pages in scope',work.pages)}`:''}
      {work.failed?` · ${t('{0} retrying automatically',work.failed)}`:''}
    </Text>)}
  </div></div>;
}

export function SourceProcessing({progress:p,kind,onHistory}:{progress:SourceProgress;kind:'file'|'web';onHistory:()=>void}){
  const d=p.details;
  if(!d)return <div className="processing-fallback"><SourceCaptureProgress progress={p} kind={kind}/><SourceReviewProgress progress={p}/><SourceActivityProgress progress={p} nextCheckAt={null}/><SourceFollowUp progress={p}/></div>;
  const runElapsed=p.interpretation?.schemaVersion===3?p.interpretation.wallSeconds:p.workflow?.timing?.runRealSeconds;
  const stages=[...d.stages].sort((a,b)=>stageOrder.indexOf(a.key)-stageOrder.indexOf(b.key));
  const pace=processingPace(p,p.verification.completed),health=processingHealth(p),rechecking=recheckingPages(p);
  const blocking=p.issues.filter(issue=>(issue.kind==='defect'||issue.kind==='external')&&!captureBlocked(issue));
  const settled=p.issues.filter(captureBlocked),settledText=captureBlockText(settled);
  const interpretation=p.interpretation;
  const blockers=interpretation?.schemaVersion===3?interpretation.stages.interpretation.blocked+interpretation.stages.reconciliation.blocked:0;
  // What the source gave, as climbs, first; how far its reading is, after (user, 2026-11-21).
  const climbs=hasClimbs(p.climbs)?climbCounts(p.climbs):undefined;
  return <>
    <div className="processing-review-summary" role="group" aria-label={t('Current processing run')}><div>
      <Text strong>{climbs?<>{climbs.inRockSuite===null?t('Not in RockSuite yet'):t(climbs.inRockSuite===1?'1 climb in RockSuite':'{0} climbs in RockSuite',climbs.inRockSuite)} · {t('{0} on the way',climbs.onTheWay)}</>
        :t('No climbs from this source yet')} · {t('{0} / {1} pages processed',d.fullyProcessedPages,p.verification.total??'…')}</Text>
      {p.proposals?.awaiting?<Text strong type="success" className="source-progress-line">{t(p.proposals.awaiting===1?'1 climb to review':'{0} climbs to review',p.proposals.awaiting)}</Text>:null}
      {climbs?.holds.map(hold=><Text key={hold.text} type="warning" className="source-progress-line">{t('{0} held, waiting for {1}',hold.count,hold.text)}</Text>)}
      {climbs?.failed?<Text type="danger" className="source-progress-line">{t(climbs.failed===1?'1 climb needs recovery':'{0} climbs need recovery',climbs.failed)}</Text>:null}
      {rechecking>0?<Text type="secondary" className="source-progress-line">{t('{0} pages awaiting rechecks',rechecking)}</Text>:null}
      <Text type={health.tone==='secondary'?'secondary':health.tone} className="source-progress-line">{health.text}</Text>
      {!p.automatedComplete?<Text type="secondary" className="source-progress-line">
        {paceText(pace)}
      </Text>:null}
      <Text type="secondary" className="source-progress-line">{runElapsed===undefined?t('Current-run timing was not recorded.')
        :<>{t('Current run elapsed: {0}',processingDuration(runElapsed))} · {t('Includes pauses and waiting time.')}</>}</Text>
    </div><Button icon={<History size={17}/>} onClick={onHistory}>{t('Processing history')}</Button></div>
    <SourceFollowUp progress={p}/>
    <ol className="processing-stages" aria-label={t('Source processing stages')}>
      {stages.map((stage,index)=><Stage value={stage} index={index} kind={kind} key={stage.key}/>)}
      <li className={`processing-stage processing-stage-${p.automatedComplete?'complete':'pending'}`}>
        <span className="processing-stage-icon" aria-hidden="true">{p.automatedComplete?<Check size={16}/>:stages.length+1}</span>
        <div className="processing-stage-content"><Text strong className="processing-stage-title">{t('Pages read')}</Text>
          <Text type="secondary" className="processing-state">{t(p.automatedComplete?'Initial processing complete':'Available so far')}</Text>
          <Text className="processing-page-count">{t('{0} / {1} pages',d.fullyProcessedPages,p.verification.total??'…')}</Text>
        </div>
      </li>
    </ol>
    {p.website&&p.website.editions.length>1?<div className="guidebook-editions" role="group" aria-label={t('Guidebook editions')}>
      {p.website.editions.map(edition=><div key={edition.language}><Text strong>{edition.language==='pt'?'Português':edition.language==='en'?'English':edition.language.toUpperCase()}</Text>
        <Text>{edition.constructed?t('{0} / {1} guidebook pages ready',edition.readyPages,edition.pages??'…'):t('Building and checking the guidebook')}</Text></div>)}
    </div>:null}
    {blockers>0?<Text type="danger" className="source-progress-line">{blockers===1?t('1 technical blocker remains'):t('{0} technical blockers remain',blockers)}</Text>:null}
    {blocking.length?<Alert type={blocking.some(issue=>issue.kind==='defect')?'error':'warning'} showIcon message={sentence(t(p.activity))}
      description={blocking.map((issue,index)=><div key={index}>{t(issue.stage)}: {t(issue.message)}
        {issue.retryAt?` · ${t('Automatic retry: {0}',date(issue.retryAt))}`:''}</div>)}/>:null}
    {settledText?<Alert type="warning" showIcon message={settledText} description={<>
      {settled.map((issue,index)=><div key={index}>{t(issue.stage)}: {captureBlockDetail(issue)}</div>)}
      {settled.some(websiteBlocked)?<div>{t("Rockingest never works around a website's block. If the publisher has another official address, add it as a source.")}</div>:null}
      {settled.some(fileBlocked)?<div>{t('A corrected or smaller copy, or the same guide as ZIP, can be uploaded as a new source; it is read at once.')}</div>:null}</>}/>:null}
    <Collapse ghost className="processing-explanation" items={[{key:'technical',label:t('Technical details'),forceRender:true,children:<>
      <div className="processing-status"><Clock3 size={16} aria-hidden="true"/>
        <div>{d.current.length?d.current.map((work,index)=><Text key={index} className="source-progress-line">
          {t(labels[work.stage])}{work.pageNumber!==null?` · ${t('Page {0}',work.pageNumber)}`:''} · {t('attempt {0}',work.attempt)} · {processingDuration(work.elapsedSeconds)}
        </Text>):<Text>{sentence(t(p.automatedComplete?(hasBackgroundWork(p)?'Initial processing is complete; background activity continues.':'All automated work is complete.'):p.issues.length?p.activity:'Waiting for the next processing slot.'))}</Text>}
        <Text type="secondary" className="source-progress-line">{t('Last progress: {0}',progressAge(p.lastProgressAt))}</Text></div>
      </div>
      {interpretation?<div className="processing-review-summary" role="group" aria-label={t('Source understanding')}><div>
        <Text strong>{t('{0} / {1} source sections and images verified',
          interpretation.schemaVersion===3?interpretation.stages.interpretation.verified:interpretation.units.complete,
          interpretation.schemaVersion===3?interpretation.stages.interpretation.required:interpretation.units.total)}</Text>
        <Text type="secondary" className="source-progress-line">{t('Sections and images are checked individually; a page counts as processed when all of its checks finish.')}</Text>
        {interpretation.schemaVersion===3?<>
          <Text type="secondary" className="source-progress-line">{t('{0} / {1} source comparisons verified',
            interpretation.stages.reconciliation.verified,interpretation.stages.reconciliation.required)}</Text>
          {(interpretation.stages.interpretation.settled??0)+(interpretation.stages.reconciliation.settled??0)>0?
            <Text type="secondary" className="source-progress-line">{t('{0} checks finished without full AI verification; their facts are marked uncertain for review',
              (interpretation.stages.interpretation.settled??0)+(interpretation.stages.reconciliation.settled??0))}</Text>:null}
          {interpretation.stages.reconciliation.sourceConflicts>0?<Text type="secondary" className="source-progress-line">
            {t('{0} source disagreements checked and retained for review',interpretation.stages.reconciliation.sourceConflicts)}</Text>:null}
          <Text type="secondary" className="source-progress-line">{t('Last hour: {0} checks accepted · {1} reopened',
            interpretation.semanticProgress.newlyVerified60,interpretation.semanticProgress.regressions60)}</Text>
        </>:null}
        <Text type="secondary" className="source-progress-line">{t('Recorded interpretation activity for this source version: {0}',
          processingDuration(interpretation.activeSeconds))}</Text>
        <Text type="secondary" className="source-progress-line">{t('{0} findings resolved · {1} awaiting resolution',interpretation.findings.resolved,interpretation.findings.open)}</Text>
        <Text type="secondary" className="source-progress-line">{t('{0} linked topo features ready',interpretation.readyFeatures)}</Text>
        {interpretation.referenceImages>0?<Text type="secondary" className="source-progress-line">{t('{0} topo images retained as references; detailed lines not mapped',interpretation.referenceImages)}</Text>:null}
        {interpretation.throughput?<div role="group" aria-label={t('Processing rate')} className="processing-throughput">
          {interpretation.throughput.windows.map(window=><Text key={window.minutes} type="secondary" className="source-progress-line">
            {t('Last {0} min: {1} pages extracted · {2} verified · {3} reopened',window.minutes,
              window.extraction.completed,window.verification.completed,window.verification.reopened)}
          </Text>)}
          <Text type="secondary" className="source-progress-line">{t('{0} AI workers available · {1} operations queued',interpretation.throughput.workersAvailable,interpretation.throughput.queuedUnits)}</Text>
          {interpretation.throughput.waitReason?<Text type="secondary" className="source-progress-line">
            {t('Waiting: {0}',waitReasonText(interpretation.throughput.waitReason))} · {t('Oldest wait: {0}',processingDuration(interpretation.throughput.oldestQueuedSeconds))}
          </Text>:null}
        </div>:null}
      </div></div>:null}
      {p.website?<Text type="secondary" className="source-progress-line">{t('{0} website documents captured',p.capture.pages??0)}</Text>:null}
      <Text type="secondary" className="source-progress-line">{t('{0} AI verification attempts · {1} correction attempts',d.verificationAttempts,d.correctionAttempts)}</Text>
      {p.issues.filter(issue=>issue.kind==='wait').map((issue,index)=><Text key={index} type="secondary" className="source-progress-line">
        {t(issue.stage)}: {t(issue.message)}{issue.retryAt?` · ${t('Automatic retry: {0}',date(issue.retryAt))}`:''}</Text>)}
    </>},{key:'timing',label:t('Historical timing and page-count details'),children:<>
      <Paragraph>{t('Processed pages have finished automated checks at least once. Later rechecks are counted separately. Individual facts may become available earlier.')}</Paragraph>
      <Paragraph>{t('{0} pages processed',d.fullyProcessedPages)}</Paragraph>
      {interpretation?<>
        <Paragraph>{t('Source sections and original images are interpreted together. Review pages show the resulting evidence; page layout does not create extra interpretation work.')}</Paragraph>
        <Paragraph>{t('{0} / {1} interpretations passed their first independent review',interpretation.firstPass.accepted,interpretation.firstPass.total)}</Paragraph>
        <Paragraph>{t('{0} provider responses reused · {1} new calls',interpretation.providerCalls.reused,interpretation.providerCalls.paid)}</Paragraph>
      </>:null}
      <ProcessingTimingHistory details={d}/>
      <Paragraph type="secondary">{t('OCR runs only where needed. Website reconstruction arranges captured text and images into coherent review pages.')}</Paragraph>
    </>}]} />
  </>;
}

function ChangeList({sourceId,id}:{sourceId:string;id:string}){
  const [data,setData]=useState<ProcessingChanges>(),[error,setError]=useState<string>();
  useEffect(()=>{let live=true;void ingestApi.processingChanges(sourceId,id).then(value=>{if(live)setData(value);}).catch(err=>{if(live)setError(String(err));});return()=>{live=false;};},[sourceId,id]);
  if(error)return <Alert type="error" message={error}/>;
  if(!data)return <Spin aria-label={t('Loading changes')}/>;
  if(!data.available)return <Text type="secondary">{t('Before and after values were not recorded for this attempt.')}</Text>;
  const value=(item:unknown)=>item===null?t('Absent'):typeof item==='string'?item:JSON.stringify(item,null,2);
  return <div className="processing-changes">{data.items.length?data.items.map((change,index)=><section key={index} className="processing-change">
    <Text strong>{change.subject} · {change.field}</Text><div className="processing-change-values">
      <div><Text type="secondary">{t('Before')}</Text><pre>{value(change.before)}</pre></div>
      <div><Text type="secondary">{t('After')}</Text><pre>{value(change.after)}</pre></div>
    </div></section>):<Text>{t('The candidate values did not change; its evidence was checked again.')}</Text>}
    {data.amendment?<Collapse ghost items={[{key:'amendment',label:t('Exact recorded amendment'),children:<pre className="processing-json">{JSON.stringify(data.amendment,null,2)}</pre>}]} />:null}
  </div>;
}

export function ProcessingHistoryDrawer({source,onClose}:{source:{sourceId:string;documentId:string;displayName:string}|undefined;onClose:()=>void}){
  const [data,setData]=useState<ProcessingHistory>(),[error,setError]=useState<string>(),[offset,setOffset]=useState(0),[category,setCategory]=useState('all');
  // One reading at a time: on a large guide one reading outlasts the 15 s poll (latestReading).
  const reader=useMemo(()=>source?latestReading(()=>ingestApi.processingHistory(source.sourceId,source.documentId,offset,category),
    next=>{setData(next);setError(undefined);},err=>setError(err instanceof Error?err.message:String(err))):undefined,[source,offset,category]);
  useEffect(()=>{setData(undefined);reader?.request();const interval=setInterval(()=>{if(document.visibilityState==='visible')reader?.poll();},15000);
    return()=>{reader?.cancel();clearInterval(interval);};},[reader]);
  useEffect(()=>{setOffset(0);setCategory('all');},[source?.sourceId]);
  return <Drawer open={Boolean(source)} onClose={onClose} title={t('Processing history')} width="min(860px, 100vw)" className="processing-history-drawer" destroyOnHidden>
    <Paragraph strong>{source?.displayName}</Paragraph>
    <Paragraph type="secondary">{t('Actual processing attempts, source corrections and deployed software changes. Human review is separate.')}</Paragraph>
    <div className="processing-history-controls"><Select aria-label={t('History category')} value={category} onChange={value=>{setCategory(value);setOffset(0);}}
      options={[{value:'all',label:t('All processing')},{value:'verification',label:t('AI verification')},{value:'correction',label:t('Corrections')},{value:'patch',label:t('Software changes')}]}/>
      <Button icon={<RefreshCw size={16}/>} onClick={()=>reader?.request()}>{t('Refresh')}</Button></div>
    {error?<Alert type="error" message={error}/>:null}
    {!data&&!error?<Spin aria-label={t('Loading history')}/>:null}
    {data&&!data.items.length?<Empty description={t('No recorded activity in this category.')}/>:null}
    {data?<><p role="status" className="processing-history-count">{t('{0} recorded entries',data.total)}</p>
      <ol className="processing-history-list">{data.items.map(entry=><li key={entry.id}>
        <div className="processing-history-heading"><Text strong>{t(labels[entry.stage])}{entry.pageNumber!==null?` · ${t('Page {0}',entry.pageNumber)}`:''}</Text>
          <Tag color={entry.outcome==='accepted'||entry.outcome==='deployed'?'green':entry.outcome==='failed'||entry.outcome==='rejected'?'gold':'default'}>{t(outcomes[entry.outcome])}</Tag></div>
        <Text type="secondary" className="source-progress-line">{date(entry.startedAt)}{entry.stage!=='patch'?` · ${t('attempt {0}',entry.attempt)}`:''}</Text>
        {entry.summary?<Paragraph>{entry.summary}</Paragraph>:null}
        {entry.commit?<Text code>{entry.commit.slice(0,12)}</Text>:null}
        {entry.issues.length?<ul className="processing-history-issues">{entry.issues.map((issue,index)=><li key={index}>{issue}</li>)}</ul>:null}
        {entry.stage!=='patch'?<Text type="secondary" className="source-progress-line">{entry.model?`${entry.model} · `:''}
          {t('Elapsed: {0}',processingDuration(entry.elapsedSeconds))} · {entry.activeSeconds===null?t('Active time not recorded'):t('Active: {0}',processingDuration(entry.activeSeconds))}</Text>:null}
        {entry.hasChanges&&source?<Collapse ghost items={[{key:entry.id,label:t('Inspect before and after'),children:<ChangeList sourceId={source.sourceId} id={entry.id}/>}]} />:null}
      </li>)}</ol>
      {data.total>25?<Pagination current={offset/25+1} pageSize={25} total={data.total} showSizeChanger={false} onChange={page=>setOffset((page-1)*25)}/>:null}
    </>:null}
  </Drawer>;
}
