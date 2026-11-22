import { t } from "./i18n.js";
import { getPreferences } from "./workspace-preferences.js";
import { useWorkspacePreferences } from "./use-workspace-preferences.js";
import {Alert,App,Button,Checkbox,Collapse,Drawer,Empty,Input,InputNumber,Mentions,Modal,Pagination,Progress,Segmented,Select,Space,Spin,Table,Tabs,Tag,Tree,Typography,Switch} from 'antd';
import {ArrowLeft,BookOpen,Check,ChevronDown,ChevronLeft,ChevronRight,CornerDownRight,FilePlus2,Globe2,Plus,Search,SlidersHorizontal,Trash2} from 'lucide-react';
import {useCallback,useEffect,useMemo,useRef,useState,type Key} from 'react';
import type {FactWorkspace,SourceProgress,ReviewFact,SourceFactSubject as ReviewSubject,SourceDefaultsSchema,SourceOverviewV2Schema,SourceCategory} from '@topomare/rockingest-core';
import type {z} from 'zod';
import {ApiError,ingestApi,uploadDocument,archiveWorkspace,type WorkspaceAccess} from './api.js';
import {CapturedSource} from './CapturedSource.js';
import {collapseRepeatedFacts,coveredFacts,factReference,promptMentions,reviewPageGroups} from '@topomare/rockingest-core';
import {FactSourceEvidence,type EvidenceMemory} from './FactSourceEvidence.js';
import {FactRows} from './FactRows.js';
import {FactValueEditor} from './FactValueEditor.js';
import {subjectTitle,valueText,fieldLabel,factFieldLabel,rowFields,pageInterpretationMessage} from './factReviewPresentation.js';
import {refreshFeedbackDraft} from './factFeedbackDraft.js';
import {sourceFamilies,sourceOrigin} from './sourceHierarchy.js';
import {startSourcePolling} from './sourcePolling.js';
import {SourceProcessing,ProcessingHistoryDrawer,processingHealth} from './SourceProcessing.js';
import {queuePages,queueSection,recheckingPages,type QueueSection,processingOrder,queueMoving,waitingItsTurn} from './sourceQueue.js';
import {SourceRemoval} from './SourceRemoval.js';
import {WorkingNow} from './WorkingNow.js';
import {ClimbImports} from './ClimbImports.js';
import {ProposalReview} from './ProposalReview.js';
import {SourceClimbLedgerPanel} from './SourceClimbLedger.js';
import {CategoryBadges,CategoryFilter,CategoryManager,CategoryPicker,SourceCategoryEditor,categoryFilterKey,savedCategoryFilter} from './SourceCategories.js';
import {collapsedFactCount,filterReviewSubjects,needsFactReview,reviewCounts,reviewSubjectWindow,secondaryFacts} from './reviewCounts.js';
import {addEvidence,emptyEvidence,evidenceChunks,pollDelay,withEvidence,type EvidenceCache} from './factEvidence.js';
import {captureBlocked,fileBlocked,websiteBlocked} from './captureBlock.js';
import {climbCounts,hasClimbs} from './climbStates.js';
// Expected waits are explained in the processing details; only defects and
// external blockers are problems worth flagging on the source card. A website
// blocking its capture, or a file that cannot be read as it is, is a settled
// state the card states instead (16k).
const problemCount=(progress:SourceProgress)=>progress.issues
  .filter(issue=>(issue.kind==='defect'||issue.kind==='external')&&!captureBlocked(issue)).reduce((sum,issue)=>sum+issue.count,0);

const {Title,Text,Paragraph}=Typography;
const ROW_BATCH=30;
// Sources is organised around climbs: what each source gave, what is on its way, what is held and why (user, 2026-11-21).
// Facts are the evidence behind climbs, not the work.
export const sourceStatus={processing:'In progress',ready_for_review:'To review',reviewed:'Done'} as const;
export const sourceStatusCopy={ready_for_review:'Climbs from these sources wait for your review before they are imported into RockDB and Rockdev.',
  processing:'Rockingest is reading these sources and preparing their climbs. Climbs already imported are in RockDB and Rockdev.',
  reviewed:'Rockingest has finished reading these sources. Websites are still checked for changes on their schedule.'} as const;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('The request could not be completed.');
const date=(value:string|null)=>value?new Date(value).toLocaleString(getPreferences().language === 'pt' ? 'pt-PT' : 'en-GB'):'';
type Overview=z.infer<typeof SourceOverviewV2Schema>;
type Defaults=z.infer<typeof SourceDefaultsSchema>;
type Intake={id:string;file?:File;url?:string;name:string;edition:string;publicationDate:string;scope:Defaults['scope'];days:number;progress:number;categoryIds:string[];
  sourceId?:string;done?:boolean;error?:string|undefined};

function SourceIntake({open,onClose,onAdded}:{open:boolean;onClose:()=>void;onAdded:()=>void}){
  useWorkspacePreferences();
  const [defaults,setDefaults]=useState<Defaults>({checkIntervalMinutes:43200,scope:'website'});
  const [items,setItems]=useState<Intake[]>([]),[urls,setUrls]=useState(''),[busy,setBusy]=useState(false);
  const [categories,setCategories]=useState<SourceCategory[]>([]),[categoryError,setCategoryError]=useState<string>();
  useEffect(()=>{if(open)void ingestApi.sourceDefaults().then(setDefaults).catch(()=>undefined);},[open]);
  useEffect(()=>{if(open&&!archiveWorkspace)void ingestApi.sourceCategories().then(result=>{setCategories(result.items);setCategoryError(undefined);}).catch(reason=>setCategoryError(errorText(reason)));},[open]);
  const make=(name:string):Intake=>({id:crypto.randomUUID(),name,edition:'',publicationDate:'',scope:defaults.scope,days:defaults.checkIntervalMinutes/1440,progress:0,categoryIds:[]});
  const update=(id:string,change:Partial<Intake>)=>setItems(current=>current.map(item=>item.id===id?{...item,...change}:item));
  const stageUrls=()=>{
    const added=urls.split(/\r?\n/u).map(url=>url.trim()).filter(Boolean).map(url=>({...make(url),url}));
    setItems(current=>[...current,...added]);setUrls('');return added;
  };
  const add=async()=>{
    const all=[...items,...stageUrls()];if(!all.length)return;
    setBusy(true);
    for(const item of all.filter(item=>!item.done)){
      try{
        let sourceId=item.sourceId;
        if(!sourceId&&item.file)sourceId=(await uploadDocument(item.file,progress=>update(item.id,{progress}))).capture.id;
        if(!sourceId&&item.url)sourceId=(await ingestApi.createWebSource({startUrl:item.url,displayName:item.name,
          checkIntervalMinutes:Math.round(item.days*1440),scope:item.scope})).webSource.id;
        if(!sourceId)continue;
        update(item.id,{sourceId});
        await ingestApi.sourceLabel(sourceId,item.name,item.edition||null,item.publicationDate.trim()||undefined);
        if(item.categoryIds.length){const previous=await ingestApi.sourceCategoryAssignments(sourceId);
          await ingestApi.assignSourceCategories(sourceId,item.categoryIds,previous.categoryIds);}
        update(item.id,{done:true,progress:100,error:undefined});
      }catch(error){update(item.id,{error:errorText(error)});}
    }
    setBusy(false);onAdded();
  };
  return <Drawer title={t("Add sources")} open={open} onClose={onClose} width={620} maskClosable={!busy}
    footer={<Button type="primary" size="large" loading={busy} disabled={!items.some(item=>!item.done)&&!urls.trim()}
      icon={<Plus size={17}/>} onClick={()=>void add()}>{t("Add and process")}</Button>}>
    <Paragraph>{t("Add guidebooks, topos, gym pages or monitored URLs. Rockingest reads them unattended and imports their climbs and places into RockDB and Rockdev.")}</Paragraph>
    {categoryError?<Alert type="warning" message={categoryError} description={t('You can add sources now and assign categories later.')}/>:null}
    <label className="intake-files"><FilePlus2 size={22}/><strong>{t("Choose files")}</strong><Text type="secondary">{t("PDF, images, DOCX, ZIP or 7Z")}</Text>
      <input aria-label={t("Choose source files")} type="file" multiple accept=".pdf,.docx,.zip,.7z,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp"
        disabled={busy} onChange={event=>{const files=Array.from(event.target.files??[]);setItems(current=>[...current,...files.map(file=>({...make(file.name),file}))]);event.target.value='';}}/>
    </label>
    <Input.TextArea aria-label={t("URLs to monitor")} rows={3} placeholder={t("Paste one URL per line")} value={urls} disabled={busy} onChange={event=>setUrls(event.target.value)} onBlur={()=>{if(!busy&&urls.trim())stageUrls();}}/>
    {items.map(item=><div key={item.id} className="intake-item">
      <Space className="full-width"><Text strong>{item.file?t("File"):'URL'}</Text><Text ellipsis>{item.file?.name??item.url}</Text>
        {item.done?<Tag color="green">{t("Processing")}</Tag>:<Button aria-label={t("Remove {0}", item.name)} type="text" disabled={busy} icon={<Trash2 size={16}/>} onClick={()=>setItems(current=>current.filter(other=>other.id!==item.id))}/>}</Space>
      <Collapse ghost items={[{key:'details',label:t("Name, edition and source options"),children:<Space direction="vertical" className="full-width">
        <Input aria-label={t("Source name")} value={item.name} disabled={busy||Boolean(item.done)} onChange={event=>update(item.id,{name:event.target.value})}/>
        <Input aria-label={t("Edition (optional)")} placeholder={t("Edition (optional)")} value={item.edition} disabled={busy||Boolean(item.done)} onChange={event=>update(item.id,{edition:event.target.value})}/>
        {!archiveWorkspace?<Input aria-label={t("Publication date")} placeholder={t("Publication date (YYYY, YYYY-MM or YYYY-MM-DD)")} maxLength={10} value={item.publicationDate} disabled={busy||Boolean(item.done)} onChange={event=>update(item.id,{publicationDate:event.target.value})}/>:null}
        <CategoryPicker categories={categories} value={item.categoryIds} onChange={categoryIds=>update(item.id,{categoryIds})} disabled={busy||Boolean(item.done)}/>
        <Text type="secondary">{t('Leave blank to categorise automatically from source content.')}</Text>
        {item.url?<Space wrap><Select aria-label={t("Capture scope")} value={item.scope} disabled={busy||Boolean(item.done)} onChange={scope=>update(item.id,{scope})}
          options={[{value:'website',label:t("Same website")},{value:'section',label:t("This section")},{value:'page',label:t("This page")}]}/>
          <Text>{t("Check every")}</Text><InputNumber aria-label={t("Days between checks")} value={item.days} min={5/1440} max={365} disabled={busy||Boolean(item.done)} onChange={days=>{if(days)update(item.id,{days});}}/><Text>{t("days")}</Text></Space>:null}
      </Space>}]} />
      {busy&&item.file&&item.progress>0?<Progress percent={item.progress} size="small"/>:null}
      {item.error?<Alert type="error" message={item.error}/>:null}
    </div>)}
  </Drawer>;
}

