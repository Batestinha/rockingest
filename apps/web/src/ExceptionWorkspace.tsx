import { Alert, App, Badge, Button, Card, Collapse, Empty, Form, Input, InputNumber, List, Pagination, Progress, Select, Space, Spin, Switch, Tabs, Tag, Timeline, Typography, Upload } from 'antd';
import { CheckCircle2, Download, Eye, FileText, Pause, Play, Plus, RefreshCw, RotateCw, Send, UploadCloud, ZoomIn, ZoomOut } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { z } from 'zod';
import { ApiError, mutationJson, requestJson, uploadDocument, cancelDocumentUpload, type WorkspaceAccess } from './api.js';
import { EvidenceWorkspace } from './EvidenceWorkspace.js';
import { ReconciliationWorkspace } from './ReconciliationWorkspace.js';
import { SourceEditions } from './SourceEditions.js';
import { CatalogEntitySelect } from './CatalogEntitySelect.js';
import { useUnsavedNavigationGuard } from './workflowNavigation.js';
import { SubjectCatalogSelect } from './SubjectCatalogSelect.js';
import { editableReviewFact, reviewFactEditorValue } from './reviewIssueValues.js';

const { Text,Title,Paragraph }=Typography;
type Row=Record<string,any>;
const object=z.record(z.any());
const base='/api/workspace/v1';
const get=(path:string)=>requestJson(`${base}${path}`,object);
const post=(path:string,body:unknown)=>mutationJson('POST',`${base}${path}`,object,body);
const label=(value:unknown):string=>value==null?'Unknown':typeof value==='object'&&'value' in value?label((value as Row).value):typeof value==='object'?Object.entries(value as Row).filter(([key])=>!['citation','confidence','evidenceOrigin'].includes(key)).map(([key,item])=>`${key}: ${label(item)}`).join(' · '):String(value);

/** Values keep their original shape and citations; editing never asks for JSON. */
export function StructuredValue({value,onChange,name='Value'}:{value:any;onChange:(value:any)=>void;name?:string}) {
  if(value && typeof value==='object'&&!Array.isArray(value))return <Space direction="vertical" className="full-width">{Object.entries(value).filter(([key])=>!['citation','confidence','evidenceOrigin','entityType'].includes(key)).map(([key,item])=><Form.Item key={key} label={key}><StructuredValue value={item} name={`${name} ${key}`} onChange={next=>onChange({...value,[key]:next})}/></Form.Item>)}</Space>;
  if(Array.isArray(value))return <Space direction="vertical">{value.map((item,index)=><StructuredValue key={index} name={`${name} ${index+1}`} value={item} onChange={next=>onChange(value.map((v,i)=>i===index?next:v))}/>)}</Space>;
  if(typeof value==='boolean')return <Switch aria-label={name} checked={value} onChange={onChange}/>;
  if(typeof value==='number')return <InputNumber aria-label={name} value={value} onChange={onChange}/>;
  return <Input aria-label={name} value={value??''} onChange={event=>onChange(event.target.value)}/>;
}

function AddSources({onReceived}:{onReceived:()=>void}) {
  const {message}=App.useApp();
  const [hint,setHint]=useState('auto');
  const [queue,setQueue]=useState<Row[]>([]);
  const active=useRef<AbortController | undefined>(undefined);
  const groups=useRef(new Map<string,Promise<Row>>());
  useUnsavedNavigationGuard(queue.some(item=>['queued','uploading'].includes(item.state)));
  useEffect(()=>()=>active.current?.abort(),[]);
  useEffect(()=>{
    const item=queue.find(q=>q.state==='queued');if(!item||active.current)return;
    const controller=new AbortController();active.current=controller;
    const update=(values:Row)=>setQueue(rows=>rows.map(r=>r.id===item.id?{...r,...values}:r));
    update({state:'uploading'});
    void item.batch.then((batch:Row)=>uploadDocument(item.file,(progress)=>update({progress}),{signal:controller.signal,batchId:batch.id,contentHint:item.hint,
      onPhase:phase=>update({note:phase})})).then(()=>{update({state:'received',note:item.file.name.toLowerCase().endsWith('.pdf')?'Cleaning existing OCR':'Preparing source'});onReceived();})
      .catch((error:Error)=>{update({state:controller.signal.aborted?'paused':'failed',note:error.message});})
      .finally(()=>{active.current=undefined;setQueue(rows=>[...rows]);});
  },[queue,onReceived]);
  return <Space direction="vertical" className="full-width">
    <Select aria-label="Document type hint" value={hint} onChange={setHint} options={[{value:'auto',label:'Auto-detect'},{value:'guidebook',label:'Guidebook'},{value:'topo',label:'Topo/map'},{value:'general',label:'General climbing document'}]}/>
    <Upload.Dragger multiple accept=".pdf,.docx,.zip,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp" showUploadList={false} beforeUpload={(file,files)=>{
      if(!file.size||file.size>10_000_000_000){void message.error('Choose a nonempty source up to 10 GB.');return Upload.LIST_IGNORE;}
      const key=files.map(f=>f.uid).sort().join(':');
      if(!groups.current.has(key))groups.current.set(key,post('/ingest-batches',{label:files.length>1?`${files.length} sources · ${new Date().toLocaleString()}`:file.name}));
      setQueue(rows=>[...rows,{id:file.uid,file,batch:groups.current.get(key),hint,state:'queued',progress:0}]);return Upload.LIST_IGNORE;
    }}><UploadCloud size={36}/><p className="ant-upload-text">Drop climbing documents here</p><p>PDF, DOCX, ZIP or images · Up to 10 GB per file</p></Upload.Dragger>
    <List size="small" dataSource={queue} renderItem={item=><List.Item><Space direction="vertical" className="full-width"><Space><Text strong>{item.file.name}</Text><Tag>{item.state}</Tag></Space><Progress percent={item.progress} size="small"/><Text>{item.note}</Text><Space>
      {item.state==='uploading'?<Button icon={<Pause size={14}/>} onClick={()=>active.current?.abort()}>Pause</Button>:null}
      {['paused','failed'].includes(item.state)?<Button onClick={()=>void cancelDocumentUpload(item.file).then(()=>setQueue(rows=>rows.filter(r=>r.id!==item.id))).catch(error=>message.error(error.message))}>Cancel</Button>:null}
      {['paused','failed'].includes(item.state)?<Button icon={<Play size={14}/>} onClick={()=>setQueue(rows=>rows.map(r=>r.id===item.id?{...r,state:'queued'}:r))}>Resume</Button>:null}
    </Space></Space></List.Item>}/>
  </Space>;
}

