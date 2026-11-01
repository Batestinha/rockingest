import {Alert,Button,Collapse,Drawer,Empty,Pagination,Progress,Select,Spin,Tag,Typography} from 'antd';
import {Check,Clock3,History,LoaderCircle,RefreshCw} from 'lucide-react';
import {useCallback,useEffect,useRef,useState} from 'react';
import type {ProcessingChanges,ProcessingDetails,ProcessingHistory,SourceProgress} from '@topomare/rockingest-core';
import {ingestApi} from './api.js';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {SourceCaptureProgress,SourceReviewProgress,SourceActivityProgress,progressAge} from './SourceProgress.js';

const {Text,Paragraph}=Typography;
const labels={ocr:'OCR and text cleanup',conversion:'HTML page reconstruction',capture:'Pages captured',extraction:'Pages fully extracted',
  verification:'Pages AI verified',correction:'Corrections',parser_improvement:'Improving extraction',patch:'Software changes'} as const;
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
function Stage({value,index}:{value:ProcessingDetails['stages'][number];index:number}){
  const done=['complete','not_needed'].includes(value.state);
  const count=value.state==='not_needed'?t('Native text is readable'):value.state==='unrecorded'?t('Earlier cleanup was not recorded'):
    t('{0} / {1} pages',value.completed,value.total??'…');
  return <li className={`processing-stage processing-stage-${value.state}`}>
    <span className="processing-stage-icon" aria-hidden="true">{done?<Check size={16}/>:value.state==='running'?<LoaderCircle size={16}/>:index+1}</span>
    <div className="processing-stage-content"><Text className="processing-stage-title" strong>{t(labels[value.key])}</Text>
      <Text type="secondary" className="processing-state">{t(states[value.state])}</Text>
      <Text className="processing-page-count">{count}</Text>
      {value.total!==null&&value.total>0?<Progress percent={Math.min(100,value.completed/value.total*100)} showInfo={false} size="small"
        aria-label={t('{0}: {1} of {2} pages',t(labels[value.key]),value.completed,value.total)}
        status={done?'success':'normal'}/>:null}
    </div></li>;
}

