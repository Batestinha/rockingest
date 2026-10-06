import { t } from "./i18n.js";
import { getPreferences } from "./workspace-preferences.js";
import { useWorkspacePreferences } from "./use-workspace-preferences.js";
import {Alert,App,Button,Checkbox,Collapse,Drawer,Empty,Input,InputNumber,Mentions,Modal,Pagination,Progress,Select,Space,Spin,Table,Tag,Typography} from 'antd';
import {ArrowLeft,Check,FilePlus2,Globe2,Plus,Search,Trash2} from 'lucide-react';
import {useCallback,useEffect,useMemo,useRef,useState,type Key} from 'react';
import type {FactWorkspace,ReviewFact,SourceFactSubject as ReviewSubject,SourceDefaultsSchema,SourceOverviewSchema} from '@topomare/rockingest-core';
import type {z} from 'zod';
import {ApiError,ingestApi,uploadDocument,type WorkspaceAccess} from './api.js';
import {factReference,promptMentions,reviewPageGroups} from '@topomare/rockingest-core';
import {FactSourceEvidence} from './FactSourceEvidence.js';
import {refreshFeedbackDraft} from './factFeedbackDraft.js';

const {Title,Text,Paragraph}=Typography;
export const sourceStatus={ready_for_review:'Ready for review',processing:'Processing',approved:'Approved'} as const;
export const sourceStatusCopy={ready_for_review:'Extracted facts need a human decision.',
  processing:'Capture, extraction, verification or recovery is underway.',
  approved:'No new facts await review. For a URL, monitoring continues and the row shows its next scheduled check.'} as const;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('The request could not be completed.');
const date=(value:string|null)=>value?new Date(value).toLocaleString(getPreferences().language === 'pt' ? 'pt-PT' : 'en-GB'):'';
const valueText=(value:unknown):string=>value===null?'—':typeof value==='object'?Array.isArray(value)?value.map(valueText).join(', '):
  Object.entries(value as Record<string,unknown>).map(([key,item])=>`${key}: ${valueText(item)}`).join('; '):String(value);
const fieldLabel=(value:string)=>value.replace(/([a-z])([A-Z])/gu,'$1 $2').replace(/_/gu,' ').replace(/^./u,char=>char.toUpperCase());
type Overview=z.infer<typeof SourceOverviewSchema>;
type Defaults=z.infer<typeof SourceDefaultsSchema>;
type Intake={id:string;file?:File;url?:string;name:string;edition:string;scope:Defaults['scope'];days:number;progress:number;
  sourceId?:string;done?:boolean;error?:string|undefined};