export function CaptureBatches() {
  const [data,setData]=useState<Row>({batches:[]});const [error,setError]=useState<string>();
  const [detail,setDetail]=useState<Row>();
  useEffect(()=>{let live=true;const load=()=>get('/ingest-batches').then(value=>{if(live)setData(value);}).catch(reason=>{if(live)setError(reason.message);});void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},5000);return()=>{live=false;clearInterval(timer);};},[]);
  return <Space direction="vertical" className="full-width">{error?<Alert type="error" message={error}/>:null}<Collapse items={data.batches.map((batch:Row)=>({
    key:batch.id,label:<Space wrap><Text strong>{batch.label}</Text><Text>{batch.prepared}/{batch.total} prepared</Text>{batch.failed?<Tag color="red">{batch.failed} failed</Tag>:null}</Space>,
    children:<Space direction="vertical" className="full-width"><Progress percent={batch.total?Math.round(batch.prepared/batch.total*100):0}/>
      <Button icon={<Eye size={15}/>} onClick={()=>void get(`/ingest-batches/${batch.id}`).then(setDetail).catch(reason=>setError(reason.message))}>Inspect captures</Button>
      {detail?.id===batch.id?<>
        <List dataSource={detail?.captures??[]} renderItem={(capture:Row)=><List.Item><Space direction="vertical" className="full-width">
          <Text>{capture.origin?.entryPath??capture.filename}</Text><Tag>{capture.phase?.replaceAll('_',' ')??capture.state}</Tag>
          {capture.checkpoint?.totalPages?<Progress percent={Math.round(100*(capture.checkpoint.completedPages??0)/capture.checkpoint.totalPages)} format={()=>`${capture.checkpoint.completedPages??0}/${capture.checkpoint.totalPages} pages`}/>:null}
          {capture.errorCode?<Alert type="error" message={capture.errorCode} action={<Button onClick={()=>void post(`/captures/${capture.id}/cleanup-retry`,{}).then(()=>get(`/ingest-batches/${batch.id}`)).then(setDetail).catch(reason=>setError(reason.message))}>Retry cleanup</Button>}/>:null}
        </Space></List.Item>}/>
        {(detail?.entries??[]).filter((entry:Row)=>entry.skippedReason).map((entry:Row)=><Text key={entry.path} type="secondary">Skipped {entry.path}: {entry.skippedReason.replaceAll('_',' ')}</Text>)}
      </>:null}
    </Space>}))}/></Space>;
}

export function Inbox({access,onOpen}:{access:WorkspaceAccess;onOpen:(id:string)=>void}) {
  const [bucket,setBucket]=useState('inbox'),[query,setQuery]=useState(''),[offset,setOffset]=useState(0);
  const [data,setData]=useState<Row>({items:[],counts:{}}),[error,setError]=useState<string>();
  const [capture,setCapture]=useState<Row>();const [adding,setAdding]=useState(false);
  const load=useCallback(async()=>{try{setData(await get(`/inbox?${new URLSearchParams({bucket,q:query,offset:String(offset)})}`));setError(undefined);}catch(reason){setError((reason as Error).message);}},[bucket,query,offset]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},5000);return()=>clearInterval(timer);},[load]);
  const received=useCallback(()=>{setAdding(true);void load();},[load]);
  const empty=!data.items.length&&!Object.values(data.counts).some(Number);
  return <Space direction="vertical" size="large" className="full-width"><div className="page-heading"><Title level={2}>Inbox</Title><Button icon={<RefreshCw size={16}/>} onClick={()=>void load()}>Refresh</Button></div>
    {access.operate?<div className="full-width">{!empty?<Button icon={<Plus size={16}/>} onClick={()=>setAdding(!adding)}>{adding?'Hide source uploads':'Add sources'}</Button>:null}<div hidden={!empty&&!adding}><AddSources onReceived={received}/></div></div>:null}
    <Tabs activeKey={bucket} onChange={key=>{setBucket(key);setOffset(0);}} items={[['inbox','Inbox'],['needs_review','Needs review'],['processing','Processing'],['submitted','Submitted'],['failed','Failed']].map(([key,title])=>({key:key!,label:<Space>{title}<Badge count={data.counts[key!]??0} showZero/></Space>}))}/>
    <Input.Search aria-label="Search sources" placeholder="Search source name or ID" allowClear onSearch={value=>{setQuery(value);setOffset(0);}}/>
    {error?<Alert type="error" message={error}/>:null}
    <List locale={{emptyText:<Empty description={bucket==='inbox'?'No documents need your attention':'No matching documents'}/>}} dataSource={data.items} renderItem={(item:Row)=><List.Item actions={[<Button key="open" icon={<Eye size={15}/>} onClick={()=>item.captureId?void get(`/captures/${item.captureId}`).then(setCapture).catch(reason=>setError(reason.message)):onOpen(item.id)}>{item.captureId?'Inspect preparation':item.issueCount?'Resolve issues':'Review document'}</Button>]}><List.Item.Meta avatar={<FileText size={22}/>} title={<Space wrap><Text strong>{item.name}</Text><Tag>{item.mediaType}</Tag>{item.issueCount?<Tag color="orange">{item.issueCount} issues</Tag>:null}</Space>} description={<Space wrap><Text>{['queued','preparing'].includes(item.cleanupStatus)&&item.mediaType==='application/pdf'?'Cleaning existing OCR':item.cleanupStatus??'Historical source'}</Text><Text>{item.generation?.preparationStage==='testing_ocr_improvement'?'Testing OCR improvement':item.generation?.preparationStage==='finalizing_source'?'Finalizing source':item.generation?.state==='needs_review'?'Needs review':item.runStatus??'Preparation pending'}</Text>{item.generation?.ocr_stack_sha256?<Text>OCR {String(item.generation.ocr_stack_sha256).slice(0,12)}</Text>:null}<Text>{item.candidateCount} facts</Text><Text>{item.nextAction??item.bucket.replaceAll('_',' ')}</Text></Space>}/></List.Item>}/>
    <Pagination current={offset/30+1} pageSize={30} total={data.total??0} onChange={page=>setOffset((page-1)*30)} showSizeChanger={false}/>
    {capture?<Card title={capture.filename} extra={<Button onClick={()=>setCapture(undefined)}>Close</Button>}><Space direction="vertical"><Text>{capture.phase?.replaceAll('_',' ')}</Text>{capture.errorCode?<Alert type="error" message={capture.errorCode}/>:null}{capture.checkpoint?.totalPages?<Progress percent={Math.round(100*(capture.checkpoint.completedPages??0)/capture.checkpoint.totalPages)} format={()=>`${capture.checkpoint.completedPages??0}/${capture.checkpoint.totalPages} pages`}/>:null}<Text>Input SHA-256: {capture.inputSha256}</Text>{capture.state==='failed'&&access.operate?<Button onClick={()=>void post(`/captures/${capture.id}/cleanup-retry`,{}).then(()=>{setCapture(undefined);void load();}).catch(reason=>setError(reason.message))}>Retry cleanup</Button>:null}{['queued','preparing','failed'].includes(capture.state)&&access.operate?<Button onClick={()=>void post(`/captures/${capture.id}/cancel`,{}).then(()=>{setCapture(undefined);void load();}).catch(reason=>setError(reason.message))}>Cancel preparation</Button>:null}</Space></Card>:null}
  </Space>;
}