/** A family sits in the section of its least finished source, so linked files never leave it behind. */
const sectionOrder:QueueSection[]=['processing','ready_for_review','reviewed'];
const familySection=(rows:Overview['items'])=>sectionOrder[Math.min(...rows.map(row=>sectionOrder.indexOf(queueSection(row.progress))))]!;

type SectionCounts=Partial<Record<QueueSection|'pending',number>>;
const SOURCES_TAB_KEY='rockingest.sources.tab';
/** Processing, ready for review and all facts decided are workspaces of their own, behind tabs (user, 2026-11-12):
 * each keeps its own search, page and open rows, and the server pages and counts its sources on their own. */
export function SourcesHome({access,onOpen}:{access:WorkspaceAccess;onOpen:(id:string)=>void}){
  useWorkspacePreferences();
  const [adding,setAdding]=useState(false),[reload,setReload]=useState(0),[counts,setCounts]=useState<SectionCounts>({});
  const [managingCategories,setManagingCategories]=useState(false),[mode,setMode]=useState<Overview['operationMode']>();
  const [tab,setTab]=useState<QueueSection>(()=>{try{const saved=localStorage.getItem(SOURCES_TAB_KEY);return (sectionOrder as string[]).includes(saved??'')?saved as QueueSection:'processing';}catch{return 'processing';}});
  const choose=(key:string)=>{setTab(key as QueueSection);try{localStorage.setItem(SOURCES_TAB_KEY,key);}catch{/* Private storage may be off. */}};
  return <div className="sources-home"><div className="page-heading"><div><Title level={1}>{t("Sources")}</Title></div>
    {access.operate?<Button type="primary" size="large" icon={<Plus size={18}/>} onClick={()=>setAdding(true)}>{t("Add sources")}</Button>:null}</div>
    <Tabs className="sources-tabs" activeKey={tab} onChange={choose} items={sectionOrder.filter(status=>status!=='ready_for_review'||mode!=='automatic'
      ||Boolean(counts.ready_for_review)||tab===status).map(status=>({key:status,
      label:<span title={t(sourceStatusCopy[status])}>{t(sourceStatus[status])}{counts[status]!==undefined?<Text type="secondary" className="sources-tab-count"> {counts[status]}</Text>:null}</span>,
      children:<SourcesWorkspace status={status} active={tab===status} access={access} onOpen={onOpen} onCounts={setCounts} onMode={setMode} reload={reload} onManageCategories={()=>setManagingCategories(true)}/>}))}/>
    <SourceIntake open={adding} onClose={()=>setAdding(false)} onAdded={()=>setReload(value=>value+1)}/>
    {!archiveWorkspace&&access.configure?<CategoryManager open={managingCategories} onClose={()=>setManagingCategories(false)} onChanged={()=>setReload(value=>value+1)}/>:null}
  </div>;
}