function SourceIntake({open,onClose,onAdded}:{open:boolean;onClose:()=>void;onAdded:()=>void}){
  useWorkspacePreferences();
  const [defaults,setDefaults]=useState<Defaults>({checkIntervalMinutes:43200,scope:'website'});
  const [items,setItems]=useState<Intake[]>([]),[urls,setUrls]=useState(''),[busy,setBusy]=useState(false);
  useEffect(()=>{if(open)void ingestApi.sourceDefaults().then(setDefaults).catch(()=>undefined);},[open]);
  const make=(name:string):Intake=>({id:crypto.randomUUID(),name,edition:'',scope:defaults.scope,days:defaults.checkIntervalMinutes/1440,progress:0});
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
        await ingestApi.sourceLabel(sourceId,item.name,item.edition||null);
        update(item.id,{done:true,progress:100,error:undefined});
      }catch(error){update(item.id,{error:errorText(error)});}
    }
    setBusy(false);onAdded();
  };
  return <Drawer title={t("Add sources")} open={open} onClose={onClose} width={620} maskClosable={!busy}
    footer={<Button type="primary" size="large" loading={busy} disabled={!items.some(item=>!item.done)&&!urls.trim()}
      icon={<Plus size={17}/>} onClick={()=>void add()}>{t("Add and process")}</Button>}>
    <Paragraph>{t("Add files or monitored URLs. Rockingest captures, extracts, verifies and recovers unattended. You review and approve the extracted facts.")}</Paragraph>
    <label className="intake-files"><FilePlus2 size={22}/><strong>{t("Choose files")}</strong><Text type="secondary">{t("PDF, images, DOCX or ZIP")}</Text>
      <input aria-label={t("Choose source files")} type="file" multiple accept=".pdf,.docx,.zip,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp"
        disabled={busy} onChange={event=>{const files=Array.from(event.target.files??[]);setItems(current=>[...current,...files.map(file=>({...make(file.name),file}))]);event.target.value='';}}/>
    </label>
    <Input.TextArea aria-label={t("URLs to monitor")} rows={3} placeholder={t("Paste one URL per line")} value={urls} disabled={busy} onChange={event=>setUrls(event.target.value)} onBlur={()=>{if(!busy&&urls.trim())stageUrls();}}/>
    {items.map(item=><div key={item.id} className="intake-item">
      <Space className="full-width"><Text strong>{item.file?t("File"):'URL'}</Text><Text ellipsis>{item.file?.name??item.url}</Text>
        {item.done?<Tag color="green">{t("Processing")}</Tag>:<Button aria-label={t("Remove {0}", item.name)} type="text" disabled={busy} icon={<Trash2 size={16}/>} onClick={()=>setItems(current=>current.filter(other=>other.id!==item.id))}/>}</Space>
      <Collapse ghost items={[{key:'details',label:t("Name, edition and source options"),children:<Space direction="vertical" className="full-width">
        <Input aria-label={t("Source name")} value={item.name} disabled={busy||Boolean(item.done)} onChange={event=>update(item.id,{name:event.target.value})}/>
        <Input aria-label={t("Edition (optional)")} placeholder={t("Edition (optional)")} value={item.edition} disabled={busy||Boolean(item.done)} onChange={event=>update(item.id,{edition:event.target.value})}/>
        {item.url?<Space wrap><Select aria-label={t("Capture scope")} value={item.scope} disabled={busy||Boolean(item.done)} onChange={scope=>update(item.id,{scope})}
          options={[{value:'website',label:t("Same website")},{value:'section',label:t("This section")},{value:'page',label:t("This page")}]}/>
          <Text>{t("Check every")}</Text><InputNumber aria-label={t("Days between checks")} value={item.days} min={5/1440} max={365} disabled={busy||Boolean(item.done)} onChange={days=>{if(days)update(item.id,{days});}}/><Text>{t("days")}</Text></Space>:null}
      </Space>}]} />
      {busy&&item.file&&item.progress>0?<Progress percent={item.progress} size="small"/>:null}
      {item.error?<Alert type="error" message={item.error}/>:null}
    </div>)}
  </Drawer>;
}

