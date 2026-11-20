import {Alert,Button,Checkbox,Collapse,Drawer,Empty,Input,List,Modal,Pagination,Select,Space,Spin,Tabs,Tag,Typography} from 'antd';
import {Check,CornerUpLeft,Pencil,RefreshCw} from 'lucide-react';
import {useCallback,useEffect,useMemo,useState} from 'react';
import type {ClimbProposalDetail,ClimbProposalList,ClimbProposalOpenFact,ClimbProposalRecord} from '@topomare/rockingest-core';
import {ApiError,ingestApi,type WorkspaceAccess} from './api.js';
import {t} from './i18n.js';
import {fieldLabel,valueText} from './factReviewPresentation.js';
import {FactValueEditor} from './FactValueEditor.js';

/*
 * Human review of climb import proposals (user decision 2026-11-19). A person reviews one climb as
 * Rockingest would import it: its rock, sector, area and region, photo and line, approach and confirmed
 * omissions. Raw Facts appear only as the evidence behind it. Approving a sector approves its listed
 * proposals together; each approval is signed by Platform for exactly what was shown.
 */
const {Text,Title,Paragraph}=Typography;
type State='awaiting_review'|'approved'|'sent_back';
const PAGE=50;
const KIND_ORDER=['REGION','AREA','SECTOR','BOULDER','CLIFF','PARKING','APPROACH','PATH_SEGMENT'];
const kinds={REGION:'Region',AREA:'Area',SECTOR:'Sector',BOULDER:'Boulder',CLIFF:'Cliff',PARKING:'Parking',APPROACH:'Approach',
  PATH_SEGMENT:'Approach path',PROBLEM:'Boulder problem',ROUTE:'Route',PITCH:'Pitch'};
const kindLabel=(kind:string|null|undefined)=>kind&&kind in kinds?t(kinds[kind as keyof typeof kinds]):kind??t('Record');
const errorText=(error:unknown)=>error instanceof ApiError&&error.code==='proposal_changed'?
  t('This proposal changed since it was shown. It has been reloaded; review it again.'):
  error instanceof Error?error.message:t('The request could not be completed.');
const SHOWN_FIELDS=['name','grade','description','information','spatial','establishment','characteristics','sourceAccess','approachClassification'];

function gradeText(grade:unknown){
  if(grade&&typeof grade==='object'&&'value' in grade)return `${String((grade as {value:unknown}).value)}${'system' in grade?` (${String((grade as {system:unknown}).system)})`:''}`;
  return grade==null?'':valueText(grade);
}

function fieldText(field:string,value:unknown){
  if(field==='grade')return gradeText(value);
  if(field==='spatial'&&value&&typeof value==='object'){
    const spatial=value as {point?:{coordinates?:number[]}|null;precision?:string;horizontalUncertaintyMetres?:number|null};
    const point=spatial.point?.coordinates;
    return point?`${point[1]?.toFixed(5)}, ${point[0]?.toFixed(5)}${spatial.precision?` · ${spatial.precision.toLowerCase()}`:''}${spatial.horizontalUncertaintyMetres?` · ±${spatial.horizontalUncertaintyMetres} m`:''}`:t('No position');
  }
  return valueText(value);
}

/** Alternatives the guide prints for one reading, to choose from. */
function alternatives(value:unknown):unknown[]{
  if(!value||typeof value!=='object'||(value as {type?:unknown}).type!=='source_alternatives')return [];
  const reading=value as {value?:unknown;alternatives?:unknown[]};
  return [reading.value,...(reading.alternatives??[])].filter((item,index,all)=>item!=null&&all.findIndex(other=>JSON.stringify(other)===JSON.stringify(item))===index);
}

/** One photograph with every line drawn on it, as the proposal would deliver them. */
function ProposalPhoto({proposalId,media,drawings}:{proposalId:string;media:{assetId:string;attribution?:string};drawings:{photoId:string;label?:string;points:{x:number;y:number}[]}[]}){
  const lines=drawings.filter(drawing=>drawing.photoId===media.assetId&&drawing.points.length>1);
  return <figure className="proposal-photo">
    <div className="proposal-photo-frame">
      <img src={ingestApi.climbProposalMediaUrl(proposalId,media.assetId)} alt={media.attribution??t('Climb photograph')} loading="lazy"/>
      {lines.length?<svg viewBox="0 0 1 1" preserveAspectRatio="none" aria-label={t('Drawn lines')}>
        {lines.map((line,index)=><polyline key={index} points={line.points.map(p=>`${p.x},${p.y}`).join(' ')} vectorEffect="non-scaling-stroke"/>)}
      </svg>:null}
    </div>
    {media.attribution?<figcaption><Text type="secondary">{media.attribution}</Text></figcaption>:null}
  </figure>;
}