function citations(value:any):Row[] {
  if(!value||typeof value!=='object')return [];
  if(Array.isArray(value))return value.flatMap(citations);
  return [...(value.citation?[value.citation]:[]),...(value.boundingBox&&value.sourcePageId?[value]:[]),...Object.entries(value).filter(([k])=>k!=='citation').flatMap(([,v])=>citations(v))];
}
export function IssueCard({issue,view,onChanged,onFocus,canReview}:{issue:Row;view:Row;onChanged:()=>Promise<void>;onFocus:()=>void;canReview:boolean}) {
  const {message}=App.useApp();const [editing,setEditing]=useState(false),[reason,setReason]=useState(''),[targetId,setTargetId]=useState<string|undefined>(issue.candidateId);
  const initialCandidate=view.candidates.find((candidate:Row)=>candidate.id===issue.candidateId);
  const [value,setValue]=useState(()=>reviewFactEditorValue(issue.suggestedValue,issue.currentValue,initialCandidate?.effectivePayload??initialCandidate?.raw_payload));
  const usableSuggestion=editableReviewFact(issue.suggestedValue);
  const resolve=async(action:string)=>{try{await post(`/documents/${view.documentId}/issues/${issue.id}/resolutions`,{requestId:crypto.randomUUID(),reviewSetSha256:view.reviewSetSha256,issueSha256:issue.revision,action,
    ...(action==='edit_value'?{value}:{}),...(targetId?{candidateId:targetId}:{}),reason:reason|| (action==='keep_extracted'?'Reviewed cited evidence; keep extracted value':'Reviewed cited evidence; apply correction')});setReason('');setEditing(false);await onChanged();}catch(error){void message.error((error as Error).message);}};
  useUnsavedNavigationGuard(Boolean(editing||reason));
  return <Card size="small" title={<Space><Tag color={issue.resolution?'green':'orange'}>{issue.resolution?'Resolved':'Needs review'}</Tag>{issue.kind}</Space>} onFocus={onFocus} onMouseEnter={onFocus}>
    <Paragraph>{issue.rationale}</Paragraph><Paragraph><Text strong>Current: </Text>{label(issue.currentValue)}</Paragraph>
    {issue.suggestedValue!==undefined?<Paragraph><Text strong>Suggested: </Text>{label(issue.suggestedValue)}</Paragraph>:null}
    {issue.citedText?<blockquote>{issue.citedText}</blockquote>:null}<Button icon={<Eye size={14}/>} onClick={onFocus}>Locate evidence</Button>
    {canReview&&!issue.resolution?<Space direction="vertical" className="full-width">
      {issue.kind==='finding'&&!issue.candidateId&&issue.findingType!=='missing_candidate'?<Select aria-label="Fact to correct" value={targetId} onChange={id=>{setTargetId(id);const candidate=view.candidates.find((c:Row)=>c.id===id);setValue(reviewFactEditorValue(issue.suggestedValue,issue.currentValue,candidate?.effectivePayload??candidate?.raw_payload));}} placeholder="Select the extracted fact" options={view.candidates.filter((c:Row)=>!issue.pageId||c.source_page_id===issue.pageId).map((c:Row)=>({value:c.id,label:c.display_name??c.entity_type}))}/>:null}
      <Input.TextArea aria-label="Resolution reason" value={reason} onChange={event=>setReason(event.target.value)} placeholder="Reason for this decision"/>
      {editing&&value?<Form layout="vertical"><StructuredValue value={value} onChange={setValue}/><Button onClick={()=>void resolve('edit_value')}>Save correction</Button></Form>:null}
      <Space wrap>{usableSuggestion?<Button onClick={()=>void resolve('use_suggestion')}>Use suggestion</Button>:null}<Button onClick={()=>void resolve('keep_extracted')}>Keep extracted</Button>{value?<Button onClick={()=>setEditing(true)}>Edit value</Button>:null}</Space>
    </Space>:null}
  </Card>;
}

function MappingEditor({view,onChanged}:{view:Row;onChanged:()=>Promise<void>}) {
  const {message}=App.useApp();const [mappings,setMappings]=useState<Row[]>(view.mappings);
  useUnsavedNavigationGuard(JSON.stringify(mappings)!==JSON.stringify(view.mappings));
  const update=(member:Row,selection:Row)=>setMappings(rows=>[...rows.filter(m=>m.kind!==member.kind||m.id!==member.id),{kind:member.kind,id:member.id,request:member.kind==='candidate'?{selection}:{expectedRevision:view.subjects.find((s:Row)=>s.subjectId===member.id).revision,schemaVersion:2,selection}}]);
  const family=(subject:Row)=>subject.subjectKind==='reconciliation'?(['area','crag','sector','wall','boulder'].includes(subject.payload.entityType)?'PLACE':subject.payload.entityType==='boulder_problem'?'PROBLEM':subject.payload.entityType==='pitch'?'PITCH':'ROUTE'):({topo_mapping:'TOPO',access_map:'ACCESS_MAP',geographic_feature:'ACCESS_FEATURE',place_observation:'PLACE_CONTEXT'} as Row)[subject.subjectKind];
  return <Space direction="vertical" className="full-width">{view.members.filter((m:Row)=>m.publishable).map((member:Row)=>{
    const candidate=view.candidates.find((c:Row)=>c.id===member.id),subject=view.subjects.find((s:Row)=>s.subjectId===member.id);
    const chosen=mappings.find(m=>m.kind===member.kind&&m.id===member.id)?.request.selection??{visibility:'MEMBERS',...(member.kind==='subject'?{references:[]}: {})};
    const reference=(key:string,value:unknown)=>{const next={...chosen};delete next[key];if(value!==undefined)next[key]=value;update(member,next);};
    const type=candidate?.entity_type??subject?.payload?.entityType;
    const dependencies=(subject?.dependencies??[]).map((dep:Row)=>({bound:dep,subject:view.subjects.find((s:Row)=>s.subjectId===dep.subjectId)})).filter((d:Row)=>d.subject?.subjectKind==='reconciliation');
    return <Card key={member.id} size="small" title={candidate?.display_name??label(subject?.payload?.name??subject?.subjectKind)}><Space direction="vertical" className="full-width">
      <Select aria-label="RockDB visibility" value={chosen.visibility} disabled={subject&&subject.subjectKind!=='reconciliation'} options={['PRIVATE','MEMBERS','PUBLIC'].map(value=>({value,label:value}))} onChange={visibility=>update(member,{...chosen,visibility})}/>
      {candidate?<>
        <CatalogEntitySelect id={`target-${member.id}`} label="Update an existing RockDB entity (optional)" entityKind={type==='boulder_problem'?'PROBLEM':'PLACE'} onChange={entity=>{const next={...chosen};delete next.targetCatalogEntityId;delete next.baseCatalogVersion;update(member,{...next,...(entity?{targetCatalogEntityId:entity.id,baseCatalogVersion:entity.version}:{})});}}/>
        {['area','crag','sector'].includes(type)?<CatalogEntitySelect id={`parent-${member.id}`} label={type==='area'?'RockDB parent (optional)':'RockDB parent'} entityKind="PLACE" onChange={entity=>reference('parentCatalogEntityId',entity?.id)}/>:null}
        {type==='boulder_problem'?<CatalogEntitySelect id={`boulder-${member.id}`} label="RockDB boulder" entityKind="PLACE" onChange={entity=>reference('boulderCatalogEntityId',entity?.id)}/>:null}
        {!['area','crag','sector','boulder_problem'].includes(type)?<Alert type="info" message="Use the contextual reconciliation or place evidence editor to prepare this fact for RockDB."/>:null}
      </>:<>
        {['topo_mapping','access_map','place_observation'].includes(subject.subjectKind)?<Input aria-label="RockDB evidence name" value={chosen.name??''} onChange={e=>reference('name',e.target.value)}/>:null}
        <SubjectCatalogSelect label="Update an existing RockDB entity (optional)" entityKind={family(subject)} value={chosen.target} onChange={value=>reference('target',value)}/>
        {['area','crag','sector','wall','boulder'].includes(type)?<SubjectCatalogSelect label={type==='area'?'RockDB parent (optional)':'RockDB parent'} value={chosen.parent} onChange={value=>reference('parent',value)}/>:null}
        {type==='boulder_problem'?<SubjectCatalogSelect label="RockDB boulder" value={chosen.boulder} onChange={value=>reference('boulder',value)}/>:null}
        {type==='pitch'?<SubjectCatalogSelect label="RockDB multipitch route" entityKind="ROUTE" value={chosen.route} onChange={value=>reference('route',value)}/>:null}
        {subject.subjectKind!=='reconciliation'||['sport_route','multipitch_route'].includes(type)?<SubjectCatalogSelect label="RockDB place" value={chosen.place} onChange={value=>reference('place',value)}/>:null}
        {subject.subjectKind==='place_observation'?<><SubjectCatalogSelect label="RockDB starting point" entityKind="ACCESS_FEATURE" value={chosen.startingPoint} onChange={value=>reference('startingPoint',value)}/><SubjectCatalogSelect label="RockDB approach" entityKind="ACCESS_FEATURE" value={chosen.approach} onChange={value=>reference('approach',value)}/></>:null}
        {dependencies.map(({bound,subject:dependency}:Row)=><SubjectCatalogSelect key={dependency.subjectId} sourceSubjectId={dependency.subjectId} label={`RockDB identity for ${label(dependency.payload.selectedValues?.name??dependency.payload.entityType)}`} entityKind={family(dependency)} value={chosen.references?.find((r:Row)=>r.subjectId===bound.subjectId)?.catalog} onChange={catalog=>reference('references',[...(chosen.references??[]).filter((r:Row)=>r.subjectId!==bound.subjectId),...(catalog&&bound.stampId?[{subjectId:bound.subjectId,subjectRevision:bound.revision,stampId:bound.stampId,catalog}]:[])])}/>)}
      </>}
      <Button onClick={()=>update(member,chosen)}>Use these mappings</Button>
    </Space></Card>;})}<Button onClick={()=>void post(`/documents/${view.documentId}/mappings`,{requestId:crypto.randomUUID(),reviewSetSha256:view.reviewSetSha256,mappings}).then(onChanged).catch(error=>message.error(error.message))}>Save RockDB mappings</Button></Space>;
}