function SourcesWorkspace({status:workspaceStatus,active,access,onOpen,onCounts,onMode,reload,onManageCategories}:{status:QueueSection;active:boolean;access:WorkspaceAccess;
  onOpen:(id:string)=>void;onCounts:(counts:SectionCounts)=>void;onMode:(mode:Overview['operationMode'])=>void;reload:number;onManageCategories:()=>void}){
  const [data,setData]=useState<Overview>(),[error,setError]=useState<string>(),[q,setQ]=useState(''),[offset,setOffset]=useState(0);
  const [category,setCategory]=useState(()=>archiveWorkspace?'all':savedCategoryFilter(workspaceStatus));
  const chooseCategory=(id:string)=>{setCategory(id);setOffset(0);setData(undefined);try{localStorage.setItem(categoryFilterKey(workspaceStatus),id);}catch{/* Storage may be disabled. */}};
  const activeRef=useRef(active);activeRef.current=active;
  const [history,setHistory]=useState<{sourceId:string;documentId:string;displayName:string}>();
  const [expanded,setExpanded]=useState(new Set<string>());
  const toggle=(sourceId:string)=>setExpanded(current=>{const next=new Set(current);if(!next.delete(sourceId))next.add(sourceId);return next;});
  const generation=useRef(0);
  const load=useCallback(async()=>{const attempt=++generation.current;
    try{const next=await ingestApi.sourcesOverview(q,offset,workspaceStatus,category);if(attempt===generation.current){
      if(offset>0&&offset>=next.total){setOffset(Math.max(0,Math.ceil(next.total/30)-1)*30);return;}
      setData(next);setError(undefined);if(next.sections)onCounts(next.sections);onMode(next.operationMode);}}
    catch(error){if(attempt===generation.current)setError(errorText(error));}
  },[q,offset,workspaceStatus,onCounts,onMode,reload,category]);
  // Only the workspace on screen keeps polling; the others refresh when their tab is opened again.
  useEffect(()=>{if(!active)return;const stop=startSourcePolling(load,()=>document.visibilityState==='visible'&&activeRef.current);
    return()=>{stop();generation.current++;};},[load,active]);
  const name=(row:Overview['items'][number])=><div className={row.parentSourceId?'source-child-name':undefined}>
    {row.parentSourceId?<CornerDownRight size={17} className="source-child-branch" aria-hidden="true"/>:null}
    <Button type="link" className="source-name" onClick={()=>onOpen(row.sourceId)}>{row.displayName}</Button>
    {data?.categories?<CategoryBadges ids={row.categoryIds??[]} categories={data.categories}/>:null}
    <Text type="secondary" className="source-origin">{sourceOrigin(row,data?.items??[])}</Text>
  </div>;
  const review=data?.operationMode!=='automatic';
  const toReview=(row:Overview['items'][number])=>review?row.progress.climbs?.awaitingReview??row.progress.proposals?.awaiting??0:0;
  const open=(row:Overview['items'][number])=><Button type={toReview(row)?'primary':'default'} onClick={()=>onOpen(row.sourceId)}>{toReview(row)?t('Review climbs'):t('View source')}</Button>;
  const families=data?sourceFamilies(data.items):[];
  const totals=data?.items.reduce((sum,row)=>{const climbs=hasClimbs(row.progress.climbs)?climbCounts(row.progress.climbs):undefined;return {
    imported:sum.imported+(climbs?.inRockSuite??0),onTheWay:sum.onTheWay+(climbs?.onTheWay??0),held:sum.held+(climbs?.held??0),toReview:sum.toReview+toReview(row),
    defects:sum.defects+Number(row.progress.issues.some(issue=>issue.kind==='defect'&&!captureBlocked(issue))),
    external:sum.external+Number(row.progress.issues.some(issue=>issue.kind==='external'&&!captureBlocked(issue))),
    website:sum.website+Number(row.progress.issues.some(websiteBlocked)),
    file:sum.file+Number(row.progress.issues.some(fileBlocked))};},{imported:0,onTheWay:0,held:0,toReview:0,defects:0,external:0,website:0,file:0});
  return <div className="sources-workspace">
    <Text type="secondary" className="sources-tab-copy">{t(sourceStatusCopy[workspaceStatus])}</Text>
    {!archiveWorkspace?<CategoryFilter categories={data?.categories??[]} counts={data?.categoryCounts??{}} total={data?.sections?.[workspaceStatus]??0} value={category} onChange={chooseCategory}
      {...(access.configure?{onManage:onManageCategories}:{})}/>:null}
    <Input className="source-search" aria-label={t("Search sources")} prefix={<Search size={17}/>} placeholder={t("Search sources")} value={q} onChange={event=>{setQ(event.target.value);setOffset(0);}} allowClear/>
    {error?<Alert type="error" message={error}/>:null}
    {data&&totals?<div className="source-overview-progress" role="group" aria-label={t('Progress for sources shown')}>
      <Text>{data.items.length>families.length?t('Showing {0} sources + {1} files in or linked from them',families.length,data.items.length-families.length):t(families.length===1?'1 source shown':'{0} sources shown',families.length)}</Text>
      <Text strong>{t('{0} climbs in RockSuite',totals.imported)}</Text>
      <Text>{t('{0} on the way',totals.onTheWay)}</Text>
      {totals.held?<Text type="warning">{t('{0} held',totals.held)}</Text>:null}
      {totals.toReview?<Text strong type="success">{t(totals.toReview===1?'1 climb to review':'{0} climbs to review',totals.toReview)}</Text>:null}
      {totals.defects?<Text type="danger">{t('{0} sources with processing failures',totals.defects)}</Text>:null}
      {totals.external?<Text type="warning">{t('{0} sources with external blockers',totals.external)}</Text>:null}
      {totals.website?<Text type="secondary">{t(totals.website===1?'1 source blocked by its website':'{0} sources blocked by their website',totals.website)}</Text>:null}
      {totals.file?<Text type="secondary">{t(totals.file===1?'1 file cannot be read as uploaded':'{0} files cannot be read as uploaded',totals.file)}</Text>:null}
      <Collapse ghost className="overview-diagnostics" items={[{key:'status',label:t('Processing status'),children:<Space direction="vertical" className="full-width">
        {!archiveWorkspace&&workspaceStatus==='processing'?<WorkingNow/>:null}
        <Text>{t(data.host.state==='paused'?'Processing paused':data.host.state==='busy'?'Processing active':data.host.state==='idle'?'No active processing':'Work pending · no active processing')}</Text>
        <Text type="secondary">{t('Updated: {0}',date(data.observedAt))}</Text>
      </Space>}]}/>
    </div>:null}
    {!data&&!error?<Spin/>:null}
    {data&&data.total===0?<Empty description={q?t("No sources match your search"):category!=='all'?t('No sources in this category and processing state'):t("No sources in this section")}/>:null}
    {data&&[workspaceStatus].map(status=>{
      // Sources with problems sort first, so they are visible without scrolling.
      const inSection=families.filter(family=>familySection(family.rows)===status);
      const selected=(status==='processing'?processingOrder(inSection):inSection).sort((x,y)=>
        Number(y.rows.some(row=>problemCount(row.progress)>0))-Number(x.rows.some(row=>problemCount(row.progress)>0))),rows=selected.flatMap(family=>family.rows);
      const firstInLine=status==='processing'?processingOrder(inSection)[0]?.rows.find(row=>row.processing)?.sourceId:undefined;
      const moving=queueMoving(rows);
      const isOpen=true;
      return rows.length?<section key={status} className="source-section">
        <Text type="secondary" className="source-section-count">{rows.length>selected.length?t('{0} sources + {1} files in or linked from them',selected.length,rows.length-selected.length):t(selected.length===1?'1 source':'{0} sources',selected.length)}</Text>
        {isOpen?<div className="processing-source-list">{rows.map(row=>{
          const pages=queuePages(row.progress),rechecking=recheckingPages(row.progress),climbs=hasClimbs(row.progress.climbs)?climbCounts(row.progress.climbs):undefined,health=processingHealth(row.progress,Date.now(),status==='processing'&&waitingItsTurn(row,firstInLine,moving)),problemTotal=problemCount(row.progress),open_=expanded.has(row.sourceId);
          return <article className={`processing-source-card source-row${row.parentSourceId?' source-child':''}${open_?' source-row-open':''}`} key={row.sourceId} aria-label={row.displayName}>
          <div className="source-row-summary">
            <Button type="text" className="source-row-expand" aria-expanded={open_} aria-label={t('Processing details for {0}',row.displayName)} icon={open_?<ChevronDown size={16}/>:<ChevronRight size={16}/>} onClick={()=>toggle(row.sourceId)}/>
            <div className="source-row-name">{name(row)}</div>
            <div className="source-row-pages">{climbs?<>
              <Text strong>{climbs.inRockSuite===null?t('Not in RockSuite yet'):t(climbs.inRockSuite===1?'1 climb in RockSuite':'{0} climbs in RockSuite',climbs.inRockSuite)}</Text>
              <Text type="secondary">{t('{0} on the way',climbs.onTheWay)}{climbs.incomplete?` · ${t('{0} incomplete',climbs.incomplete)}`:''}</Text></>
              // A source with no climb work yet (still being read, a gym, a website index) shows its reading progress.
              :pages.total?<><Progress percent={pages.percent} showInfo={false} size="small" aria-label={t('{0} of {1} pages processed',pages.completed,pages.total)}/><Text type="secondary">{t('{0} / {1} pages processed',pages.completed,pages.total)}</Text>{rechecking?<Text type="secondary" className="source-row-rechecks">{t('{0} pages awaiting rechecks',rechecking)}</Text>:null}</>:null}</div>
            <div className="source-row-pages source-row-reviewed" title={climbs?.holds.map(hold=>`${hold.count} · ${hold.text}`).join('\n')}>
              {climbs?.held?<><Text type="warning">{t(climbs.held===1?'1 held':'{0} held',climbs.held)}</Text>
                <Text type="secondary" ellipsis>{t('waiting for {0}',climbs.holds[0]!.text)}</Text></>:null}
              {climbs?.failed?<Text type="danger">{t(climbs.failed===1?'1 climb needs recovery':'{0} climbs need recovery',climbs.failed)}</Text>:null}</div>
            <div className="source-row-state" title={health.text}>{problemTotal?<Tag color={row.progress.issues.some(issue=>issue.kind==='defect')?'red':'orange'}>
              {t(problemTotal===1?'1 processing problem':'{0} processing problems',problemTotal)}</Tag>:<Text type={health.tone==='secondary'?'secondary':health.tone} ellipsis>{health.text}</Text>}</div>
            <div className="source-row-facts">{toReview(row)?<Text strong>{t(toReview(row)===1?'1 climb to review':'{0} climbs to review',toReview(row))}</Text>:null}</div>
            <div className="source-row-action">{open(row)}</div>
          </div>
          {open_?<div className="source-row-details">
            {!archiveWorkspace?<SourceCategoryEditor sourceId={row.sourceId} canEdit={access.operate} onChanged={()=>void load()}/>:null}
            <section className="source-diagnostics" aria-label={t('Processing details')}>
              <SourceProcessing progress={row.progress} kind={row.sourceKind} onHistory={()=>{if(row.documentId)setHistory({sourceId:row.sourceId,documentId:row.documentId,displayName:row.displayName});}}/>
            </section>
            {row.nextCheckAt?<Text type="secondary">{t('Next website recheck')}: {date(row.nextCheckAt)}</Text>:null}
            {access.operate?<div className="source-row-removal"><SourceRemoval sourceId={row.sourceId} name={row.displayName} onRemoved={async()=>{if(data.items.length===1&&offset)setOffset(Math.max(0,offset-30));else await load();}}/></div>:null}
          </div>:null}
        </article>;})}</div>:null}</section>:null;
    })}
    {data&&data.total>30?<Pagination current={offset/30+1} pageSize={30} total={data.total} showSizeChanger={false} onChange={page=>setOffset((page-1)*30)}/>:null}
    <ProcessingHistoryDrawer source={history} onClose={()=>setHistory(undefined)}/>
  </div>;
}

const operationModes={review_all:'Every climb is reviewed by a person before it is imported',
  review_doubts:'A person reviews climbs with readings the checks could not settle',automatic:'Automatic: no human review'};

// Any climb at all, imported, listed, on its way, failed or to review; a gym or an archive has none of its own.
const climbWork=(climbs:NonNullable<FactWorkspace['climbs']>)=>Boolean(climbs.imported||climbs.inventoryEntries||climbs.pendingAssembly||climbs.pendingDelivery
  ||climbs.failedAssembly||climbs.failedDelivery||climbs.awaitingReview||climbs.issues.length);

const searchable=(text:string)=>text.normalize('NFD').replace(/\p{M}/gu,'').toLowerCase();