function RecordCard({record,summary,proposalId,drawings}:{record:ClimbProposalRecord;summary:ClimbProposalDetail['proposal']['records'][number]|undefined;
    proposalId:string;drawings:{photoId:string;label?:string;points:{x:number;y:number}[]}[]}){
  const fields=record.fields as Record<string,unknown>;
  const media=(Array.isArray(fields.media)?fields.media:[]) as {assetId:string;kind?:string;attribution?:string;provider?:string}[];
  const photos=media.filter(item=>item.kind==='PHOTO'&&item.assetId);
  return <section className={`proposal-record${summary?.unreviewed?' proposal-record-unreviewed':''}`} aria-label={`${kindLabel(String(fields.kind))} ${String(fields.name??'')}`}>
    <Space wrap><Tag>{kindLabel(String(fields.kind))}</Tag><Text strong>{String(fields.name??'')||t('Unnamed')}</Text>
      {summary?.reference?<Tag color="green">{t('Already imported, unchanged')}</Tag>:summary?.unreviewed?<Tag color="gold">{t('Needs your review')}</Tag>:
        summary?<Tag color="blue">{t('Reviewed')}</Tag>:null}</Space>
    <dl className="proposal-fields">{SHOWN_FIELDS.filter(field=>fields[field]!=null&&fields[field]!==''&&!(Array.isArray(fields[field])&&!(fields[field] as unknown[]).length)).map(field=><div key={field}>
      <dt>{t(fieldLabel(field))}</dt><dd>{fieldText(field,fields[field])}</dd></div>)}</dl>
    {photos.length?<div className="proposal-photos">{photos.map(photo=><ProposalPhoto key={photo.assetId} proposalId={proposalId} media={photo} drawings={drawings}/>)}</div>:null}
  </section>;
}

function OpenReading({fact,canEdit,busy,onEdit}:{fact:ClimbProposalOpenFact;canEdit:boolean;busy:boolean;onEdit:(value:unknown,note:string)=>Promise<void>}){
  const [draft,setDraft]=useState<unknown>();
  const [note,setNote]=useState('');
  const choices=alternatives(fact.value);
  return <List.Item><Space direction="vertical" className="full-width">
    <Space wrap><Text strong>{t(fieldLabel(fact.field))}</Text>{fact.doubtful?<Tag color="gold">{t('Needs a decision')}</Tag>:<Tag>{t('Not yet approved')}</Tag>}
      {fact.uncertain?<Tag>{t('Uncertain reading')}</Tag>:null}</Space>
    <Text>{fieldText(fact.field,fact.value)}</Text>
    {fact.verificationNote?<Text type="secondary">{fact.verificationNote}</Text>:null}
    {canEdit&&choices.length>1?<Space wrap><Text type="secondary">{t('The guide prints more than one reading. Choose one:')}</Text>
      {choices.map((choice,index)=><Button key={index} size="small" disabled={busy} onClick={()=>void onEdit(choice,t('Chosen from the readings the guide prints'))}>{valueText(choice)}</Button>)}</Space>:null}
    {canEdit&&draft===undefined?<Button size="small" icon={<Pencil size={14}/>} disabled={busy} onClick={()=>setDraft(structuredClone(fact.value))}>{t('Edit value')}</Button>:null}
    {draft!==undefined?<Space direction="vertical" className="full-width proposal-edit">
      <FactValueEditor label={t(fieldLabel(fact.field))} value={draft} onChange={setDraft}/>
      <Input aria-label={t('Where the guide says this (optional)')} placeholder={t('Where the guide says this (optional)')} value={note} maxLength={2000} onChange={event=>setNote(event.target.value)}/>
      <Space><Button type="primary" size="small" loading={busy} onClick={()=>void onEdit(draft,note).then(()=>setDraft(undefined))}>{t('Save edit')}</Button>
        <Button size="small" disabled={busy} onClick={()=>setDraft(undefined)}>{t('Cancel')}</Button></Space>
      <Text type="secondary">{t('Saving rebuilds this climb with your value. You then approve the updated proposal.')}</Text>
    </Space>:null}
  </Space></List.Item>;
}