function ParserFeedback({view,page,onRecorded}:{view:Row;page?:Row;onRecorded:()=>void}) {
  const {message}=App.useApp();const [component,setComponent]=useState('route_parsing'),[entityType,setEntityType]=useState('sport_route');
  const [problem,setProblem]=useState(''),[name,setName]=useState(''),[grade,setGrade]=useState(''),[sourceText,setSourceText]=useState(''),[regionId,setRegionId]=useState<string>();
  const imageBacked=['cleanup','ocr_text','table_reconstruction'].includes(component);
  const regions:Row[]=page?.artifact?.ocrRegionSet?.regions??[],region=regions.find(item=>item.regionId===(regionId??regions[0]?.regionId));
  useUnsavedNavigationGuard(Boolean(problem||name||grade||sourceText));
  return <Form layout="vertical"><Paragraph>Report a recurring pattern independently of correcting this document. OCR and table reports bind the expected result to exact page pixels.</Paragraph>
    <Form.Item label="Affected component"><Select aria-label="Affected component" value={component} onChange={setComponent} options={['cleanup','ocr_text','table_reconstruction','normalization','route_parsing'].map(value=>({value,label:value.replaceAll('_',' ')}))}/></Form.Item>
    <Form.Item label="Problem"><Input.TextArea aria-label="Problem" value={problem} onChange={e=>setProblem(e.target.value)}/></Form.Item>
    {imageBacked?<><Form.Item label="Exact image region"><Select aria-label="Exact image region" value={region?.regionId} onChange={setRegionId}
      options={regions.map(item=>({value:item.regionId,label:`${item.role} · ${item.regionId}`}))}/></Form.Item>
      <Form.Item label={component==='cleanup'?'Text that must be excluded':'Correct text missing from extraction'}><Input.TextArea aria-label="Image expectation text" value={sourceText} onChange={e=>setSourceText(e.target.value)}/></Form.Item></>:<>
      <Form.Item label="Expected fact type"><Select aria-label="Expected fact type" value={entityType} onChange={setEntityType} options={['area','crag','sector','sport_route','boulder_problem','access_note','hazard_note'].map(value=>({value,label:value.replaceAll('_',' ')}))}/></Form.Item>
      <Form.Item label="Expected name"><Input aria-label="Expected name" value={name} onChange={e=>setName(e.target.value)}/></Form.Item>
      <Form.Item label="Expected grade (optional)"><Input aria-label="Expected grade" value={grade} onChange={e=>setGrade(e.target.value)}/></Form.Item>
      <Form.Item label={`Exact cited text — page ${page?.pageNumber??'unavailable'}`}><Input.TextArea aria-label="Exact cited text" value={sourceText} onChange={e=>setSourceText(e.target.value)}/></Form.Item></>}
    <Button disabled={!page||!problem||!sourceText||(!imageBacked&&!name)||(imageBacked&&!region)} onClick={()=>void post(`/documents/${view.documentId}/parser-feedback`,{
      requestId:crypto.randomUUID(),reviewSetSha256:view.reviewSetSha256,sourcePageId:page!.id,component,problem,
      ...(imageBacked?{expectedImage:{kind:component==='cleanup'?'exclusion':'ocr_text',regionId:region!.regionId,cropSha256:region!.cropSha256,
        boundingBox:region!.boundingBox,extractionVersion:page!.extractionVersion,...(component==='cleanup'?{excludedText:sourceText}:{expectedText:sourceText})}}:
        {expectedFact:{entityType,displayName:name,...(grade?{grade}:{}),sourceText,extractionVersion:page!.extractionVersion}})})
      .then(result=>{void message.success(result.clusterId?'Pattern linked to parser improvement':'Pattern recorded');setProblem('');setName('');setGrade('');setSourceText('');onRecorded();}).catch(error=>message.error(error.message))}>Report parser pattern</Button>
  </Form>;
}

function ReparseComparison({view,onChanged,onFocus}:{view:Row;onChanged:()=>Promise<void>;onFocus:(item:Row)=>void}) {
  const {message}=App.useApp();const [target,setTarget]=useState<string>();
  function withCurrentCitations(previous:any,current:any):any {
    if(Array.isArray(previous))return previous.map((value,index)=>withCurrentCitations(value,current?.[index]));
    if(previous&&typeof previous==='object')return Object.fromEntries(Object.entries(previous).map(([key,value])=>[key,
      ['citation','evidenceOrigin'].includes(key)?current?.[key]:withCurrentCitations(value,current?.[key])]));
    return previous;
  }
  return <Space direction="vertical" className="full-width"><Paragraph>The current extraction requires a new review. Compare earlier corrections with its evidence before reapplying a value.</Paragraph>
    <Select aria-label="Current fact to compare" value={target} onChange={value=>{setTarget(value);onFocus(view.candidates.find((c:Row)=>c.id===value));}} options={view.candidates.map((c:Row)=>({value:c.id,label:c.display_name??c.entity_type}))}/>
    <List dataSource={view.priorCorrections} renderItem={(item:Row)=><List.Item><Space direction="vertical"><Text>{item.reason}</Text><Paragraph>{label(item.value_json)}</Paragraph>
      <Button disabled={!target||!item.value_json?.entityType} onClick={()=>{const candidate=view.candidates.find((c:Row)=>c.id===target);
        void post(`/documents/${view.documentId}/issues/${target}/resolutions`,{requestId:crypto.randomUUID(),reviewSetSha256:view.reviewSetSha256,
          issueSha256:candidate.reviewRevision,action:'edit_value',value:withCurrentCitations(item.value_json,candidate.raw_payload),
          reason:`Deliberately reapplied correction ${item.id} after reviewing current evidence`}).then(onChanged).catch(error=>message.error(error.message));}}>Reapply after checking current evidence</Button>
    </Space></List.Item>}/>
  </Space>;
}