export function SourcesHome({access,onOpen}:{access:WorkspaceAccess;onOpen:(id:string)=>void}){
  useWorkspacePreferences();
  const [data,setData]=useState<Overview>(),[error,setError]=useState<string>(),[q,setQ]=useState(''),[offset,setOffset]=useState(0),[adding,setAdding]=useState(false);
  const generation=useRef(0);
  const load=useCallback(async()=>{const attempt=++generation.current;
    try{const next=await ingestApi.sourcesOverview(q,offset);if(attempt===generation.current){setData(next);setError(undefined);}}
    catch(error){if(attempt===generation.current)setError(errorText(error));}
  },[q,offset]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},15000);
    return()=>{clearInterval(timer);generation.current++;};},[load]);
  const columns=[{title:t("Source"),key:'name',render:(_:unknown,row:Overview['items'][number])=><div><Button type="link" className="source-name" onClick={()=>onOpen(row.sourceId)}>{row.displayName}</Button>
    <Text type="secondary" className="source-origin">{row.sourceKind==='web'?row.sourceUrl:t("Uploaded file")}</Text></div>},
    {title:t("Activity"),key:'activity',render:(_:unknown,row:Overview['items'][number])=><div>{row.status==='ready_for_review'?t("{0} facts await review", row.pendingFacts):row.activity}
      {row.status==='ready_for_review'&&row.processing?<Text type="secondary" className="source-origin">{row.activity}</Text>:null}</div>},
    {title:t("Next check"),dataIndex:'nextCheckAt',key:'next',render:(value:string|null)=>value?date(value):'—'},
    {title:'',key:'open',width:130,render:(_:unknown,row:Overview['items'][number])=><Button type={row.status==='ready_for_review'?'primary':'default'} onClick={()=>onOpen(row.sourceId)}>{row.status==='ready_for_review'?t("Review facts"):t("View source")}</Button>}];
  return <div className="sources-home"><div className="page-heading"><div><Title level={2}>{t("Sources")}</Title><Paragraph type="secondary">{t("Add a source. Review its facts when they are ready.")}</Paragraph></div>
    {access.operate?<Button type="primary" size="large" icon={<Plus size={18}/>} onClick={()=>setAdding(true)}>{t("Add sources")}</Button>:null}</div>
    <Input className="source-search" aria-label={t("Search sources")} prefix={<Search size={17}/>} placeholder={t("Search sources")} value={q} onChange={event=>{setQ(event.target.value);setOffset(0);}} allowClear/>
    {error?<Alert type="error" message={error}/>:null}
    {!data&&!error?<Spin/>:null}
    {data&&data.total===0?<Empty description={q?t("No sources match your search"):t("Your sources will appear here")}/>:null}
    {data&&(['ready_for_review','processing','approved'] as const).map(status=>{
      const rows=data.items.filter(row=>row.status===status);return rows.length?<section key={status} className="source-section">
        <Title level={4}>{t(sourceStatus[status])} <Text type="secondary">{rows.length}</Text></Title><Paragraph type="secondary">{t(sourceStatusCopy[status])}</Paragraph>
        <Table className="desktop-source-table" size="middle" columns={columns} dataSource={rows} rowKey="sourceId" pagination={false}/>
        <div className="mobile-source-list">{rows.map(row=><article className="mobile-source" key={row.sourceId}>
          <Button type="link" className="source-name" onClick={()=>onOpen(row.sourceId)}>{row.displayName}</Button>
          <Text type="secondary" className="source-origin">{row.sourceKind==='web'?row.sourceUrl:t("Uploaded file")}</Text>
          <Paragraph>{row.status==='ready_for_review'?t("{0} facts await review", row.pendingFacts):row.activity}
            {row.status==='ready_for_review'&&row.processing?<Text type="secondary" className="source-origin">{row.activity}</Text>:null}</Paragraph>
          {row.nextCheckAt?<Paragraph type="secondary">{t("Next scheduled check:")}{" "}{date(row.nextCheckAt)}</Paragraph>:null}
          <Button block type={row.status==='ready_for_review'?'primary':'default'} onClick={()=>onOpen(row.sourceId)}>{row.status==='ready_for_review'?t("Review facts"):t("View source")}</Button>
        </article>)}</div></section>:null;
    })}
    {data&&data.total>30?<Pagination current={offset/30+1} pageSize={30} total={data.total} showSizeChanger={false} onChange={page=>setOffset((page-1)*30)}/>:null}
    <SourceIntake open={adding} onClose={()=>setAdding(false)} onAdded={()=>void load()}/>
  </div>;
}