function ProposalDetailView({sourceId,proposalId,access,onDecided}:{sourceId:string;proposalId:string;access:WorkspaceAccess;onDecided:()=>void}){
  const [detail,setDetail]=useState<ClimbProposalDetail>();
  const [error,setError]=useState<string>();
  const [busy,setBusy]=useState(false);
  const [sendBack,setSendBack]=useState<string>();
  const [rebuilding,setRebuilding]=useState(false);
  const load=useCallback(async()=>{try{setDetail(await ingestApi.climbProposal(proposalId));setError(undefined);}catch(reason){setError(errorText(reason));}},[proposalId]);
  useEffect(()=>{void load();},[load]);
  if(error&&!detail)return <Alert type="error" message={error}/>;
  if(!detail)return <Spin/>;
  const proposal=detail.proposal;
  const records=detail.records??[];
  const summaries=new Map(proposal.records.map(record=>[record.id,record]));
  const climb=records[0];
  const climbDetails=(climb?.fields.climb??{}) as {drawings?:{photoId:string;label?:string;points:{x:number;y:number}[]}[]};
  const drawings=climbDetails.drawings??[];
  const context=[...records.slice(1)].sort((a,b)=>KIND_ORDER.indexOf(String(a.fields.kind))-KIND_ORDER.indexOf(String(b.fields.kind)));
  const awaiting=proposal.state==='awaiting_review';
  const canDecide=access.review&&access.submit&&awaiting&&!rebuilding;
  const decide=async(decision:'approved'|'sent_back',prompt?:string)=>{setBusy(true);
    try{await ingestApi.decideClimbProposals(sourceId,{requestId:crypto.randomUUID(),runId:proposal.runId,decision,
        proposals:[{proposalId:proposal.id,reviewSha256:proposal.reviewSha256}],...(prompt?{feedback:{prompt}}:{})});
      setSendBack(undefined);onDecided();}
    catch(reason){setError(errorText(reason));await load();}finally{setBusy(false);}};
  const edit=async(fact:ClimbProposalOpenFact,value:unknown,note:string)=>{setBusy(true);
    try{const result=await ingestApi.editClimbProposal(sourceId,proposal.id,{requestId:crypto.randomUUID(),reviewSha256:proposal.reviewSha256,
        edits:[{factId:fact.factId,value,...(note.trim()?{note:note.trim()}:{})}]});
      if(result.state==='reassembling')setRebuilding(true);}
    catch(reason){setError(errorText(reason));await load();}finally{setBusy(false);}};
  return <Space direction="vertical" className="full-width proposal-detail">
    <div><Title level={3}>{proposal.climb.name||t('Unnamed climb')}</Title>
      <Space wrap><Tag>{kindLabel(proposal.climb.kind)}</Tag>{proposal.climb.grade?<Tag>{gradeText(proposal.climb.grade)}</Tag>:null}
        {proposal.sector.name?<Text type="secondary">{proposal.sector.name}</Text>:null}
        {proposal.update?<Tag color="purple">{t('Update to an imported climb (revision {0})',proposal.update.revision)}</Tag>:<Tag color="cyan">{t('New climb')}</Tag>}</Space></div>
    {error?<Alert type="error" message={error} closable onClose={()=>setError(undefined)}/>:null}
    {rebuilding?<Alert type="info" showIcon message={t('Rebuilding this climb with your edit')}
      description={t('The updated proposal appears in the list when it is ready. Nothing is imported until you approve it.')}/>:null}
    {proposal.returnedWith?.length?<Alert type="info" message={t('The correction you asked for has finished')} description={proposal.returnedWith.join(' ')}/>:null}
    {proposal.state==='sent_back'?<Alert type="warning" message={t('Sent back for correction')} description={proposal.sentBackWith}/>:null}
    {proposal.openFacts.length?<section aria-label={t('Readings that need you')}><Title level={4}>{t('Readings that need you')}</Title>
      <List dataSource={proposal.openFacts} renderItem={fact=><OpenReading fact={fact} canEdit={canDecide} busy={busy} onEdit={(value,note)=>edit(fact,value,note)}/>}/></section>:null}
    {climb?<RecordCard record={climb} summary={summaries.get(climb.id)} proposalId={proposal.id} drawings={drawings}/>:<Alert type="warning" message={t('This proposal was replaced. Open the list again.')}/>}
    {proposal.omissions.length?<section aria-label={t('Confirmed missing information')}><Title level={5}>{t('Confirmed missing information')}</Title>
      <ul>{(proposal.omissions as {element?:string;reason?:string}[]).map((omission,index)=><li key={index}><Text strong>{t(fieldLabel(String(omission.element??'')))}</Text>{omission.reason?<Text type="secondary"> · {omission.reason}</Text>:null}</li>)}</ul></section>:null}
    <section aria-label={t('Where this climb goes')}><Title level={5}>{t('Where this climb goes')}</Title>
      {context.map(record=><RecordCard key={record.id} record={record} summary={summaries.get(record.id)} proposalId={proposal.id} drawings={drawings}/>)}</section>
    {proposal.changes.length?<Collapse items={[{key:'changes',label:t('Changes to the imported records ({0})',proposal.changes.length),children:<List size="small" dataSource={proposal.changes}
      renderItem={change=><List.Item><Space direction="vertical"><Text strong>{t(fieldLabel(change.field))}</Text>
        <Text type="secondary">{t('Now: {0}',fieldText(change.field,change.before))}</Text><Text>{t('Proposed: {0}',fieldText(change.field,change.after))}</Text></Space></List.Item>}/>}]}/>:null}
    <Collapse items={[{key:'evidence',label:t('Source evidence ({0} facts)',detail.evidence.length),children:<List size="small" dataSource={detail.evidence}
      renderItem={item=><List.Item extra={item.imageUrl?<a href={item.imageUrl} target="_blank" rel="noreferrer">{t('Page {0}',item.pageNumber)}</a>:<Text type="secondary">{t('Page {0}',item.pageNumber)}</Text>}>
        <Space direction="vertical"><Space wrap><Text strong>{t(fieldLabel(item.field))}</Text>
          <Tag color={item.approval==='human'?'green':item.approval==='automatic'?'blue':'gold'}>{t(item.approval==='human'?'Approved by a person':item.approval==='automatic'?'Approved automatically':'Awaiting your approval')}</Tag>
          {item.reviewerEdit?<Tag color="purple">{t('Your edit')}</Tag>:null}</Space>
          <Text>{fieldText(item.field,item.value)}</Text>{item.pageTitle?<Text type="secondary">{item.pageTitle}</Text>:null}</Space></List.Item>}/>}]}/>
    {canDecide?<div className="proposal-actions">
      <Button icon={<CornerUpLeft size={16}/>} disabled={busy} onClick={()=>setSendBack('')}>{t('Send back')}</Button>
      <Button type="primary" icon={<Check size={16}/>} loading={busy} onClick={()=>void decide('approved')}>{t('Approve import')}</Button></div>:null}
    <Modal open={sendBack!==undefined} title={t('Send back for correction')} onCancel={()=>setSendBack(undefined)} confirmLoading={busy}
      okText={t('Send back')} okButtonProps={{disabled:!sendBack?.trim()}} onOk={()=>void decide('sent_back',sendBack?.trim())}>
      <Paragraph>{t('Say what is wrong and, if you can, where the guide shows it. Rockingest reads the source again and offers a corrected proposal.')}</Paragraph>
      <Input.TextArea aria-label={t('What needs correcting')} rows={5} maxLength={4000} value={sendBack} onChange={event=>setSendBack(event.target.value)}/>
    </Modal>
  </Space>;
}