export function DocumentWorkspace({id,access}:{id:string;access:WorkspaceAccess}) {
  const {message}=App.useApp();const [view,setView]=useState<Row>(),[error,setError]=useState<string>(),[pageId,setPageId]=useState<string>();
  const [topo,setTopo]=useState<Row>(),[topoError,setTopoError]=useState<string>(),[topoBusy,setTopoBusy]=useState(false),[topoUnit,setTopoUnit]=useState<string>();
  const [topoCorrection,setTopoCorrection]=useState<Row>();
  const [topoImageCorrection,setTopoImageCorrection]=useState<Row>();
  const [topoPageNote,setTopoPageNote]=useState('');
  const loadTopo=useCallback(async()=>{try{setTopo(await get(`/documents/${id}/topo-records`));setTopoError(undefined);}catch(reason){
    setTopo(undefined);setTopoError(reason instanceof ApiError&&reason.status===404?undefined:(reason as Error).message);
  }},[id]);
  useEffect(()=>{void loadTopo();},[loadTopo]);
  useEffect(()=>{if(!topo?.job||!['queued','running','passes_complete','finalizing'].includes(topo.job.state))return;
    const timer=setInterval(()=>void loadTopo(),60000);return()=>clearInterval(timer);},[topo?.job?.state,loadTopo]);
  const [editingFact,setEditingFact]=useState<Row>();
  const [matchingFields,setMatchingFields]=useState<Row[]>([]);const [expanded,setExpanded]=useState<string[]>([]);
  const [selected,setSelected]=useState<Row>(),[zoom,setZoom]=useState(1),[rotation,setRotation]=useState(0),[timeline,setTimeline]=useState<Row[]>([]);
  const load=useCallback(async()=>{try{const result=await get(`/documents/${id}/review-workspace`);setView(result);setPageId(current=>result.pages.some((p:Row)=>p.id===current)?current:result.issues.find((i:Row)=>!i.resolution)?.pageId??result.pages[0]?.id);setError(undefined);}catch(reason){setError((reason as Error).message);}},[id]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);return()=>clearInterval(timer);},[load]);
  if(!view)return error?<Alert type="error" message={error}/>:<Spin/>;
  const page=view.pages.find((p:Row)=>p.id===pageId);
  const focus=(item:Row)=>{if(!item)return;setSelected(item);const cited=citations(item.raw_payload??item.evidence)[0];const target=cited?.sourcePageId??item.pageId??item.source_page_id;if(view.pages.some((p:Row)=>p.id===target))setPageId(target);};
  const sameBox=(a:Row,b:Row)=>['x','y','width','height'].every(key=>Math.abs(Number(a[key])-Number(b[key]))<.001);
  const selectedRegions=citations(selected?.raw_payload??selected?.evidence??{}).filter(c=>(c.sourcePageId===pageId||c.pageNumber===page?.pageNumber)&&c.boundingBox);
  const fields=view.candidates.flatMap((candidate:Row)=>Object.entries(candidate.effectivePayload??candidate.raw_payload).filter(([key])=>key!=='entityType').map(([key,value])=>({candidate,key,value,citations:citations(value)})));
  const regions:Row[]=[];
  for(const field of fields)for(const citation of field.citations)if((citation.sourcePageId===pageId||citation.pageNumber===page?.pageNumber)&&citation.boundingBox&&!regions.some(r=>sameBox(r.boundingBox,citation.boundingBox)))regions.push(citation);
  if(selected?.kind==='cleanup'&&selected.pageId===pageId&&selected.evidence)regions.push({boundingBox:selected.evidence});
  const width=page?.width||800,height=page?.height||1100;
  const rotated=rotation===90||rotation===270;
  const transform=rotation===90?`translate(${height} 0) rotate(90)`:rotation===180?`translate(${width} ${height}) rotate(180)`:rotation===270?`translate(0 ${width}) rotate(270)`:'rotate(0)';
  const approve=async()=>{try{const stamp=await post(`/documents/${id}/final-stamp-batches`,{requestId:crypto.randomUUID(),reviewSetSha256:view.reviewSetSha256,outcome:view.readiness.publishableCount?'approved':'reviewed_empty'});
    if(access.submit&&view.readiness.publishableCount)await post('/submission-batches',{requestId:crypto.randomUUID(),documentStampId:stamp.id});
    await load();void message.success('Document review recorded.');}catch(reason){void message.error((reason as Error).message);await load();}};
  const rebuildTopo=async()=>{setTopoBusy(true);try{await post(`/documents/${id}/topo-records/rebuild`,{requestId:crypto.randomUUID()});await loadTopo();void message.success('Source record extraction queued.');}catch(reason){void message.error((reason as Error).message);}finally{setTopoBusy(false);}};
  const resolveTopo=async()=>{if(!topo||!topoCorrection?.reason?.trim())return;setTopoBusy(true);try{
    await post(`/documents/${id}/topo-records/issues/resolve`,{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
      sourceEvidenceSha256:topo.sourceEvidenceSha256,issueSha256:topoCorrection.issue.sha256,
      recordKey:topoCorrection.record.key,fieldName:topoCorrection.fieldName,
      correctedValue:topoCorrection.value,citedSourceUnitKey:topoCorrection.sourceUnitKey,
      reason:topoCorrection.reason.trim()});setTopoCorrection(undefined);await loadTopo();
    void message.success('Source-bound correction recorded in a new revision.');
  }catch(reason){void message.error((reason as Error).message);}finally{setTopoBusy(false);}};
  const resolveTopoImage=async()=>{if(!topo||!topoImageCorrection?.reason?.trim())return;setTopoBusy(true);try{
    await post(`/documents/${id}/topo-records/images/resolve`,{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
      sourceEvidenceSha256:topo.sourceEvidenceSha256,issueSha256:topoImageCorrection.issue.sha256,
      pageId:topoImageCorrection.issue.pageId,regionKey:topoImageCorrection.issue.field,
      decision:topoImageCorrection.decision,labels:topoImageCorrection.decision==='cited_labels'?
        topoImageCorrection.labelsText.split(',').map((value:string)=>value.trim()).filter(Boolean):[],
      reason:topoImageCorrection.reason.trim()});setTopoImageCorrection(undefined);await loadTopo();
    void message.success('Image assessment recorded in a new revision.');
  }catch(reason){void message.error((reason as Error).message);}finally{setTopoBusy(false);}};
  const approveTopo=async()=>{if(!topo)return;setTopoBusy(true);try{await post(`/documents/${id}/topo-records/approve`,{requestId:crypto.randomUUID(),revisionId:topo.revisionId,reviewSetSha256:topo.reviewSetSha256});await loadTopo();void message.success('Immutable topo export approved.');}catch(reason){void message.error((reason as Error).message);}finally{setTopoBusy(false);}};
  const checkTopoPage=async(decision:'verified'|'needs_correction')=>{if(!topo||!pageId||!topoPageNote.trim())return;setTopoBusy(true);try{
    await post(`/documents/${id}/topo-records/pages/${pageId}/visual-check`,{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
      sourceEvidenceSha256:topo.sourceEvidenceSha256,decision,note:topoPageNote.trim()});
    setTopoPageNote('');await loadTopo();void message.success('Page image check recorded in a new revision.');
  }catch(reason){void message.error((reason as Error).message);}finally{setTopoBusy(false);}};
  const visibleUnits:Row[]=(topo?.units??[]).filter((unit:Row)=>!pageId||unit.pageId===pageId);
  const focusedUnit:Row|undefined=visibleUnits.find(unit=>unit.key===topoUnit)??visibleUnits[0];
  const focusedRecords:Row[]=(topo?.records??[]).filter((record:Row)=>record.sourceUnitKey===focusedUnit?.key);
  return <Space direction="vertical" className="full-width" size="large"><div className="page-heading"><div><Title level={2}>{view.filename}</Title><Text>{view.generation?.preparationStage==='testing_ocr_improvement'?'Testing OCR improvement':view.generation?.preparationStage==='finalizing_source'?'Finalizing source':view.readiness.processing?'Processing':view.stamp?'Review approved':view.issues.some((i:Row)=>!i.resolution)||view.generation?.state==='needs_review'?'Needs review':'Ready for confirmation'}</Text></div><Space><Button icon={<Download size={16}/>} href={`${base}/documents/${view.documentId}/source`}>Download source</Button><Button icon={<RefreshCw size={16}/>} onClick={()=>void load()}>Refresh</Button></Space></div>
    {error?<Alert type="error" message={error}/>:null}
    {view.currentSourceDocumentId&&view.currentSourceDocumentId!==view.documentId?<Alert type="info" message="A cleaned successor is current" action={<Button href={`?view=source&source=${view.workspaceDocumentId}`}>Review current version</Button>}/>:null}
    <div className="document-workspace"><nav aria-label="Document pages" className="document-thumbnails">{view.pages.map((p:Row)=><Button key={p.id} type={p.id===pageId?'primary':'default'} className="page-thumbnail" onClick={()=>{setPageId(p.id);setRotation(0);}}><img alt={`Page ${p.pageNumber}`} src={`${base}/source-pages/${p.id}/image`}/><span>Page {p.pageNumber} · {view.issues.filter((i:Row)=>i.pageId===p.id&&!i.resolution).length} issues</span></Button>)}</nav>
      <section aria-label="Source evidence" className="document-evidence"><Space><Button aria-label="Zoom out" icon={<ZoomOut size={16}/>} onClick={()=>setZoom(Math.max(.5,zoom-.25))}/><Text>{Math.round(zoom*100)}%</Text><Button aria-label="Zoom in" icon={<ZoomIn size={16}/>} onClick={()=>setZoom(Math.min(4,zoom+.25))}/><Button aria-label="Rotate page" icon={<RotateCw size={16}/>} onClick={()=>setRotation((rotation+90)%360)}/></Space>
        {page?<div className="evidence-scroll"><svg className="source-evidence-svg" style={{width:`${zoom*100}%`}} viewBox={`0 0 ${rotated?height:width} ${rotated?width:height}`} aria-label={`Immutable source, page ${page.pageNumber}`}>
          <g transform={transform}><image href={`${base}/source-pages/${page.id}/image`} width={width} height={height}/>
          {regions.map((c,index)=>{const choose=()=>setMatchingFields(fields.filter((field:Row)=>field.citations.some((citation:Row)=>citation.boundingBox&&sameBox(citation.boundingBox,c.boundingBox))));
            return <rect key={index} className={selectedRegions.some(r=>sameBox(r.boundingBox,c.boundingBox))?'citation-selected':'citation-region'} x={c.boundingBox.x*width} y={c.boundingBox.y*height} width={c.boundingBox.width*width} height={c.boundingBox.height*height}
              tabIndex={0} role="button" aria-label={`Cited region ${index+1}`} onClick={choose} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();choose();}}}/>;})}</g>
        </svg></div>:<Empty description="Evidence appears after source preparation and parsing"/>}
        {matchingFields.length?<Card size="small" title="Fields citing the selected region"><List dataSource={matchingFields} renderItem={(field:Row)=><List.Item><Button type="link" onClick={()=>focus({...field.candidate,raw_payload:field.value})}>{field.candidate.display_name} · {field.key}</Button></List.Item>}/></Card>:null}
        {selected&&!selectedRegions.length?<Alert type="info" message="Cited text" description={selected.citedText||citations(selected.raw_payload).map(c=>c.sourceText).filter(Boolean).join('\n')||'No region locator is available; review the source text.'}/>:null}

      </section>
      <section aria-label="Facts and issues" className="document-facts"><Tabs items={[
        {key:'issues',label:`Issues (${view.issues.filter((i:Row)=>!i.resolution).length})`,children:<Space direction="vertical" className="full-width">{view.issues.map((issue:Row)=><IssueCard key={`${issue.id}:${issue.revision}`} issue={issue} view={view} onChanged={load} onFocus={()=>focus(issue)} canReview={access.review}/>)}</Space>},
        {key:'facts',label:`Facts (${view.candidates.length+view.subjects.length})`,children:<Space direction="vertical" className="full-width"><List dataSource={view.candidates} renderItem={(candidate:Row)=><List.Item><Card size="small" className="full-width" onMouseEnter={()=>focus(candidate)} onFocus={()=>focus(candidate)} title={<Button type="link" onClick={()=>focus(candidate)}>{candidate.display_name}</Button>}><Text>{candidate.entity_type}</Text>{Object.entries(candidate.effectivePayload??candidate.raw_payload??{}).filter(([key])=>key!=='entityType').map(([key,value])=><Paragraph key={key} tabIndex={0} onFocus={()=>focus({...candidate,raw_payload:value})}><Text strong>{key}: </Text>{label(value)}</Paragraph>)}{access.review?<Button onClick={()=>setEditingFact({id:candidate.id,kind:'candidate',candidateId:candidate.id,pageId:candidate.source_page_id,currentValue:candidate.effectivePayload??candidate.raw_payload,evidence:candidate.source_citations,revision:candidate.reviewRevision,rationale:'Review and correct this fact against its cited source'})}>Edit fact</Button>:null}</Card></List.Item>}/><List dataSource={view.subjects} renderItem={(subject:Row)=><List.Item><Card size="small" className="full-width" title={subject.subjectKind.replaceAll('_',' ')} onFocus={()=>focus({evidence:subject.citations})} onMouseEnter={()=>focus({evidence:subject.citations})}>
          <Paragraph>{label(subject.payload.selectedValues??subject.payload.name??subject.payload.state??`Revision ${subject.revision}`)}</Paragraph>
          {subject.reviewIssues?.length?<Alert type="warning" message={subject.reviewIssues.join(' · ')}/>:null}
          {access.review?<Button onClick={()=>setExpanded(keys=>[...new Set([...keys,'context'])])}>Edit contextual evidence</Button>:null}
        </Card></List.Item>}/></Space>},
        {key:'mappings',label:'RockDB mappings',children:access.review?<MappingEditor key={`${id}:${view.mappingRevision}`} view={view} onChanged={load}/>:<Text>{view.mappings.length} reviewed mappings</Text>}
      ]}/></section></div>
    {editingFact?<IssueCard key={`${editingFact.id}:${editingFact.revision}`} issue={editingFact} view={view} onChanged={async()=>{setEditingFact(undefined);await load();}} onFocus={()=>focus(editingFact)} canReview={access.review}/>:null}
    {topoError?<Alert type="error" message="Structured topo records unavailable" description={topoError} action={<Button onClick={()=>void loadTopo()}>Retry</Button>}/>:null}
    {topo?<Card title="Structured topo records" extra={<Space><Button onClick={()=>void loadTopo()}>Refresh</Button>{access.operate?<Button loading={topoBusy} onClick={()=>void rebuildTopo()}>Rebuild from source</Button>:null}</Space>}>
      <Space direction="vertical" className="full-width"><Space wrap><Tag>{topo.receipt?.counts?.routeRows??0} source route rows</Tag><Tag>{topo.receipt?.counts?.verifiedRoutes??0} verified routes</Tag><Tag>{topo.records.length} records</Tag><Tag color={topo.ready?'green':'orange'}>{topo.ready?'Ready for approval':'Needs source review'}</Tag><Tag>{topo.reviewStatus==='approved'?'Human approved':'Review pending'}</Tag></Space>
      {topo.job?<Card size="small" title={`Extraction job · ${topo.job.state}`}><Progress percent={Math.round(100*(topo.job.completedPages??0)/Math.max(1,topo.job.totalPages??1))}/><Text>{topo.job.completedPages}/{topo.job.totalPages} pages · attempt {topo.job.attemptCount}</Text>{topo.job.errorCode?<Alert type="error" message={topo.job.errorCode}/>:null}</Card>:null}
      {topo.blockers.length?<Alert type="warning" message={`${topo.blockers.length} readiness blockers`} description={<List size="small" dataSource={topo.blockers.slice(0,50)} renderItem={(blocker:string)=><List.Item>{blocker}</List.Item>}/>}/>:null}
      {topo.issues?.length?<List size="small" header={`Structured issues (${topo.issues.length})`} pagination={{pageSize:20}}
        dataSource={topo.issues} renderItem={(issue:Row)=>{const record=topo.records.find((item:Row)=>item.key===issue.recordKey||
          item.sourceUnitKey===issue.sourceUnitKey&&Boolean(issue.field))??
          (issue.code==='page_needs_correction'?topo.records.find((item:Row)=>topo.units.find((unit:Row)=>unit.key===item.sourceUnitKey)?.pageId===issue.pageId&&
            (item.kind.endsWith('route')||item.kind==='boulder_problem')):undefined);
          const fieldName=issue.field??'name';const sourceUnitKey=issue.sourceUnitKey??record?.sourceUnitKey;
          return <List.Item actions={access.review&&['image_unresolved','image_assessment_contradiction','uncited_image_label','image_region_unassessed'].includes(issue.code)?[<Button key="image" onClick={()=>{
            setPageId(issue.pageId);setTopoImageCorrection({issue,decision:'no_route_labels',labelsText:'',reason:''});
          }}>Assess source image</Button>]:access.review&&sourceUnitKey&&record?[<Button key="resolve" onClick={()=>setTopoCorrection({issue,record,fieldName,sourceUnitKey,value:record.fields[fieldName],reason:''})}>Correct from source</Button>]:[]}>
          <Space direction="vertical"><Text code>{issue.code}{issue.pageId?` · page ${topo.units.find((unit:Row)=>unit.pageId===issue.pageId)?.pageNumber??'?'}`:''}</Text><Text>{issue.message}</Text></Space>
        </List.Item>;}}/>:null}
      {topoCorrection?<Card size="small" title={`Resolve ${topoCorrection.issue.code}`}><Space direction="vertical" className="full-width">
        <Text>Compare the cited source unit with the page image before recording this value.</Text>
        <Paragraph copyable>{topo.units.find((unit:Row)=>unit.key===topoCorrection.sourceUnitKey)?.rawText}</Paragraph>
        {topoCorrection.issue.code==='page_needs_correction'?<Select aria-label="Field to correct" value={topoCorrection.fieldName}
          options={Object.keys(topoCorrection.record.fields).map(field=>({value:field,label:field}))}
          onChange={fieldName=>setTopoCorrection((current:Row)=>({...current,fieldName,value:current.record.fields[fieldName]}))}/>:null}
        <StructuredValue name={topoCorrection.fieldName} value={topoCorrection.value} onChange={value=>setTopoCorrection((current:Row)=>({...current,value}))}/>
        <Input.TextArea aria-label="Correction reason" value={topoCorrection.reason} onChange={event=>setTopoCorrection((current:Row)=>({...current,reason:event.target.value}))} maxLength={4000}/>
        <Space><Button type="primary" loading={topoBusy} disabled={!topoCorrection.reason.trim()} onClick={()=>void resolveTopo()}>Append correction</Button><Button onClick={()=>setTopoCorrection(undefined)}>Cancel</Button></Space>
      </Space></Card>:null}
      {topoImageCorrection?<Card size="small" title={`Assess image region ${topoImageCorrection.issue.field}`}><Space direction="vertical" className="full-width">
        <Text>Inspect the exact page image above. Printed diagram numbers alone do not establish routes.</Text>
        <Select aria-label="Image assessment" value={topoImageCorrection.decision}
          options={[{value:'no_route_labels',label:'No route labels'},{value:'cited_labels',label:'Cited route labels'}]}
          onChange={decision=>setTopoImageCorrection((current:Row)=>({...current,decision}))}/>
        {topoImageCorrection.decision==='cited_labels'?<Input aria-label="Cited image labels" value={topoImageCorrection.labelsText}
          placeholder="Comma-separated labels linked to printed rows"
          onChange={event=>setTopoImageCorrection((current:Row)=>({...current,labelsText:event.target.value}))}/>:null}
        <Input.TextArea aria-label="Image assessment reason" value={topoImageCorrection.reason} maxLength={4000}
          onChange={event=>setTopoImageCorrection((current:Row)=>({...current,reason:event.target.value}))}/>
        <Space><Button type="primary" loading={topoBusy} disabled={!topoImageCorrection.reason.trim()||
          topoImageCorrection.decision==='cited_labels'&&!topoImageCorrection.labelsText.trim()}
          onClick={()=>void resolveTopoImage()}>Append image assessment</Button>
          <Button onClick={()=>setTopoImageCorrection(undefined)}>Cancel</Button></Space>
      </Space></Card>:null}
      {access.review&&pageId&&topo.receipt?.issues?.some((issue:Row)=>issue.code==='visual_verification_required'&&issue.pageId===pageId)?<Card size="small" title={`Check page ${page?.pageNumber} against its source image`}>
        <Space direction="vertical" className="full-width"><Text>Compare every route row and printed field with the page image above before confirming.</Text>
          <Input.TextArea aria-label="Page image review note" rows={2} maxLength={4000} value={topoPageNote} onChange={event=>setTopoPageNote(event.target.value)} placeholder="Record what you checked or what needs correction"/>
          <Space><Button disabled={!topoPageNote.trim()} loading={topoBusy} onClick={()=>void checkTopoPage('verified')}>Verified against image</Button>
            <Button disabled={!topoPageNote.trim()} loading={topoBusy} onClick={()=>void checkTopoPage('needs_correction')}>Needs correction</Button></Space></Space>
      </Card>:null}
      <div className="topo-record-workspace"><section aria-label="Source units"><List size="small" pagination={{pageSize:20}} dataSource={visibleUnits} renderItem={(unit:Row)=><List.Item><Button type="link" onClick={()=>setTopoUnit(unit.key)}>{unit.kind} · {unit.rawText?.slice(0,110)||'Image region'}</Button></List.Item>}/></section>
        <section aria-label="Structured records"><Text strong>Records for selected source unit</Text>{focusedUnit?<Paragraph copyable>{focusedUnit.rawText||JSON.stringify(focusedUnit.locator)}</Paragraph>:<Empty description="Select a source unit"/>}
          <List size="small" dataSource={focusedRecords} renderItem={(record:Row)=><List.Item><Space direction="vertical"><Tag>{record.kind}</Tag><pre className="source-fact-json">{JSON.stringify({fields:record.fields,citations:record.citations},null,2)}</pre></Space></List.Item>}/></section></div>
      <Space>{topo.exportReady?<Button icon={<Download size={16}/>} href={`${base}/documents/${id}/topo-export`}>Download versioned JSON</Button>:null}
        {access.review&&topo.ready&&topo.reviewStatus!=='approved'?<Button type="primary" loading={topoBusy} onClick={()=>void approveTopo()}>Approve immutable export</Button>:null}</Space></Space>
      {(topo.approvedRevisions??[]).length?<List size="small" header="Approved immutable revisions" dataSource={topo.approvedRevisions} renderItem={(revision:Row)=><List.Item actions={[<Button key="download" type="link" href={`${base}/documents/${id}/topo-export/${revision.revisionId}`}>Download</Button>]}><Text code>{String(revision.artifactSha256).slice(0,16)}</Text></List.Item>}/>:null}
    </Card>:null}
    <Card title="Readiness"><List size="small" dataSource={view.readiness.blockers.length?view.readiness.blockers:['Source prepared','Processing and automated review complete','Issues resolved']} renderItem={(item:string)=><List.Item>{item}</List.Item>}/>
      {access.review?<Button type="primary" icon={<CheckCircle2 size={16}/>} disabled={!view.readiness.ready||Boolean(view.stamp)} onClick={()=>void approve()}>{!view.readiness.publishableCount?'Finish review — nothing to submit':access.submit?'Approve & Submit to RockDB':'Approve for submission'}</Button>:null}
      {view.submission&&view.submission.submitted<view.submission.total?<Alert type="warning" message={`${view.submission.submitted}/${view.submission.total} RockDB receipts received`} description="Review is approved. Inspect the unfinished proposals and retry their sealed content." action={<Button href="?view=submissions">Inspect submission results</Button>}/>:null}
      {access.submit&&view.stamp?.outcome==='approved'&&(!view.submission||view.submission.submitted<view.submission.total)?<Button icon={<Send size={16}/>} onClick={()=>void post('/submission-batches',{requestId:crypto.randomUUID(),documentStampId:view.stamp.id}).then(load).catch(error=>message.error(error.message))}>Submit approved document</Button>:null}
    </Card>
    <Collapse activeKey={expanded} onChange={keys=>setExpanded(typeof keys==='string'?[keys]:keys)} items={[
      ...(access.review?[{key:'feedback',label:'Report parser pattern',children:<ParserFeedback view={view} page={page} onRecorded={()=>void load()}/>},
      {key:'comparison',label:'Compare earlier corrections',children:<ReparseComparison view={view} onChanged={load} onFocus={focus}/>}]:[]),
      ...(access.review?[{key:'context',label:'Contextual evidence editors',children:<Tabs items={[{key:'evidence',label:'Topo, map and geography',children:<EvidenceWorkspace canOperate={access.operate} canSubmit={access.submit} sourceDocumentId={view.documentId}/>},{key:'reconcile',label:'Reconciliation',children:<ReconciliationWorkspace canOperate={access.operate} canSubmit={access.submit} sourceDocumentId={view.documentId}/>},{key:'edition',label:'Edition',children:<SourceEditions canConfigure={access.configure}/>}]}/>}]:[]),
      {key:'provenance',label:'Source provenance and parser history',children:<Space direction="vertical"><Text copyable>Cleaned source SHA-256: {view.sourceSha256}</Text>{view.captures.map((capture:Row)=><Paragraph key={capture.id}>Input SHA-256: {capture.input_sha256} · Received PDF: {capture.deletion_state}</Paragraph>)}{access.operate?<Button onClick={()=>void post(`/documents/${id}/prepare-source`,{requestId:crypto.randomUUID()}).then(()=>message.success('Successor preparation queued; historical evidence is retained')).catch(error=>message.error(error.message))}>Prepare cleaned successor</Button>:null}<Text>{view.runs.length} extraction versions. Earlier corrections and stamps remain in history.</Text></Space>},
      {key:'timeline',label:'Document history',children:<Space direction="vertical"><Button onClick={()=>void get(`/documents/${id}/timeline`).then(result=>setTimeline(result.events)).catch(error=>message.error(error.message))}>Load timeline</Button><Timeline items={timeline.map(event=>({children:<Space><Text>{event.kind.replaceAll('_',' ')}</Text><Text type="secondary">{new Date(event.at).toLocaleString()}</Text></Space>}))}/></Space>}
    ]}/>
  </Space>;
}