function FactValueEditor({value,onChange,label}:{value:unknown;onChange:(value:unknown)=>void;label:string}){
  useWorkspacePreferences();
  if(typeof value==='boolean')return <Checkbox checked={value} onChange={event=>onChange(event.target.checked)}>{label}</Checkbox>;
  if(typeof value==='number')return <InputNumber aria-label={label} value={value} onChange={next=>{if(next!==null)onChange(next);}}/>;
  if(Array.isArray(value))return <Space direction="vertical" className="full-width">{value.map((item,index)=><div key={index} className="fact-edit-item">
    <FactValueEditor label={`${label} ${index+1}`} value={item} onChange={next=>onChange(value.map((current,at)=>at===index?next:current))}/>
    <Button aria-label={t("Remove {0} {1}", label, index+1)} icon={<Trash2 size={15}/>} onClick={()=>onChange(value.filter((_,at)=>at!==index))}/>
    </div>)}<Button icon={<Plus size={15}/>} onClick={()=>onChange([...value,typeof value[0]==='object'&&value[0]!==null?structuredClone(value[0]):''])}>{t("Add item")}</Button></Space>;
  if(value!==null&&typeof value==='object')return <Space direction="vertical" className="full-width">{Object.entries(value).map(([field,item])=><div key={field}>
    <Text>{fieldLabel(field)}</Text><FactValueEditor label={`${label}: ${fieldLabel(field)}`} value={item} onChange={next=>onChange({...value,[field]:next})}/></div>)}</Space>;
  return <Input.TextArea aria-label={label} autoSize={{minRows:2,maxRows:10}} value={String(value??'')} onChange={event=>onChange(event.target.value)}/>;
}