/** Proposals of one source, by sector, with bulk approval of a sector's listed proposals. */
export function ProposalReview({sourceId,access,operationMode,onChanged}:{sourceId:string;access:WorkspaceAccess;operationMode?:string;onChanged?:()=>void}){
  const [state,setState]=useState<State>('awaiting_review');
  const [sector,setSector]=useState<string>();
  const [offset,setOffset]=useState(0);
  const [list,setList]=useState<ClimbProposalList>();
  const [error,setError]=useState<string>();
  const [busy,setBusy]=useState(false);
  const [selected,setSelected]=useState<Set<string>>(new Set());
  const [open,setOpen]=useState<string>();
  const load=useCallback(async()=>{try{setList(await ingestApi.climbProposals(sourceId,{state,sector,offset}));setError(undefined);}
    catch(reason){setError(errorText(reason));}},[sourceId,state,sector,offset]);
  useEffect(()=>{void load();},[load]);
  useEffect(()=>{setSelected(new Set());},[state,sector,offset]);
  const items=list?.items??[];
  const sectors=list?.sectors??[];
  const sectorKey=(id:string|null)=>id??'';
  const approve=async(ids:string[])=>{
    const chosen=items.filter(item=>ids.includes(item.id));
    // One request approves up to 50 proposals; a batch with too many readings is approved in halves.
    const send=async(batch:typeof chosen):Promise<void>=>{
      if(!batch.length)return;
      try{await ingestApi.decideClimbProposals(sourceId,{requestId:crypto.randomUUID(),runId:list!.runId,decision:'approved',
        proposals:batch.map(item=>({proposalId:item.id,reviewSha256:item.reviewSha256}))});}
      catch(reason){if(reason instanceof ApiError&&reason.code==='proposal_batch_too_large'&&batch.length>1){
        const half=Math.ceil(batch.length/2);await send(batch.slice(0,half));await send(batch.slice(half));return;}throw reason;}};
    setBusy(true);
    try{for(let start=0;start<chosen.length;start+=50)await send(chosen.slice(start,start+50));setSelected(new Set());onChanged?.();}
    catch(reason){setError(errorText(reason));}finally{setBusy(false);await load();}};
  const canDecide=access.review&&access.submit&&state==='awaiting_review';
  const sectorOptions=useMemo(()=>[{value:'__all__',label:t('All sectors')},...sectors.map(item=>({value:sectorKey(item.id),
    label:`${item.name??t('Sector not yet known')} · ${t('{0} awaiting',item.awaiting)}`}))],[sectors]);
  return <Space direction="vertical" className="full-width proposal-review">
    <Paragraph type="secondary">{operationMode==='review_all'?t('Every climb needs a person to approve it before it is imported.'):
      list?.mode==='source'?t('This source needs a person to approve every climb before it is imported.'):
      t('Clean climbs are imported automatically. These climbs have readings the checks could not settle.')}</Paragraph>
    <Tabs activeKey={state} onChange={key=>{setState(key as State);setOffset(0);}} items={[
      {key:'awaiting_review',label:t('Awaiting review')},{key:'approved',label:t('Approved')},{key:'sent_back',label:t('Sent back')}]}/>
    <Space wrap><Select aria-label={t('Sector')} className="proposal-sector-select" value={sector===undefined?'__all__':sector} options={sectorOptions}
      onChange={value=>{setSector(value==='__all__'?undefined:value);setOffset(0);}}/>
      <Button icon={<RefreshCw size={16}/>} onClick={()=>void load()}>{t('Refresh')}</Button>
      {canDecide&&items.length?<>
        <Checkbox checked={selected.size===items.length} indeterminate={selected.size>0&&selected.size<items.length}
          onChange={event=>setSelected(event.target.checked?new Set(items.map(item=>item.id)):new Set())}>{t(sector!==undefined?'Select all in this sector':'Select all listed')}</Checkbox>
        <Button type="primary" icon={<Check size={16}/>} loading={busy} disabled={!selected.size} onClick={()=>void approve([...selected])}>
          {t(selected.size===1?'Approve 1 climb':'Approve {0} climbs',selected.size)}</Button></>:null}</Space>
    {error?<Alert type="error" message={error} closable onClose={()=>setError(undefined)}/>:null}
    {!list?<Spin/>:items.length?<List dataSource={items} renderItem={item=><List.Item
        actions={[<Button key="open" onClick={()=>setOpen(item.id)}>{t('Review')}</Button>]}>
      <Space align="start">{canDecide?<Checkbox aria-label={t('Select {0}',item.climb.name??t('Unnamed climb'))} checked={selected.has(item.id)}
          onChange={event=>setSelected(current=>{const next=new Set(current);if(event.target.checked)next.add(item.id);else next.delete(item.id);return next;})}/>:null}
        <Space direction="vertical" size={2}><Text strong>{item.climb.name||t('Unnamed climb')}</Text>
          <Space wrap size={4}>{item.climb.grade?<Tag>{gradeText(item.climb.grade)}</Tag>:null}{item.sectorName?<Text type="secondary">{item.sectorName}</Text>:null}
            {item.openFacts?<Tag color="gold">{t(item.openFacts===1?'1 reading needs you':'{0} readings need you',item.openFacts)}</Tag>:null}
            {item.unreviewedRecords?<Tag color="gold">{t(item.unreviewedRecords===1?'1 record to review':'{0} records to review',item.unreviewedRecords)}</Tag>:null}
            {item.update?<Tag color="purple">{t('Update')}</Tag>:null}</Space></Space></Space></List.Item>}/>:
      <Empty description={state==='awaiting_review'?<Space direction="vertical" size={2}><Text>{t('No climbs are waiting for your review.')}</Text>
        <Text type="secondary">{t('A climb appears here once Rockingest has assembled it. Climbs still being prepared are listed under RockSuite climb imports.')}</Text></Space>:t('Nothing here yet.')}/>}
    {list&&list.total>PAGE?<Pagination current={offset/PAGE+1} pageSize={PAGE} total={list.total} showSizeChanger={false} onChange={page=>setOffset((page-1)*PAGE)}/>:null}
    <Drawer open={Boolean(open)} onClose={()=>setOpen(undefined)} width="min(880px,100vw)" destroyOnClose title={t('Climb import proposal')}>
      {open?<ProposalDetailView sourceId={sourceId} proposalId={open} access={access} onDecided={()=>{setOpen(undefined);onChanged?.();void load();}}/>:null}
    </Drawer>
  </Space>;
}