export function SourceProcessing({progress:p,kind,onHistory}:{progress:SourceProgress;kind:'file'|'web';onHistory:()=>void}){
  const d=p.details;
  if(!d)return <div className="processing-fallback"><SourceCaptureProgress progress={p} kind={kind}/><SourceReviewProgress progress={p}/><SourceActivityProgress progress={p} nextCheckAt={null}/></div>;
  const runElapsed=p.interpretation?.schemaVersion===3?p.interpretation.wallSeconds:p.workflow?.timing?.runRealSeconds;
  return <>
    <div className="processing-review-summary" role="group" aria-label={t('Current processing run')}><div>
      <Text strong>{runElapsed===undefined?t('Current-run timing was not recorded.'):t('Current run elapsed: {0}',processingDuration(runElapsed))}</Text>
      {runElapsed!==undefined?<Text type="secondary" className="source-progress-line">{t('Includes pauses and waiting time.')}</Text>:null}
    </div></div>
    <ol className="processing-stages" aria-label={t('Source processing stages')}>
      {d.stages.map((stage,index)=><Stage value={stage} index={index} key={stage.key}/>)}
      <li className={`processing-stage processing-stage-${p.automatedComplete?'complete':'pending'}`}>
        <span className="processing-stage-icon" aria-hidden="true">{p.automatedComplete?<Check size={16}/>:5}</span>
        <div className="processing-stage-content"><Text strong className="processing-stage-title">{t('Pages ready for review')}</Text>
          <Text type="secondary" className="processing-state">{t(p.automatedComplete?'Processing complete':'Available so far')}</Text>
          <Text className="processing-page-count">{t('{0} / {1} pages',d.fullyProcessedPages,p.verification.total??'…')}</Text>
          <Text>{t('{0} individual facts',p.facts.ready)}</Text>
        </div>
      </li>
    </ol>
    {p.interpretation?<div className="processing-review-summary" role="group" aria-label={t('Source understanding')}>
      <div><Text strong>{t('{0} / {1} source sections and images verified',
        p.interpretation.schemaVersion===3?p.interpretation.stages.interpretation.verified:p.interpretation.units.complete,
        p.interpretation.schemaVersion===3?p.interpretation.stages.interpretation.required:p.interpretation.units.total)}</Text>
        {p.interpretation.schemaVersion===3?<>
          <Text type="secondary" className="source-progress-line">{t('{0} / {1} source comparisons verified',
            p.interpretation.stages.reconciliation.verified,p.interpretation.stages.reconciliation.required)}</Text>
          {p.interpretation.stages.interpretation.blocked+p.interpretation.stages.reconciliation.blocked>0?
            <Text type="danger" className="source-progress-line">{t('{0} technical blockers remain',
              p.interpretation.stages.interpretation.blocked+p.interpretation.stages.reconciliation.blocked)}</Text>:null}
          {(p.interpretation.stages.interpretation.settled??0)+(p.interpretation.stages.reconciliation.settled??0)>0?
            <Text type="secondary" className="source-progress-line">{t('{0} checks finished without full AI verification; their facts are marked uncertain for review',
              (p.interpretation.stages.interpretation.settled??0)+(p.interpretation.stages.reconciliation.settled??0))}</Text>:null}
          {p.interpretation.stages.reconciliation.sourceConflicts>0?<Text type="secondary" className="source-progress-line">
            {t('{0} source disagreements checked and retained for review',p.interpretation.stages.reconciliation.sourceConflicts)}</Text>:null}
          <Text type="secondary" className="source-progress-line">{t('Last hour: {0} checks accepted · {1} reopened',
            p.interpretation.semanticProgress.newlyVerified60,p.interpretation.semanticProgress.regressions60)}</Text>
        </>:null}
        <Text type="secondary" className="source-progress-line">{t('Recorded interpretation activity for this source version: {0}',
          processingDuration(p.interpretation.activeSeconds))}</Text>
        <Text type="secondary" className="source-progress-line">{t('{0} findings resolved · {1} awaiting resolution',p.interpretation.findings.resolved,p.interpretation.findings.open)}</Text>
        <Text type="secondary" className="source-progress-line">{t('{0} linked topo features ready',p.interpretation.readyFeatures)}</Text>
        {p.interpretation.referenceImages>0?<Text type="secondary" className="source-progress-line">{t('{0} topo images retained as references; detailed lines not mapped',p.interpretation.referenceImages)}</Text>:null}
        {p.interpretation.throughput?<div role="group" aria-label={t('Processing rate')} className="processing-throughput">
          {p.interpretation.throughput.windows.map(window=><Text key={window.minutes} className="source-progress-line">
            {t('Net pages in last {0} min: {1} extracted · {2} AI verified',window.minutes,window.extraction.net,window.verification.net)}
            {window.verification.reopened?` · ${t('{0} pages reopened',window.verification.reopened)}`:''}
          </Text>)}
          <Text type="secondary" className="source-progress-line">{t('{0} AI workers available · {1} operations queued',p.interpretation.throughput.workersAvailable,p.interpretation.throughput.queuedUnits)}</Text>
          {p.interpretation.throughput.waitReason?<Text type="secondary" className="source-progress-line">
            {t('Waiting: {0}',t(p.interpretation.throughput.waitReason.replaceAll('_',' ')))} · {t('Oldest wait: {0}',processingDuration(p.interpretation.throughput.oldestQueuedSeconds))}
          </Text>:null}
        </div>:null}
      </div></div>:null}
    {p.website?<div className="guidebook-editions" role="group" aria-label={t('Guidebook editions')}>
      <Text type="secondary">{t('{0} website documents captured',p.capture.pages??0)}</Text>
      {p.website.editions.map(edition=><div key={edition.language}><Text strong>{edition.language==='pt'?'Português':edition.language==='en'?'English':edition.language.toUpperCase()}</Text>
        <Text>{edition.constructed?t('{0} / {1} guidebook pages ready',edition.readyPages,edition.pages??'…'):t('Building and checking the guidebook')}</Text></div>)}
    </div>:null}
    <div className="processing-status"><Clock3 size={16} aria-hidden="true"/>
      <div>{d.current.length?d.current.map((work,index)=><Text key={index} className="source-progress-line">
        {t(labels[work.stage])}{work.pageNumber!==null?` · ${t('Page {0}',work.pageNumber)}`:''} · {t('attempt {0}',work.attempt)} · {processingDuration(work.elapsedSeconds)}
      </Text>):<Text>{t(p.automatedComplete?'All automated work is complete.':p.issues.length?p.activity:'Waiting for the next processing slot.')}</Text>}
      <Text type="secondary" className="source-progress-line">{t('Last progress: {0}',progressAge(p.lastProgressAt))}</Text></div>
    </div>
    {p.issues.length?<Alert type="warning" showIcon message={t(p.activity)} description={p.issues[0]?.retryAt?t('Automatic retry: {0}',date(p.issues[0].retryAt)):undefined}/>:null}
    <div className="processing-review-summary"><div><Text strong>{t('{0} AI verification attempts · {1} correction attempts',d.verificationAttempts,d.correctionAttempts)}</Text>
      <Text type="secondary" className="source-progress-line">{t('Checks run on sections and images. A page is verified when all its checks finish.')}</Text>
    </div><Button icon={<History size={17}/>} onClick={onHistory}>{t('Processing history')}</Button></div>
    <Collapse ghost className="processing-explanation" items={[{key:'timing',label:t('Historical timing and page-count details'),children:<>
      <Paragraph>{t('Pages fully processed have completed all automated checks. Individual facts may become available earlier.')}</Paragraph>
      <Paragraph>{t('{0} pages fully processed · {1} facts reviewed by a person',d.fullyProcessedPages,p.facts.reviewed)}</Paragraph>
      {p.interpretation?<>
        <Paragraph>{t('Source sections and original images are interpreted together. Review pages show the resulting evidence; page layout does not create extra interpretation work.')}</Paragraph>
        <Paragraph>{t('{0} / {1} interpretations passed their first independent review',p.interpretation.firstPass.accepted,p.interpretation.firstPass.total)}</Paragraph>
        <Paragraph>{t('{0} provider responses reused · {1} new calls',p.interpretation.providerCalls.reused,p.interpretation.providerCalls.paid)}</Paragraph>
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
  const generation=useRef(0);
  const load=useCallback(async()=>{if(!source)return;const attempt=++generation.current;
    try{const next=await ingestApi.processingHistory(source.sourceId,source.documentId,offset,category);if(attempt===generation.current){setData(next);setError(undefined);}}
    catch(err){if(attempt===generation.current)setError(err instanceof Error?err.message:String(err));}
  },[source,offset,category]);
  useEffect(()=>{setData(undefined);void load();const interval=setInterval(()=>{if(document.visibilityState==='visible')void load();},15000);
    return()=>{generation.current++;clearInterval(interval);};},[load]);
  useEffect(()=>{setOffset(0);setCategory('all');},[source?.sourceId]);
  return <Drawer open={Boolean(source)} onClose={onClose} title={t('Processing history')} width="min(860px, 100vw)" className="processing-history-drawer" destroyOnHidden>
    <Paragraph strong>{source?.displayName}</Paragraph>
    <Paragraph type="secondary">{t('Actual processing attempts, source corrections and deployed software changes. Human review is separate.')}</Paragraph>
    <div className="processing-history-controls"><Select aria-label={t('History category')} value={category} onChange={value=>{setCategory(value);setOffset(0);}}
      options={[{value:'all',label:t('All processing')},{value:'verification',label:t('AI verification')},{value:'correction',label:t('Corrections')},{value:'patch',label:t('Software changes')}]}/>
      <Button icon={<RefreshCw size={16}/>} onClick={()=>void load()}>{t('Refresh')}</Button></div>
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