export function Submissions() {
  const {message}=App.useApp();const [rows,setRows]=useState<Row[]>([]),[error,setError]=useState<string>(),[detail,setDetail]=useState<Row>();
  const load=useCallback(async()=>{try{setRows((await get('/submission-batches')).batches);setError(undefined);}catch(reason){setError((reason as Error).message);}},[]);
  useEffect(()=>{void load();},[load]);
  const inspect=async(id:string)=>{try{setDetail(await get(`/submission-batches/${id}`));}catch(error){void message.error((error as Error).message);}};
  return <Space direction="vertical" className="full-width"><Title level={2}>Submissions</Title>{error?<Alert type="error" message={error}/>:null}<List dataSource={rows} renderItem={batch=><List.Item actions={[
    <Button key="inspect" icon={<Eye size={16}/>} onClick={()=>void inspect(batch.id)}>Inspect receipts</Button>,
    ...(batch.submitted<batch.total?[<Button key="retry" icon={<RefreshCw size={16}/>} onClick={()=>void post(`/submission-batches/${batch.id}/retry`,{}).then(async()=>{await load();if(detail?.batch?.id===batch.id)await inspect(batch.id);}).catch(error=>message.error(error.message))}>Retry unfinished proposals</Button>]:[])
  ]}><List.Item.Meta title={batch.filename} description={`${batch.submitted}/${batch.total} RockDB receipts · ${new Date(batch.created_at).toLocaleString()}`}/></List.Item>}/>
    {detail?<Card title="Sealed submission history" extra={<Button onClick={()=>setDetail(undefined)}>Close</Button>}><Space direction="vertical" className="full-width">
      <Text copyable>Document Final Stamp: {detail.batch.document_stamp_id}</Text><Text>Submitting Platform identity: {detail.batch.submitting_user_id}</Text>
      <List dataSource={detail.attempts} renderItem={(attempt:Row)=><List.Item><Space direction="vertical"><Space><Tag color={attempt.state==='succeeded'?'green':'orange'}>{attempt.state}</Tag><Text>{attempt.member_kind} · {attempt.member_id}</Text></Space>
        {attempt.receipt?<><Text copyable>RockDB proposal: {attempt.receipt.centralProposalId}</Text><Text>{attempt.receipt.centralState}</Text><Text copyable>{attempt.receipt.envelopeSha256}</Text></>:<Text>{attempt.error_code}</Text>}
      </Space></List.Item>}/>
    </Space></Card>:null}
  </Space>;
}