export function FactReviewScreen({sourceId,initialDocumentId,access,onBack}:{sourceId:string;initialDocumentId?:string|undefined;access:WorkspaceAccess;onBack:()=>void}){
  useWorkspacePreferences();
  const {message}=App.useApp();
  const [data,setData]=useState<FactWorkspace>(),[error,setError]=useState<string>(),[version,setVersion]=useState<string|undefined>(initialDocumentId);
  const [section,setSection]=useState('all'),[q,setQ]=useState(''),[needsReview,setNeedsReview]=useState(!initialDocumentId),[selected,setSelected]=useState<Key[]>([]);
  const [active,setActive]=useState<string>(),[edit,setEdit]=useState<{subject:ReviewSubject;fact:ReviewFact}>(),[draft,setDraft]=useState<unknown>(''),[busy,setBusy]=useState(false);
  const [pageKey,setPageKey]=useState<string>(),[reject,setReject]=useState<{workspace:FactWorkspace;keys:Key[]}>();
  const [prompt,setPrompt]=useState(''),[mentionSearch,setMentionSearch]=useState('');
  const [staleDraft,setStaleDraft]=useState(false);
  const frozen=useRef(false);frozen.current=Boolean(reject);
  const generation=useRef(0);
  const load=useCallback(async()=>{if(frozen.current)return;const attempt=++generation.current;
    try{const next=await ingestApi.sourceFacts(sourceId,version);if(attempt===generation.current&&!frozen.current){setData(next);setError(undefined);
      setActive(current=>next.subjects.some(subject=>subject.facts.some(fact=>fact.key===current))?current:
        undefined);
      setSelected(current=>current.filter(key=>next.subjects.some(subject=>subject.facts.some(fact=>fact.key===key&&fact.ready&&['pending','corrected'].includes(fact.decision)))));}}
    catch(error){if(attempt===generation.current)setError(errorText(error));}
  },[sourceId,version]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible'&&!busy)void load();},15000);
    return()=>{clearInterval(timer);generation.current++;};},[load,busy]);
  const historical=Boolean(version&&data?.versions.some(item=>item.documentId===version&&!item.current));
  const reviewable=(fact:ReviewFact)=>fact.ready&&['pending','corrected'].includes(fact.decision)&&!historical;
  const groups=useMemo(()=>data?reviewPageGroups(data):[],[data]);
  const group=groups.find(item=>item.key===pageKey)??groups[0];
  const groupIndex=groups.findIndex(item=>item.key===group?.key);
  const visible=useMemo(()=>group?.subjects.filter(subject=>(section==='all'||subject.section===section)&&
    (!needsReview||subject.facts.some(fact=>['pending','corrected'].includes(fact.decision)))&&
    (!q||`${subject.rowNumber} ${subject.name} ${subject.kind} ${subject.facts.map(fact=>valueText(fact.value)).join(' ')}`.toLowerCase().includes(q.toLowerCase())))??[],[group,section,needsReview,q]);
  const fields=(data?.columns??[]).filter(column=>column.field!=='$subject'&&visible.some(subject=>subject.facts.some(fact=>fact.field===column.field)));
  const activeSubject=visible.find(subject=>subject.facts.some(fact=>fact.key===active));
  const activeFact=activeSubject?.facts.find(fact=>fact.key===active);
  useEffect(()=>{const keys=new Set(visible.flatMap(subject=>subject.facts.filter(reviewable).map(fact=>fact.key)));
    setSelected(current=>current.filter(key=>keys.has(String(key))));
  },[visible,historical]);
  const mentionOptions=reject?reject.workspace.subjects.flatMap(subject=>[
    {value:String(subject.rowNumber),label:`@${subject.rowNumber} · ${subject.name}`},
    ...(reject.workspace.columns??[]).filter(column=>column.field==='$subject'||subject.facts.some(fact=>fact.field===column.field))
      .map(column=>({value:`${subject.rowNumber}${column.letter}`,label:`@${subject.rowNumber}${column.letter} · ${subject.name} · ${column.field==='$subject'?t('Subject'):fieldLabel(column.field)}`}))
  ]).filter(option=>option.label.toLowerCase().includes(mentionSearch.toLowerCase())).slice(0,30):[];
  const invalidMentions=reject?promptMentions(prompt).filter(token=>!factReference(reject.workspace,token)):[];
  const groupLabel=(item:typeof groups[number])=>item.pageNumbers.length>1?t('Pages {0}–{1}',item.pageNumbers[0],item.pageNumbers.at(-1)):
    item.pageNumbers.length?t('Page {0}',item.pageNumbers[0]):t('Historical or unlocated evidence');
  const toggle=(keys:string[],checked:boolean)=>setSelected(current=>checked?[...new Set([...current,...keys])]:current.filter(key=>!keys.includes(String(key))));
  const decide=async(decision:'approved'|'rejected'|'corrected',single?:{subject:ReviewSubject;fact:ReviewFact},value?:unknown)=>{
    const workspace=decision==='rejected'?reject?.workspace:data;
    if(!workspace?.runId)return;
    const selectedKeys=decision==='rejected'?reject?.keys??[]:selected;
    const chosen=single?[single]:workspace.subjects.flatMap(subject=>subject.facts.filter(fact=>selectedKeys.includes(fact.key)&&reviewable(fact)).map(fact=>({subject,fact})));
    if(!chosen.length)return;
    setBusy(true);
    try{
      await ingestApi.factDecisions(sourceId,{requestId:crypto.randomUUID(),runId:workspace.runId,
        ...(decision==='rejected'?{feedback:{prompt,reviewRevision:workspace.reviewRevision!,mentions:promptMentions(prompt)}}:{}),
        decisions:chosen.map(({subject,fact})=>({subjectKey:subject.key,field:fact.field,factSha256:fact.factSha256,
          evidenceSha256:fact.citation.evidenceSha256,decision,note:'',...(decision==='corrected'?{value}:{})}))});
      setSelected([]);setEdit(undefined);setReject(undefined);setPrompt('');frozen.current=false;await load();
      void message.success(decision==='approved'?'Approved. Delivery to RockDB continues in the background.':decision==='corrected'?'Correction saved. Rockingest is verifying it.':t('Facts rejected. Rockingest is checking the source and preparing corrections.'));
    }catch(error){setError(errorText(error));if(decision==='rejected'&&error instanceof ApiError&&error.status===409)setStaleDraft(true);}finally{setBusy(false);}
  };
  const refreshDraft=async()=>{
    if(!reject)return;setBusy(true);
    try{const next=await ingestApi.sourceFacts(sourceId,version);
      const updated=refreshFeedbackDraft(reject.workspace,next,prompt,reject.keys.map(String));
      setData(next);setReject({workspace:next,keys:updated.keys});setPrompt(updated.prompt);setStaleDraft(false);
      setError(t('References refreshed. Changed facts were deselected; check the remaining selection before submitting.'));
    }catch(error){setError(errorText(error));}finally{setBusy(false);}
  };
  const correct=()=>{if(edit)void decide('corrected',edit,draft);};
  const columns=[{title:'#',key:'number',width:54,fixed:'left' as const,render:(_:unknown,subject:ReviewSubject)=><Text strong>{subject.rowNumber}</Text>},
    {title:`a · ${t("Subject")}`,key:'subject',fixed:'left' as const,width:210,render:(_:unknown,subject:ReviewSubject)=><div>
    {access.review&&!historical?<Checkbox aria-label={t("Select facts for {0}", subject.name)} disabled={!subject.ready||busy}
      checked={subject.facts.some(reviewable)&&subject.facts.filter(reviewable).every(fact=>selected.includes(fact.key))}
      onChange={event=>toggle(subject.facts.filter(reviewable).map(fact=>fact.key),event.target.checked)}/>:null}
    <Text className="fact-reference">{subject.rowNumber}a</Text><Text strong>{subject.name}</Text><Text type="secondary" className="source-origin">{fieldLabel(subject.kind)} · {subject.section}</Text>
    {!subject.ready?<Tag>{t("Processing")}</Tag>:null}</div>},...fields.map(({field,letter})=>({title:`${letter} · ${fieldLabel(field)}`,key:field,width:190,
    render:(_:unknown,subject:ReviewSubject)=>{const fact=subject.facts.find(fact=>fact.field===field);if(!fact)return <Text type="secondary">—</Text>;
      return <div className={`fact-cell ${active===fact.key?'active':''}`} onClick={event=>{event.stopPropagation();setActive(fact.key);}}>
        <Text className="fact-reference">{subject.rowNumber}{letter}</Text><div><Checkbox aria-label={t("Select {0} for {1}", fieldLabel(field), subject.name)} checked={selected.includes(fact.key)} disabled={!access.review||!reviewable(fact)||busy}
          onChange={event=>toggle([fact.key],event.target.checked)}/><Button type="link" className="fact-value" onClick={()=>setActive(fact.key)}>{valueText(fact.value)}</Button></div>
        {fact.removed?<Tag color="orange">{t("Removed")}</Tag>:fact.uncertain?<Tag color="orange">{t("Needs a decision")}</Tag>:null}
        {fact.decision==='approved'?<Tag color="green">{t("Approved")}</Tag>:fact.decision==='rejected'?<Tag>{t("Rejected")}</Tag>:fact.decision==='corrected'?<Tag color="blue">{fact.ready?t("Corrected"):t("Verifying correction")}</Tag>:null}
        {Object.hasOwn(fact,'previousValue')?<Text type="secondary" className="source-origin">{t("Previously:")}{" "}{valueText(fact.previousValue)}</Text>:null}
        {access.review&&reviewable(fact)&&!fact.removed?<Button type="text" size="small" onClick={()=>{setEdit({subject,fact});setActive(fact.key);setDraft(structuredClone(fact.value));}}>{t("Edit")}</Button>:null}
      </div>;}}))];
  return <div className="fact-workspace"><Button type="text" icon={<ArrowLeft size={17}/>} onClick={onBack}>{t("Sources")}</Button>
    <div className="page-heading"><div><Title level={2}>{data?.displayName??t("Source")}</Title><Space><Tag color={data?.status==='ready_for_review'?'gold':data?.status==='approved'?'green':'blue'}>{data?t(sourceStatus[data.status]):t("Processing")}</Tag>
      <Text type="secondary">{data?.activity}</Text></Space></div>
      {data?.versions.length?<Select disabled={Boolean(reject)} aria-label={t("Source version")} value={version??data.documentId??undefined} style={{minWidth:220}} onChange={value=>{setVersion(value);setPageKey(undefined);setActive(undefined);setSelected([]);setSection('all');setNeedsReview(Boolean(data.versions.find(item=>item.documentId===value)?.current));}}
        options={data.versions.map(item=>({value:item.documentId,label:`${date(item.capturedAt)}${item.current?' · Current':''}`}))}/>:null}</div>
    {error?<Alert type="error" message={error}/>:null}
    {historical?<Alert type="info" message={t("Previous source version. Its approvals remain in the history.")}/>:null}
    {data?.nextCheckAt?<Paragraph type="secondary">{t("Next scheduled check:")}{" "}{date(data.nextCheckAt)}</Paragraph>:null}
    {groups.length?<nav className="source-page-navigation" aria-label={t('Source pages')}>
      <Button disabled={groupIndex<=0||Boolean(reject)} onClick={()=>{setPageKey(groups[groupIndex-1]!.key);setActive(undefined);}}>{t('Previous')}</Button>
      <Select aria-label={t('Source page')} value={group?.key} disabled={Boolean(reject)} onChange={value=>{setPageKey(value);setActive(undefined);}}
        options={groups.map(item=>({value:item.key,label:groupLabel(item)}))}/>
      <Button disabled={groupIndex>=groups.length-1||Boolean(reject)} onClick={()=>{setPageKey(groups[groupIndex+1]!.key);setActive(undefined);}}>{t('Next')}</Button>
    </nav>:null}
    <div className="review-layout"><main className="review-grid"><div className="review-filters"><Input aria-label={t("Search facts")} prefix={<Search size={16}/>} placeholder={t("Search subjects and facts")} value={q} onChange={event=>setQ(event.target.value)}/>
      <Select aria-label={t("Source section")} value={section} onChange={setSection} options={[{value:'all',label:t("All sections")},...[...new Set(data?.subjects.map(subject=>subject.section)??[])].map(value=>({value,label:value}))]}/>
      <Checkbox checked={needsReview} onChange={event=>setNeedsReview(event.target.checked)}>{t("Needs review")}</Checkbox></div>
      {access.review&&!historical?<div className="review-actions"><Text>{selected.length} {t("facts selected")}</Text>
        <Button onClick={()=>toggle(visible.flatMap(subject=>subject.ready?subject.facts.filter(reviewable).map(fact=>fact.key):[]).slice(0,500),true)} disabled={busy}>{t("Select visible facts")}</Button>
        <Button disabled={busy||!selected.length||selected.length>500} onClick={()=>{if(data){frozen.current=true;generation.current++;setReject({workspace:data,keys:[...selected]});setPrompt('');setMentionSearch('');setError(undefined);setStaleDraft(false);}}}>{t("Reject selected")}</Button>
        <Button type="primary" icon={<Check size={16}/>} loading={busy} disabled={!access.submit||!selected.length||selected.length>500} onClick={()=>void decide('approved')}>{t("Approve and submit")}</Button></div>:null}
      {data?<Table className="facts-table" columns={columns} dataSource={visible} rowKey="key" size="small" scroll={{x:Math.max(800,fields.length*190+210)}} pagination={false}
        rowClassName={subject=>subject.key===activeSubject?.key?'active-fact-row':''}
        onRow={subject=>({tabIndex:0,'aria-label':`${subject.rowNumber}. ${subject.name}`,onClick:()=>setActive(subject.facts[0]?.key),
          onKeyDown:event=>{if(event.target===event.currentTarget&&['Enter',' '].includes(event.key)){event.preventDefault();setActive(subject.facts[0]?.key);}}})}
        locale={{emptyText:<Empty description={data.processing?t("Processing is underway. Verified sections will appear here."):needsReview?t("No new facts await review."):t("No facts in this source.")}/>}}/>:<Spin/>}
      {data?.deliveries.length?<Collapse ghost items={[{key:'delivery',label:t("Delivery to RockDB"),children:<Space direction="vertical">{data.deliveries.map(item=><div key={item.id}><Tag color={item.state==='delivered'?'green':item.state==='revoked'?'red':'blue'}>{item.state==='delivered'?t("Delivered"):item.state==='revoked'?t("Authorization revoked"):t("Delivery pending")}</Tag><Text type="secondary">{item.state==='waiting'?t("Rockingest will retry automatically."):''}</Text></div>)}</Space>}]} />:null}
      {data?.feedback?.length?<Collapse className="feedback-history" items={[{key:'feedback',label:t('Rejection feedback'),children:data.feedback.map(item=><article key={item.id}>
        <Tag>{t(item.state==='queued'?'Queued':item.state==='repairing'?'Repairing':item.state==='verifying'?'Verifying correction':item.state==='ready_for_review'?'Ready for review':'Needs clarification')}</Tag>
        <Paragraph>{item.prompt||t('No additional instructions')}</Paragraph>{item.summary?<Paragraph>{item.summary}</Paragraph>:null}</article>)}]}/>:null}
    </main>{data?<FactSourceEvidence key={`${data.documentId}:${group?.key}`} workspace={data} pageIds={group?.pageIds??[]} subject={activeSubject}/>:null}</div>
    {activeFact?.approval?<Paragraph type="secondary">{t("Human approval retained.")}{" "}<a href={`?view=source&source=${sourceId}&document=${activeFact.approval.documentId}`}>{t("Original approval source version")}</a></Paragraph>:null}
    {activeFact?.verificationNote?<Alert type="warning" message={activeFact.verificationNote}/>:null}
    <Modal open={Boolean(reject)} title={t('Reject selected facts')} onCancel={()=>{setReject(undefined);frozen.current=false;}} confirmLoading={busy}
      okText={t('Reject and repair')} onOk={()=>void decide('rejected')} okButtonProps={{disabled:staleDraft||!reject?.keys.length||invalidMentions.length>0||prompt.length>4000}}>
      <Paragraph>{t('{0} facts selected',reject?.keys.length??0)}</Paragraph>
      <Paragraph>{t('Instructions are optional. Mention a row with @1 or a cell with @2b. Mentions provide context; only selected facts are rejected.')}</Paragraph>
      <Mentions aria-label={t('Rejection instructions (optional)')} rows={6} value={prompt} onChange={setPrompt} onSearch={setMentionSearch}
        options={mentionOptions} filterOption={false} placeholder={t('Optional instructions for Rockingest…')} maxLength={4000}/>
      {invalidMentions.length?<Alert type="error" message={t('Unknown references: {0}',invalidMentions.join(', '))}/>:null}
      {error?<Alert type="error" message={error}/>:null}
      {staleDraft?<Button disabled={busy} onClick={()=>void refreshDraft()}>{t('Refresh references and keep draft')}</Button>:null}
    </Modal>
    <Drawer open={Boolean(edit)} title={edit?t("Correct {0}", fieldLabel(edit.fact.field)):t("Correct fact")} onClose={()=>setEdit(undefined)} width={440}
      footer={<Button type="primary" loading={busy} onClick={correct}>{t("Save correction")}</Button>}>
      <Paragraph>{edit?.subject.name}</Paragraph><Paragraph type="secondary">{t("Saving a correction starts verification automatically. Approve it once the evidence is ready.")}</Paragraph>
      <FactValueEditor label={t("Corrected value")} value={draft} onChange={setDraft}/>
      <Checkbox checked={draft===null} onChange={event=>setDraft(event.target.checked?null:edit?.fact.value??'')}>{t("Not stated in this source")}</Checkbox>
    </Drawer>
  </div>;
}