export function FactReviewScreen({sourceId,initialDocumentId,access,onBack}:{sourceId:string;initialDocumentId?:string|undefined;access:WorkspaceAccess;onBack:()=>void}){
  useWorkspacePreferences();
  const {message}=App.useApp();
  const [summary,setSummary]=useState<FactWorkspace>(),[error,setError]=useState<string>(),[version,setVersion]=useState<string|undefined>(initialDocumentId);
  const [evidence,setEvidence]=useState<EvidenceCache>(emptyEvidence()),evidenceRef=useRef(evidence);evidenceRef.current=evidence;
  const [edition,setEdition]=useState(getPreferences().language),[contentsOpen,setContentsOpen]=useState(false);
  const [capturedOpen,setCapturedOpen]=useState(false),[sourceDetailsOpen,setSourceDetailsOpen]=useState(false),[filtersOpen,setFiltersOpen]=useState(false),[information,setInformation]=useState('all');
  const [section,setSection]=useState('all'),[q,setQ]=useState(''),[needsReview,setNeedsReview]=useState(!initialDocumentId),[selected,setSelected]=useState<Key[]>([]);
  const [active,setActive]=useState<string>(),[edit,setEdit]=useState<{subject:ReviewSubject;fact:ReviewFact}>(),[draft,setDraft]=useState<unknown>(''),[busy,setBusy]=useState(false);
  const [pageKey,setPageKey]=useState<string>(),[reject,setReject]=useState<{workspace:FactWorkspace;keys:Key[]}>();
  const [prompt,setPrompt]=useState(''),[mentionSearch,setMentionSearch]=useState('');
  const [staleDraft,setStaleDraft]=useState(false);
  const [activeRow,setActiveRow]=useState<string>(),[evidenceOpen,setEvidenceOpen]=useState(false),[detailOpen,setDetailOpen]=useState(false);
  const [expanded,setExpanded]=useState(new Set<string>()),[narrow,setNarrow]=useState(window.innerWidth<1200);
  const screen=useRef<HTMLDivElement>(null),layout=useRef<HTMLDivElement>(null),factList=useRef<HTMLElement>(null),[factWidth,setFactWidth]=useState(40);
  const desiredFactScroll=useRef(0),restoringFactScroll=useRef(false);
  const autoFocused=useRef<string|undefined>(undefined);
  const evidenceMemory=useRef<EvidenceMemory>({views:new Map(),pages:new Map()});
  useEffect(()=>{const element=screen.current;if(!element)return;
    const style=document.documentElement.style,oldHeight=style.getPropertyValue('--review-visual-height'),oldTop=style.getPropertyValue('--review-visual-top');
    const measure=()=>{const height=window.visualViewport?.height??window.innerHeight;setNarrow(element.clientWidth<1160||height<550);
      style.setProperty('--review-visual-height',`${height}px`);style.setProperty('--review-visual-top',`${window.visualViewport?.offsetTop??0}px`);};
    const observer=new ResizeObserver(measure);observer.observe(element);window.addEventListener('resize',measure);window.visualViewport?.addEventListener('resize',measure);window.visualViewport?.addEventListener('scroll',measure);measure();
    return()=>{observer.disconnect();window.removeEventListener('resize',measure);window.visualViewport?.removeEventListener('resize',measure);window.visualViewport?.removeEventListener('scroll',measure);style.setProperty('--review-visual-height',oldHeight);style.setProperty('--review-visual-top',oldTop);};
  },[]);
  const frozen=useRef(false);frozen.current=Boolean(reject);
  const generation=useRef(0);
  const load=useCallback(async()=>{if(frozen.current)return;const attempt=++generation.current;
    try{const next=await ingestApi.sourceFacts(sourceId,version,edition);if(attempt===generation.current&&!frozen.current){setSummary(next);setError(undefined);
      setActive(current=>next.subjects.some(subject=>subject.facts.some(fact=>fact.key===current))?current:
        undefined);
      setSelected(current=>current.filter(key=>next.subjects.some(subject=>subject.facts.some(fact=>fact.key===key&&fact.ready&&['pending','corrected'].includes(fact.decision)))));}}
    catch(error){if(attempt===generation.current)setError(errorText(error));}
  },[sourceId,version,edition]);
  useEffect(()=>{let timer:ReturnType<typeof setTimeout>|undefined,stopped=false;
    // A large source's summary takes seconds; never queue the next refresh before it can finish.
    const refresh=async(initial:boolean)=>{const started=performance.now();
      if(initial||(document.visibilityState==='visible'&&!busy))await load();
      if(!stopped)timer=setTimeout(()=>void refresh(false),pollDelay(performance.now()-started));};
    void refresh(true);
    return()=>{stopped=true;clearTimeout(timer);generation.current++;};},[load,busy]);
  // Evidence belongs to one fact revision of one edition; a changed revision reloads it.
  const evidenceKey=summary?`${summary.runId}:${summary.reviewRevision??''}:${edition}`:'';
  // Repeated extractions of one fact are reviewed once; see collapseRepeatedFacts.
  const reviewed=useMemo(()=>summary&&collapseRepeatedFacts(summary),[summary]);
  const data=useMemo(()=>reviewed&&(evidence.key===evidenceKey?withEvidence(reviewed,evidence):reviewed),[reviewed,evidence,evidenceKey]);
  const historical=Boolean(version&&data?.versions.some(item=>item.documentId===version&&!item.current));
  // With proposal review on, people decide on climb import proposals; facts here are read-only evidence.
  // The engine's operation mode decides what waits for a person (engine operation_modes).
  const operationMode=summary?.operationMode??'review_doubts';
  const automaticMode=operationMode==='automatic';
  // People review climb import proposals; facts here are read-only evidence. In automatic mode
  // nobody reviews anything, so the facts are read-only evidence there too.
  const proposalMode=Boolean(summary?.proposalReview)&&!automaticMode;
  const evidenceOnly=proposalMode||automaticMode;
  // The source page opens on its climbs: what it gave, what is on its way, what is held and why, and those to review.
  // Its pages and facts are the evidence, one click away (user, 2026-11-21). A link to a page opens the evidence.
  const [view,setView]=useState<'climbs'|'evidence'>(initialDocumentId?'evidence':'climbs');
  const climbsView=evidenceOnly&&!historical&&view==='climbs';
  const reviewable=(fact:ReviewFact)=>needsFactReview(fact)&&!historical&&!evidenceOnly;
  const groups=useMemo(()=>reviewed?reviewPageGroups(reviewed):[],[reviewed]);
  const group=groups.find(item=>item.key===pageKey)??groups.find(item=>item.subjects.some(subject=>subject.facts.length>0))??groups[0];
  const groupIndex=groups.findIndex(item=>item.key===group?.key);
  // Nothing waits for a decision on a fact while proposal review is on, so no fact is hidden as decided.
  const onlyNeedingReview=needsReview&&!evidenceOnly;
  const visible=useMemo(()=>filterReviewSubjects(group?.subjects??[],{section,information,query:q,needsReview:onlyNeedingReview}),[group,section,onlyNeedingReview,q,information]);
  const windowKey=JSON.stringify([group?.key,section,information,q,onlyNeedingReview]);
  // A source page shows all of its facts. Rows mount progressively while the
  // list scrolls, so an aggregated page (Cabo "welcome": 648 subjects) stays
  // responsive and loads its evidence only as it comes into view.
  const [mount,setMount]=useState({key:'',count:ROW_BATCH});
  const rowTotal=visible.filter(subject=>subject.facts.length>0).length;
  const mountedRows=Math.min(rowTotal,mount.key===windowKey?mount.count:ROW_BATCH);
  const mountMore=useCallback(()=>setMount(current=>({key:windowKey,count:(current.key===windowKey?current.count:ROW_BATCH)+ROW_BATCH})),[windowKey]);
  const windowSubjects=useMemo(()=>reviewSubjectWindow(visible,1,Math.max(1,mountedRows)),[visible,mountedRows]);
  const moreRows=useRef<HTMLDivElement>(null);
  // Facts that use this guidebook page only as supporting evidence: collapsed below the
  // page's own facts, open by default when the page has none of its own.
  const supportingVisible=useMemo(()=>filterReviewSubjects(group?.supporting??[],{section,information,query:q,needsReview:onlyNeedingReview}),[group,section,onlyNeedingReview,q,information]);
  const supportingTotal=supportingVisible.filter(subject=>subject.facts.length>0).length;
  const supportingFacts=supportingVisible.reduce((total,subject)=>total+subject.facts.length,0);
  const [support,setSupport]=useState<{key:string;open:boolean;count:number}>({key:'',open:false,count:ROW_BATCH});
  const supportOpen=support.key===windowKey?support.open:!visible.length;
  const supportMounted=Math.min(supportingTotal,support.key===windowKey?support.count:ROW_BATCH);
  const supportingWindow=useMemo(()=>supportOpen&&supportingTotal?reviewSubjectWindow(supportingVisible,1,Math.max(1,supportMounted)):[],[supportOpen,supportingVisible,supportingTotal,supportMounted]);
  useEffect(()=>{const sentinel=moreRows.current,list=factList.current;if(!sentinel||!list)return;
    const observer=new IntersectionObserver(entries=>{if(entries.some(entry=>entry.isIntersecting))mountMore();},{root:list,rootMargin:'0px 0px 1200px 0px'});
    observer.observe(sentinel);return()=>observer.disconnect();},[mountMore,mountedRows,rowTotal,climbsView]);
  // A focused row (for example via Next fact) is always mounted in the list behind it.
  useEffect(()=>{if(!activeRow)return;const index=visible.filter(subject=>subject.facts.length>0).findIndex(subject=>subject.key===activeRow);
    if(index>=mountedRows)setMount({key:windowKey,count:Math.ceil((index+1)/ROW_BATCH)*ROW_BATCH});},[activeRow,visible,mountedRows,windowKey]);
  const renderedSubjects=useMemo(()=>reviewed?withEvidence({...reviewed,subjects:windowSubjects},evidence.key===evidenceKey?evidence:emptyEvidence()).subjects:[],[reviewed,windowSubjects,evidence,evidenceKey]);
  const renderedSupporting=useMemo(()=>reviewed&&supportingWindow.length?withEvidence({...reviewed,subjects:supportingWindow},evidence.key===evidenceKey?evidence:emptyEvidence()).subjects:[],[reviewed,supportingWindow,evidence,evidenceKey]);
  const pageSubjectKeys=[...new Set([...[...windowSubjects,...supportingWindow].filter(subject=>subject.facts.length>0).map(subject=>subject.key),...(activeRow?[activeRow]:[])])];
  const missingEvidence=summary?.scope==='summary'?pageSubjectKeys.filter(key=>evidence.key!==evidenceKey||!evidence.subjects.has(key)):[];
  useEffect(()=>{
    if(!summary||!missingEvidence.length)return;
    let cancelled=false;
    void Promise.all(evidenceChunks(missingEvidence).map(keys=>ingestApi.sourceFactEvidence(sourceId,keys,version,edition).then(detail=>({detail,keys}))))
      .then(results=>{if(cancelled)return;
        const current=evidenceRef.current.key===evidenceKey?evidenceRef.current:emptyEvidence(evidenceKey);
        setEvidence(results.reduce((cache,{detail,keys})=>addEvidence(cache,detail,keys),current));})
      .catch(error=>{if(!cancelled)setError(errorText(error));});
    return()=>{cancelled=true;};
  },[evidenceKey,group?.key,missingEvidence.join(',')]);
  useEffect(()=>{const list=factList.current,evidence=layout.current?.querySelector<HTMLElement>('.review-evidence');
    if(narrow||!list||!evidence)return;
    let firstFrame=0,secondFrame=0;
    const restore=()=>{restoringFactScroll.current=true;cancelAnimationFrame(firstFrame);cancelAnimationFrame(secondFrame);
      firstFrame=requestAnimationFrame(()=>{list.scrollTop=desiredFactScroll.current;
        secondFrame=requestAnimationFrame(()=>{restoringFactScroll.current=false;});});};
    const observer=new ResizeObserver(restore);observer.observe(evidence);return()=>{observer.disconnect();cancelAnimationFrame(firstFrame);cancelAnimationFrame(secondFrame);restoringFactScroll.current=false;};
  },[narrow,data?.documentId,climbsView]);
  const pageEntries=[...group?.subjects??[],...group?.supporting??[]];
  const pageSubject=(active?pageEntries.find(subject=>subject.facts.some(fact=>fact.key===active)):undefined)??pageEntries.find(subject=>subject.key===activeRow);
  const loadedSubject=data?.subjects.find(subject=>subject.key===pageSubject?.key||subject.key===activeRow||subject.facts.some(fact=>fact.key===active));
  const activeSubject=pageSubject?.facts.length&&loadedSubject?{...pageSubject,facts:loadedSubject.facts.filter(fact=>pageSubject.facts.some(item=>item.key===fact.key))}:loadedSubject;
  const activeFact=activeSubject?.facts.find(fact=>fact.key===active);
  useEffect(()=>{const keys=new Set([...visible,...supportingVisible].flatMap(subject=>subject.facts.filter(reviewable).map(fact=>fact.key)));
    setSelected(current=>current.filter(key=>keys.has(String(key))));
  },[visible,supportingVisible,historical]);
  const mentionOptions=reject?reject.workspace.subjects.flatMap(subject=>[
    {value:String(subject.rowNumber),label:`@${subject.rowNumber} · ${subjectTitle(subject)}`},
    ...(reject.workspace.columns??[]).filter(column=>column.field==='$subject'||subject.facts.some(fact=>fact.field===column.field))
      .map(column=>({value:`${subject.rowNumber}${column.letter}`,label:`@${subject.rowNumber}${column.letter} · ${subjectTitle(subject)} · ${column.field==='$subject'?t('Subject'):column.label??fieldLabel(column.field)}`}))
  ]).filter(option=>option.label.toLowerCase().includes(mentionSearch.toLowerCase())).slice(0,30):[];
  const rejectedFacts=reject?reject.workspace.subjects.flatMap(subject=>subject.facts.filter(fact=>reject.keys.includes(fact.key)).map(fact=>({subject,fact}))):[];
  const invalidMentions=reject?promptMentions(prompt).filter(token=>!factReference(reject.workspace,token)):[];
  // Arrows step between pages with facts of their own. Photo-only pages and pages that only
  // repeat facts reviewed elsewhere stay reachable from the picker.
  const hasFacts=(item:typeof groups[number])=>item.subjects.some(subject=>subject.facts.length>0);
  const repeatsOnly=(item:typeof groups[number])=>!hasFacts(item)&&Boolean(item.supporting?.some(subject=>subject.facts.length>0));
  const stepTo=(direction:1|-1)=>{for(let index=groupIndex+direction;index>=0&&index<groups.length;index+=direction)if(hasFacts(groups[index]!))return groups[index]!;return undefined;};
  const previousGroup=stepTo(-1),nextGroup=stepTo(1);
  const groupLabel=(item:typeof groups[number])=>(hasFacts(item)?'':`${t(repeatsOnly(item)?'Reviewed elsewhere':'No facts')} · `)+(item.title??(item.pageNumbers.length>1?t('Pages {0}–{1}',item.pageNumbers[0],item.pageNumbers.at(-1)):
    item.pageNumbers.length?t('Page {0} of {1}',item.pageNumbers[0],groups.length):t('Historical or unlocated evidence')));
  const toggle=(keys:string[],checked:boolean)=>setSelected(current=>checked?[...new Set([...current,...keys])]:current.filter(key=>!keys.includes(String(key))));
  const decide=async(decision:'approved'|'rejected'|'corrected',single?:{subject:ReviewSubject;fact:ReviewFact},value?:unknown,places?:ReviewSubject[])=>{
    const workspace=decision==='rejected'?reject?.workspace:data;
    if(!workspace?.runId)return;
    const selectedKeys=decision==='rejected'?reject?.keys??[]:selected;
    const reviewItems=single?[single]:places?places.flatMap(subject=>subject.facts.filter(reviewable).map(fact=>({subject,fact}))):
      workspace.subjects.flatMap(subject=>subject.facts.filter(fact=>selectedKeys.includes(fact.key)&&reviewable(fact)).map(fact=>({subject,fact})));
    // Each review item records the same decision on every stored copy, with that copy's own hashes.
    const chosen=reviewItems.flatMap(({subject,fact})=>summary?coveredFacts(summary,fact).map(item=>({subject,fact:item})):[{subject,fact}]);
    if(!chosen.length)return;
    if(decision==='rejected'&&chosen.length>500){setError(t('Reject at most 500 facts at once, counting repeated copies.'));return;}
    setBusy(true);
    const progress='review-submit',large=chosen.length>500;
    try{
      for(let start=0;start<chosen.length;start+=500){
        if(large)void message.open({key:progress,type:'loading',duration:0,content:t('Submitting {0} of {1} facts',Math.min(start+500,chosen.length),chosen.length)});
        await ingestApi.factDecisions(sourceId,{requestId:crypto.randomUUID(),runId:workspace.runId,
        ...(decision==='rejected'?{feedback:{prompt,reviewRevision:workspace.reviewRevision!,mentions:promptMentions(prompt)}}:{}),
        decisions:chosen.slice(start,start+500).map(({subject,fact})=>({subjectKey:subject.key,field:fact.field,factSha256:fact.factSha256,
          evidenceSha256:fact.citation.evidenceSha256,decision,note:'',...(decision==='corrected'?{value}:{})}))});
      }
      const decided=new Set(reviewItems.map(({fact})=>fact.key));
      setSelected(current=>current.filter(key=>!decided.has(String(key))));setEdit(undefined);setReject(undefined);setPrompt('');frozen.current=false;
      // Approved facts show as approved straight away. The refresh that follows confirms them
      // in the background, which for a large source takes seconds nobody needs to wait through.
      if(decision==='approved'){const done=new Set(chosen.map(({fact})=>fact.key));
        setSummary(current=>current&&{...current,subjects:current.subjects.map(subject=>({...subject,facts:subject.facts.map(fact=>done.has(fact.key)?{...fact,decision:'approved' as const}:fact)}))});}
      else await load();
      void message.success(t(decision==='approved'?'Approved. Delivery to RockDB continues in the background.':decision==='corrected'?'Correction saved. RockIngest is verifying it.':'Facts rejected. RockIngest is checking the source and preparing corrections.'));
    }catch(error){setError(errorText(error));if(decision==='rejected'&&error instanceof ApiError&&error.status===409)setStaleDraft(true);}finally{message.destroy(progress);setBusy(false);}
  };
  const refreshDraft=async()=>{
    if(!reject)return;setBusy(true);
    try{const next=await ingestApi.sourceFacts(sourceId,version,edition);
      const updated=refreshFeedbackDraft(reject.workspace,next,prompt,reject.keys.map(String));
      setSummary(next);setSelected(updated.keys);setReject({workspace:next,keys:updated.keys});setPrompt(updated.prompt);setStaleDraft(false);
      setError(t('References refreshed. Changed facts were deselected; check the remaining selection before submitting.'));
    }catch(error){setError(errorText(error));}finally{setBusy(false);}
  };
  const correct=()=>{if(edit)void decide('corrected',edit,draft);};
  const startReject=(keys:string[])=>{if(!data||!keys.length)return;frozen.current=true;generation.current++;setReject({workspace:data,keys});setPrompt('');setMentionSearch('');setError(undefined);setStaleDraft(false);};
  const focusRow=(subject:ReviewSubject,fact?:ReviewFact)=>{
    if(narrow&&!fact)fact=rowFields(subject).primary.find(f=>['description','access','history','grade'].includes(f.field))??subject.facts[0];
    // Choosing the selected fact again clears it, except the first choice of a fact the page selected on opening.
    const sameTarget=(!narrow||evidenceOpen)&&activeRow===subject.key&&active===fact?.key&&!(autoFocused.current!==undefined&&autoFocused.current===fact?.key);
    autoFocused.current=undefined;
    setActiveRow(sameTarget?undefined:subject.key);setActive(sameTarget?undefined:fact?.key);if(narrow&&!sameTarget)setEvidenceOpen(true);
    else if(!fact){const list=layout.current?.querySelector('.review-grid'),row=list?.querySelector(`[data-row-number="${subject.rowNumber}"]`);
      if(list&&row&&row.getBoundingClientRect().bottom>list.getBoundingClientRect().bottom)list.scrollTop+=row.getBoundingClientRect().top-list.getBoundingClientRect().top;}
  };
  const editFact=(subject:ReviewSubject,fact:ReviewFact)=>{setEdit({subject,fact});setActiveRow(subject.key);setActive(fact.key);setDraft(structuredClone(fact.value));};
  // On a wide screen a page opens at its first fact, so the source view starts at that passage.
  const opened=useRef<string|undefined>(undefined);
  useEffect(()=>{if(narrow||!group||!renderedSubjects.length||opened.current===group.key)return;opened.current=group.key;
    if(active||activeRow)return;
    const first=renderedSubjects.find(subject=>subject.facts.length>0);const fact=first&&(rowFields(first).primary[0]??first.facts[0]);
    if(first&&fact){setActiveRow(first.key);setActive(fact.key);autoFocused.current=fact.key;}},[narrow,group,renderedSubjects,active,activeRow]);
  const changePage=(key:string)=>{setPageKey(key);setActiveRow(undefined);setActive(undefined);setDetailOpen(false);desiredFactScroll.current=0;
    requestAnimationFrame(()=>{if(factList.current)factList.current.scrollTop=0;});};
  const openReference=(key:string)=>{
    const target=data?.subjects.find(subject=>subject.key===key);
    const fact=target?.facts.find(item=>item.field==='description')??target?.facts.find(item=>item.field==='grade')??target?.facts[0];
    const destination=fact&&groups.find(item=>item.subjects.some(subject=>subject.key===key&&subject.facts.some(candidate=>candidate.key===fact.key)));
    if(!target||!fact||!destination)return;
    setQ('');setSection('all');setInformation('all');setNeedsReview(false);setPageKey(destination.key);setActiveRow(key);setActive(fact.key);
    const targetIndex=destination.subjects.filter(subject=>subject.facts.length>0).findIndex(subject=>subject.key===key);
    setMount({key:JSON.stringify([destination.key,'all','all','',false]),count:Math.ceil((Math.max(0,targetIndex)+1)/ROW_BATCH)*ROW_BATCH});
    setExpanded(current=>new Set([...current,key]));
    requestAnimationFrame(()=>factList.current?.querySelector(`[data-row-number="${target.rowNumber}"]`)?.scrollIntoView({block:'nearest'}));
  };
  const rowProps=data?{workspace:data,evidenceOnly,selected,activeRow:activeSubject?.key,activeFact:active,busy,canReview:access.review&&!historical&&!evidenceOnly,reviewable,onSelect:toggle,onFocus:focusRow,onEdit:editFact,
    canSubmit:access.submit,onApprovePlace:(places:ReviewSubject[])=>void decide('approved',undefined,undefined,places),onReject:(_:ReviewSubject,fact:ReviewFact)=>startReject([fact.key]),
    onReference:openReference,
    expanded,onExpand:(key:string)=>setExpanded(current=>{const next=new Set(current);if(next.has(key))next.delete(key);else next.add(key);return next;})}:undefined;
  const pageNavigation=(focused=false)=><nav className="source-page-navigation" aria-label={t(focused?'Evidence source pages':'Source pages')}>
    <Button aria-label={t('Previous page')} title={t('Previous page')} icon={<ChevronLeft size={18}/>} disabled={!previousGroup||Boolean(reject)} onClick={()=>{if(previousGroup)changePage(previousGroup.key);}}/>
    <Select aria-label={t('Source page')} value={group?.key??null} disabled={Boolean(reject)} onChange={changePage} showSearch
      placeholder={t('Find a page')} filterOption={(input,option)=>searchable(String(option?.label??'')).includes(searchable(input))}
      popupMatchSelectWidth={false} popupClassName="source-page-options" {...(group?{title:groupLabel(group)}:{})}
      options={groups.map(item=>({value:item.key,label:groupLabel(item)}))}/>
    <Button aria-label={t('Next page')} title={t('Next page')} icon={<ChevronRight size={18}/>} disabled={!nextGroup||Boolean(reject)} onClick={()=>{if(nextGroup)changePage(nextGroup.key);}}/>
  </nav>;
  const changeAutoPublish=async(enabled:boolean)=>{setBusy(true);
    try{await ingestApi.sourceAutoPublish(sourceId,enabled);await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  const reviewActions=access.review&&!historical&&!evidenceOnly&&selected.length>0?<div className="review-actions"><Text aria-live="polite">{t(selected.length===1?'1 fact selected':'{0} facts selected',selected.length)}</Text>
    <Button disabled={busy||!selected.length||selected.length>500} onClick={()=>startReject(selected.map(String))}>{t('Reject selected')}</Button>
    <Button type="primary" icon={<Check size={16}/>} loading={busy} disabled={!access.submit||!selected.length} onClick={()=>void decide('approved')}>{t('Approve and submit')}</Button></div>:null;
  const evidencePane=data?<FactSourceEvidence workspace={data} pageIds={group?.pageIds??[]} subject={activeSubject} fact={activeFact} memory={evidenceMemory.current} compact={narrow} locating={missingEvidence.length>0}
    {...(!evidenceOpen?{onExpand:()=>setEvidenceOpen(true)}:{})}/>:null;
  const sourceCounts=reviewCounts(data?.subjects??[]),pageCounts=reviewCounts(group?.subjects??[]),shownCounts=reviewCounts(visible);
  const factCountLabel=(count:number)=>t(count===1?'1 fact':'{0} facts',count);
  const collapsedCount=collapsedFactCount(visible,expanded),hasSecondary=visible.some(subject=>secondaryFacts(subject).length>0);
  // Bulk selection covers this source page, the unit the reviewer reads alongside the source.
  const selectable=visible.flatMap(subject=>subject.facts.filter(reviewable).map(fact=>fact.key));
  const activeFilters=Number(Boolean(q.trim()))+Number(section!=='all')+Number(information!=='all');
  const togglePageFields=()=>setExpanded(current=>{const next=new Set(current);for(const subject of visible){if(collapsedCount)next.add(subject.key);else next.delete(subject.key);}return next;});
  const pageInterpretation=pageInterpretationMessage(data?.pages.filter(page=>group?.pageIds.includes(page.id))??[]);
  const sourceContext=data?.context?.filter(item=>item.groupKey===group?.key)??[];
  const compactFact=activeFact??(activeSubject?(rowFields(activeSubject).primary.find(f=>['text','description','grade'].includes(f.field))??activeSubject.facts[0]):undefined);
  const factSequence=visible.flatMap(subject=>{const fields=rowFields(subject);return [...fields.primary,...fields.secondary].map(fact=>({subject,fact}));});
  const activeIndex=factSequence.findIndex(item=>item.fact.key===compactFact?.key);
  const informationOptions=[...new Map((data?.subjects.flatMap(subject=>subject.facts)??[]).map(fact=>[fact.field,{value:fact.field,label:t(factFieldLabel(fact))}])).values()].sort((a,b)=>a.label.localeCompare(b.label));
  const filters=<div className="review-filters"><Input aria-label={t('Search facts')} prefix={<Search size={16}/>} placeholder={t('Search subjects and facts')} value={q} onChange={event=>setQ(event.target.value)}/>
    <Select aria-label={t('Source section')} value={section} onChange={setSection} options={[{value:'all',label:t('All sections')},...[...new Set(data?.subjects.map(subject=>subject.section)??[])].map(value=>({value,label:t(fieldLabel(value))}))]}/>
    <Select aria-label={t('Information type')} value={information} onChange={setInformation} options={[{value:'all',label:t('All information')},...informationOptions]}/>
    </div>;
  const documentPages=data?.guidebook?.document?.pages??[];
  const currentDocumentPage=documentPages.find(item=>item.id===group?.key);
  const contents=useMemo(()=>{
    type Node={key:string;title:string;selectable:boolean;children?:Node[]};
    const roots:Node[]=[];const sections=new Map<string,Node>();
    for(const page of documentPages){let children=roots;let path='';
      for(const name of page.path){path+=`/${name}`;let node=sections.get(path);if(!node){node={key:`section:${path}`,title:name,selectable:false,children:[]};sections.set(path,node);children.push(node);}children=node.children!;}
      children.push({key:page.id,title:`${page.ordinal} · ${page.title}`,selectable:true});}
    return roots;
  },[documentPages]);
  const feedbackHistory=data?.feedback?.length?<Collapse className="feedback-history" items={[{key:'feedback',label:t(proposalMode?'Correction requests':'Rejection feedback'),children:data.feedback.map(item=><article key={item.id}>
        <Tag>{t(item.state==='queued'?'Queued':item.state==='repairing'?'Repairing':item.state==='verifying'?'Verifying correction':item.state==='ready_for_review'?'Ready for review':'Needs clarification')}</Tag>
        <Paragraph>{item.prompt||t('No additional instructions')}</Paragraph>{item.summary?<Paragraph>{item.summary}</Paragraph>:null}</article>)}]}/>:null;
  return <div className="fact-workspace" ref={screen}>
    <div className={`review-layout ${narrow?'narrow-review':''}${climbsView?' proposal-layout':''}`} ref={layout} style={narrow||climbsView?{}:{gridTemplateColumns:`minmax(360px,${factWidth}fr) 12px minmax(480px,${100-factWidth}fr)`}}>
    <section className="review-facts-pane" aria-label={t('Review workspace')}>
    <header className="review-controls">
    <div className="review-topbar"><Button type="text" icon={<ArrowLeft size={17}/>} onClick={onBack}>{t("Sources")}</Button>
    <Button type="text" onClick={()=>setSourceDetailsOpen(true)}>{t('Source details')}</Button></div>
    <Drawer title={t('Source details')} open={sourceDetailsOpen} onClose={()=>setSourceDetailsOpen(false)} width="min(440px,100vw)">
      {!archiveWorkspace?<SourceCategoryEditor sourceId={sourceId} canEdit={access.operate}/>:null}
      {!archiveWorkspace?<WorkingNow sourceId={sourceId}/>:null}
      <Paragraph>{data?.displayName}</Paragraph><Paragraph>{t(data?.guidebook?'{0} guidebook pages':'{0} source pages',groups.length)}</Paragraph>
      <Paragraph>{t('Each subject row contains individual facts, such as a name, grade, access note or topo line.')}</Paragraph>
      <Paragraph><Text strong>{t('Operation mode')}:</Text> {t(operationModes[operationMode])}</Paragraph>
      <Paragraph>{t(automaticMode?'Imported RockSuite climbs are public. Rockingest imports them without human review; Raw Facts remain here as their evidence.':proposalMode?'Imported RockSuite climbs are public. You review each climb before it is imported; Raw Facts remain here as its evidence.':'Imported RockSuite climbs are public. Raw Facts remain here for processing and review.')}</Paragraph>
      {data?.autoPublish!==undefined?<Space direction="vertical" className="full-width" style={{marginBottom:16}}>
        <Space><Switch aria-label={t(evidenceOnly?'Import clean climbs automatically':'Approve clean facts automatically')} checked={data.autoPublish} disabled={!access.submit||busy||historical} onChange={enabled=>void changeAutoPublish(enabled)}/><Text strong>{t(evidenceOnly?'Import clean climbs automatically':'Approve clean facts automatically')}</Text></Space>
        {operationMode!=='review_doubts'?<Text type="warning">{t(automaticMode?'Automatic mode imports every climb without review, whatever this setting says. It applies again when only doubtful climbs are reviewed.':
          'Every climb waits for a person in this mode, whatever this setting says. It applies again when only doubtful climbs are reviewed.')}</Text>:null}
        <Text type="secondary">{t(proposalMode?'On: a climb whose readings pass every automatic check is imported without review, and the others wait for you. Off: every climb waits for your review.':'Clean facts pass review automatically. Rockingest assembles and delivers climbs after their required processing is complete. Flagged evidence stays here for review.')}</Text>
      </Space>:null}
      {data?.processing?<Paragraph>{t(automaticMode?'Background processing: {0}. Climbs are imported once they are assembled.':proposalMode?'Background processing: {0}. Climbs appear for review once they are assembled.':'Background processing: {0}. You can review ready facts.',t(data.activity))}</Paragraph>:null}
      {data?.versions.length?<Select className="review-version-select" disabled={Boolean(reject)} aria-label={t("Source version")} value={version??data.documentId??undefined} style={{width:'100%',marginBottom:16}} onChange={value=>{setVersion(value);setPageKey(undefined);setActiveRow(undefined);setActive(undefined);setSelected([]);setSection('all');setInformation('all');setNeedsReview(Boolean(data.versions.find(item=>item.documentId===value)?.current));}}
        options={data.versions.map(item=>({value:item.documentId,label:`${date(item.capturedAt)}${item.current?` · ${t('Current')}`:''}`}))}/>:null}
      {!archiveWorkspace?<Button onClick={()=>{setSourceDetailsOpen(false);setCapturedOpen(true);}}>{t('Captured pages and PDF choices')}</Button>:null}
      {access.operate&&!archiveWorkspace&&data?<div className="source-danger-zone"><Text type="secondary">{t('Removing the source deletes its review from RockIngest.')}</Text>
        <SourceRemoval sourceId={sourceId} name={data.displayName} onRemoved={onBack}/></div>:null}
    </Drawer>
    {!archiveWorkspace?<>
      <Drawer title={t('Captured content')} open={capturedOpen} onClose={()=>setCapturedOpen(false)} width="min(960px, 100vw)" destroyOnClose>
        <CapturedSource sourceId={sourceId} canChoose={access.operate}/>
      </Drawer></>:null}
    <div className="page-heading review-heading"><div><Title level={1}>{data?.displayName??t("Source")}</Title><div className="review-status"><Text>{t(data?.guidebook?'{0} guidebook pages':'{0} source pages',groups.length)}</Text>{/* Until the workspace arrives the mode is unknown: no review count, rather than a fact-review one. */}{!data||automaticMode?null:proposalMode?<Tag color={data?.climbs?.awaitingReview?'gold':data?.processing?'blue':'default'}>{t(data?.climbs?.awaitingReview===1?'1 climb awaits your review':'{0} climbs await your review',data?.climbs?.awaitingReview??0)}</Tag>:<Tag color={sourceCounts.readyFacts?'gold':data?.processing?'blue':'default'}>{t(sourceCounts.readyFacts===1?'1 fact to review in this source':'{0} facts to review in this source',sourceCounts.readyFacts)}</Tag>}
      {data&&data.versions.length>1?<Button type="link" size="small" className="review-version-link" onClick={()=>setSourceDetailsOpen(true)}>
        {t(historical?'Previous version from {0}':'Current version from {0}',date(data.versions.find(item=>item.documentId===(version??data.documentId))?.capturedAt??null))}</Button>:null}
      {data?.processing?<Text className="background-review-status">{t(evidenceOnly?'Still processing · more climbs may follow':'Still processing · facts are incomplete')}</Text>:null}</div>
      </div></div>
    {evidenceOnly&&!historical?<Segmented className="proposal-view-switch" value={view} onChange={value=>setView(value as typeof view)} options={[
      {value:'climbs',label:proposalMode&&data?.climbs?.awaitingReview?t('Climbs ({0} to review)',data.climbs.awaitingReview):t('Climbs')},
      {value:'evidence',label:t('Evidence')}]}/>:null}
    {error?<Alert type="error" message={error}/>:null}
    {historical?<Alert type="info" message={t("Previous source version. Its approvals remain in the history.")}/>:null}
    {automaticMode&&climbsView?<Alert type="info" showIcon className="proposal-banner" message={t('Automatic mode: climbs are imported without human review')}
      description={t('Rockingest approves every verified reading itself and imports each climb once its processing is finished. A climb with a reading its checks could not verify waits, saying so, until RockDB and Rockdev can show the reading as unverified.')}/>:null}
    {evidenceOnly&&!historical&&!climbsView?<Alert type="info" showIcon className="proposal-banner" message={t('These facts are evidence, not decisions')}
      description={t(proposalMode?'Each climb is reviewed as it would be imported, under Climbs. The facts read from this source are the evidence behind those climbs.'
        :'Each climb is built from the facts read from this source. Climbs shows what was imported and what is on its way.')}/>:null}
    {data?.guidebook&&!climbsView?<div className="guidebook-navigation"><Select aria-label={t('Guidebook language')} value={data.guidebook.language??edition}
      disabled={Boolean(reject)} options={data.guidebook.editions.map(item=>({value:item.language,label:item.language==='pt'?'Português':item.language==='en'?'English':item.language.toUpperCase()}))}
      onChange={value=>{setEdition(value as typeof edition);setPageKey(undefined);setSelected([]);setActive(undefined);setActiveRow(undefined);}}/>
      <Button icon={<BookOpen size={17}/>} disabled={!documentPages.length} onClick={()=>setContentsOpen(true)}>{t('Contents')}</Button>
      {currentDocumentPage?<Text className="guidebook-breadcrumb">{currentDocumentPage.path.join(' › ')||currentDocumentPage.title}</Text>:null}
      {!data.guidebook.document?.constructed?<Text role="status">{t('Building and checking the guidebook')}</Text>:null}
    </div>:null}
    <Drawer title={t('Contents')} open={contentsOpen} onClose={()=>setContentsOpen(false)} width="min(420px,100vw)">
      <Tree treeData={contents} defaultExpandAll selectedKeys={group?[group.key]:[]} onSelect={keys=>{if(keys[0]){changePage(String(keys[0]));setContentsOpen(false);}}}/>
    </Drawer>
    {data?.nextCheckAt?<Paragraph type="secondary">{t("Next scheduled check:")}{" "}{date(data.nextCheckAt)}</Paragraph>:null}
    {!climbsView?<><div className="review-navigation-bar">{groups.length?pageNavigation():null}
      <Button aria-expanded={filtersOpen} icon={<SlidersHorizontal size={17}/>} onClick={()=>setFiltersOpen(!filtersOpen)}>{activeFilters?t('Filters ({0})',activeFilters):t('Filters')}</Button>
      {narrow?<Button onClick={()=>setEvidenceOpen(true)}>{t('View source')}</Button>:null}</div>
      <div className="review-list-summary"><div className="review-page-counts" aria-live="polite">
        <Text>{!pageCounts.facts?t('This page has no extracted facts'):evidenceOnly?t(pageCounts.subjects===1?'This page: 1 place':'This page: {0} places',pageCounts.subjects)
          :t(pageCounts.readySubjects===1?'This page: 1 place to review':'This page: {0} places to review',pageCounts.readySubjects)}</Text>
        {shownCounts.facts!==pageCounts.facts?<Text type="secondary">{t('Showing {0}',factCountLabel(shownCounts.facts))}</Text>:null}
      </div><div className="review-page-actions">
      {data&&!evidenceOnly?<Checkbox className="needs-review-toggle" checked={needsReview} onChange={event=>setNeedsReview(event.target.checked)}>{t('Only facts needing review')}</Checkbox>:null}
      {hasSecondary?<Button aria-expanded={!collapsedCount} onClick={togglePageFields}>{collapsedCount?t(collapsedCount===1?'Show 1 hidden detail':'Show {0} hidden details',collapsedCount):t('Hide extra details')}</Button>:null}
      {access.review&&!historical&&!evidenceOnly?<Button onClick={()=>{toggle(selectable.slice(0,500),true);setExpanded(current=>new Set([...current,...visible.map(subject=>subject.key)]));}} disabled={busy||!selectable.length}>
        {selectable.length>500?t('Select first 500 of {0} facts on this page',selectable.length):t(selectable.length===1?'Select 1 fact on this page':'Select all {0} facts on this page',selectable.length)}</Button>:null}</div>
      </div></>:null}
    </header>
      {climbsView?<section className="review-grid proposal-view-body" aria-label={t('Climbs')}><div className="review-list-content">
        {proposalMode?<ProposalReview sourceId={sourceId} access={access} operationMode={operationMode} onChanged={()=>void load()}/>:null}
        {data?.climbs&&climbWork(data.climbs)?<section className="source-climbs" aria-label={t('What this source gave')}><Title level={2} className="source-climbs-title">{t('What this source gave')}</Title>
          <ClimbImports climbs={data.climbs}/></section>:data?<Empty description={<><Text>{t('No climbs from this source yet')}</Text>
            <Paragraph type="secondary" className="source-climbs-none">{t("A gym source gives its venue, not climbs. An archive's climbs show on each of its files, listed under it in Sources.")}</Paragraph></>}/>:<Spin/>}
        {data?.documentId&&!archiveWorkspace?<Collapse ghost items={[{key:'ledger',label:t('Sector inventory'),
          children:<SourceClimbLedgerPanel key={data.documentId} sourceId={sourceId} versionId={data.documentId}/>}]}/>:null}
        {feedbackHistory}
      </div></section>:
      <section className="review-grid" ref={factList} tabIndex={0} aria-label={t('Facts')}
        onScroll={event=>{if(!restoringFactScroll.current)desiredFactScroll.current=event.currentTarget.scrollTop;}}><div className="review-list-content">
      {sourceContext.length?<Collapse className="source-context" items={[{key:'source-context',label:t('Description and history'),children:<Space direction="vertical" className="full-width">
        {sourceContext.map(item=><article key={item.key}><Text strong>{item.heading}</Text> <Tag>{data?.pages.find(p=>p.id===item.citation.pageId)?.language?.toUpperCase()}</Tag>
          <Text type="secondary">{t('Page {0}',item.citation.pageNumber)} · {t(item.verified?'Verified context':'Context awaiting verification')}</Text>
          <Paragraph style={{whiteSpace:'pre-wrap'}} ellipsis={{rows:5,expandable:true,symbol:t('Read more')}}>{item.text}</Paragraph></article>)}
      </Space>}]} />:null}
      {rowProps?<FactRows {...rowProps} subjects={renderedSubjects}/>:<Spin/>}
      {rowTotal>mountedRows?<div ref={moreRows} className="review-more-rows"><Button type="text" onClick={mountMore}>{t('Show more subjects ({0} left on this page)',rowTotal-mountedRows)}</Button></div>:null}
      {pageInterpretation&&visible.length?<Alert type="info" showIcon message={t(pageInterpretation)}/>:null}
      {data&&!visible.length?<Empty description={pageInterpretation?t(pageInterpretation):group?.subjects.length?t('No facts match these filters on this page.'):
        group?.supporting?.length?t('No facts cite this page as their main source.'):t('No extracted facts on this page.')}/>:null}
      {rowProps&&supportingTotal?<section className="supporting-facts" aria-label={t('Facts that use this page as supporting evidence')}>
        <Button type="text" className="supporting-facts-toggle" aria-expanded={supportOpen} icon={supportOpen?<ChevronDown size={16}/>:<ChevronRight size={16}/>}
          onClick={()=>setSupport({key:windowKey,open:!supportOpen,count:supportMounted||ROW_BATCH})}>
          {t(supportingFacts===1?'Also uses this page as evidence (1 fact)':'Also uses this page as evidence ({0} facts)',supportingFacts)}</Button>
        {supportOpen?<>
          <Paragraph type="secondary" className="supporting-facts-note">{t('These facts are stated on another page and use this one to support them, for example a symbol legend. Review them here or on their own page.')}</Paragraph>
          <FactRows {...rowProps} subjects={renderedSupporting}/>
          {supportingTotal>supportMounted?<div className="review-more-rows"><Button type="text" onClick={()=>setSupport({key:windowKey,open:true,count:supportMounted+ROW_BATCH})}>
            {t('Show more subjects ({0} left on this page)',supportingTotal-supportMounted)}</Button></div>:null}</>:null}
      </section>:null}
      {data?.climbs&&!evidenceOnly?<Collapse ghost items={[{key:'imports',label:t('RockSuite climb imports'),children:<Space direction="vertical"><ClimbImports climbs={data.climbs}/>{data.documentId && !archiveWorkspace && <SourceClimbLedgerPanel key={data.documentId} sourceId={sourceId} versionId={data.documentId}/>}</Space>}]} />:null}
      {feedbackHistory}
    </div></section>}
    {!evidenceOpen?reviewActions:null}</section>
      {!narrow&&!climbsView?<><div className="review-divider" role="separator" aria-label={t('Resize review panes')} aria-orientation="vertical" aria-valuemin={30} aria-valuemax={55} aria-valuenow={factWidth} tabIndex={0}
        onKeyDown={event=>{if(['ArrowLeft','ArrowRight'].includes(event.key)){event.preventDefault();setFactWidth(value=>Math.max(30,Math.min(55,value+(event.key==='ArrowLeft'?-2:2))));}}}
        onPointerDown={event=>{event.currentTarget.setPointerCapture(event.pointerId);}}
        onPointerMove={event=>{if(event.currentTarget.hasPointerCapture(event.pointerId)&&layout.current){const rect=layout.current.getBoundingClientRect();setFactWidth(Math.max(30,Math.min(55,(event.clientX-rect.left)/rect.width*100)));}}}/>{!evidenceOpen?evidencePane:<div/>}</>:null}
    </div>
    <Drawer rootClassName="review-filters-drawer" title={t('Filters')} placement="bottom" height="auto" open={filtersOpen} onClose={()=>setFiltersOpen(false)}
      footer={<Button type="primary" block onClick={()=>setFiltersOpen(false)}>{t('Done')}</Button>}>
      {filters}
    </Drawer>
    <Drawer rootClassName="focused-source" placement="bottom" height="100dvh" open={evidenceOpen} onClose={()=>setEvidenceOpen(false)} destroyOnClose
      title={<span className="focused-source-title">{data?.displayName}</span>} closeIcon={<ArrowLeft size={20}/>}>
      {pageNavigation(true)}{evidencePane}
      <section className={`focused-fact-panel ${detailOpen?'expanded':''}`} aria-label={t('Selected fact')}>
        <div className="focused-fact-heading"><div><strong>{activeSubject?subjectTitle(activeSubject):t('Choose a fact from the list')}</strong>
          {compactFact?<div className="focused-fact-preview">{`${t(factFieldLabel(compactFact))}: ${valueText(compactFact.value)}`}</div>:null}</div>
          {activeSubject?<div className="focused-fact-controls">{compactFact&&access.review&&!historical&&!evidenceOnly?<><Checkbox aria-label={t('Select displayed fact')} checked={selected.includes(compactFact.key)} disabled={busy||!reviewable(compactFact)} onChange={event=>toggle([compactFact.key],event.target.checked)}/><Button disabled={!reviewable(compactFact)} onClick={()=>editFact(activeSubject,compactFact)}>{t('Edit')}</Button></>:null}<Button onClick={()=>setDetailOpen(!detailOpen)} aria-expanded={detailOpen}>{t(detailOpen?'Hide details':'Fact details')}</Button></div>:null}</div>
        {detailOpen&&rowProps&&activeSubject?<div className="focused-fact-details"><FactRows {...rowProps} subjects={[activeSubject]} detail/></div>:null}
        <div className="focused-row-navigation"><Button disabled={activeIndex<=0} onClick={()=>{const item=factSequence[activeIndex-1]!;focusRow(item.subject,item.fact);}}>{t('Previous fact')}</Button>
          <Button onClick={()=>setEvidenceOpen(false)}>{t('Back to facts')}</Button>
          <Button disabled={!factSequence.length||activeIndex>=factSequence.length-1} onClick={()=>{const item=factSequence[activeIndex+1]!;focusRow(item.subject,item.fact);}}>{t('Next fact')}</Button></div>
      </section>{reviewActions}
    </Drawer>
    <Modal wrapClassName="fact-review-modal-wrap" className="fact-review-dialog" zIndex={1300} open={Boolean(reject)} title={t('Reject facts')} onCancel={()=>{setReject(undefined);frozen.current=false;}} confirmLoading={busy}
      okText={t('Reject and repair')} onOk={()=>void decide('rejected')} okButtonProps={{disabled:staleDraft||!reject?.keys.length||invalidMentions.length>0||prompt.length>4000}}>
      <Paragraph>{t(reject?.keys.length===1?'1 fact will be rejected:':'{0} facts will be rejected:',reject?.keys.length??0)}</Paragraph>
      {rejectedFacts.length?<ul className="rejected-fact-list">{rejectedFacts.slice(0,8).map(({subject,fact})=><li key={fact.key}>
        <Text code>@{subject.rowNumber}{reject?.workspace.columns?.find(c=>c.field===fact.field)?.letter??''}</Text> {subjectTitle(subject)} · {t(factFieldLabel(fact))}: <Text type="secondary">{valueText(fact.value).length>120?`${valueText(fact.value).slice(0,119)}…`:valueText(fact.value)}</Text></li>)}
        {rejectedFacts.length>8?<li><Text type="secondary">{t('and {0} more',rejectedFacts.length-8)}</Text></li>:null}</ul>:null}
      <Paragraph>{t('Instructions are optional. Type @ to mention a subject or one of its facts, such as the references above. Mentions add context; only the facts listed are rejected.')}</Paragraph>
      <Mentions aria-label={t('Rejection instructions (optional)')} rows={6} value={prompt} onChange={setPrompt} onSearch={setMentionSearch}
        options={mentionOptions} filterOption={false} placeholder={t('Optional instructions for RockIngest…')} maxLength={4000}/>
      {invalidMentions.length?<Alert type="error" message={t('Unknown references: {0}',invalidMentions.join(', '))}/>:null}
      {error?<Alert type="error" message={error}/>:null}
      {staleDraft?<Button disabled={busy} onClick={()=>void refreshDraft()}>{t('Refresh references and keep draft')}</Button>:null}
    </Modal>
    <Drawer rootClassName="fact-edit-drawer" zIndex={1300} open={Boolean(edit)} title={edit?t("Correct {0}", factFieldLabel(edit.fact)):t("Correct fact")} onClose={()=>setEdit(undefined)} width="min(440px, 100vw)"
      footer={<Button type="primary" loading={busy} onClick={correct}>{t("Save correction")}</Button>}>
      <Paragraph>{edit?.subject.name}</Paragraph><Paragraph type="secondary">{t("Saving a correction starts verification automatically. Approve it once the evidence is ready.")}</Paragraph>
      <Paragraph type="secondary">{t("If you don't know the right value, close this and choose Reject instead. RockIngest then reads the source again.")}</Paragraph>
      <FactValueEditor label={t("Corrected value")} value={draft} onChange={setDraft}/>
      <Checkbox checked={draft===null} onChange={event=>setDraft(event.target.checked?null:edit?.fact.value??'')}>{t("Not stated in this source")}</Checkbox>
    </Drawer>
  </div>;
}
