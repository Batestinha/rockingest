import {Alert,Button,Input,Modal,Popover,Typography} from 'antd';
import {ArrowDown,ArrowUp,BookOpen} from 'lucide-react';
import {useState} from 'react';
import type {SourceBook,SourceGroupDecisionInput,SourceGroupDecisionResult} from '@topomare/rockingest-core';
import {ApiError,ingestApi} from './api.js';
import {t} from './i18n.js';

const {Text,Paragraph}=Typography;
// Parts of one guidebook are found from its content or set by a person; packaging never decides it (the user uploads
// one book as several PDFs, one book split inside a zip, and many books by one author in one zip, 2026-11-21).
export type GroupableSource={sourceId:string;displayName:string;book?:SourceBook|null|undefined};

const decidedBy={detection:'Found by Rockingest from the guidebook’s content',person:'Set by a person'} as const;
const errors={source_not_found:'A chosen source is no longer available. Refresh the list and choose again.',
  too_few_sources:'Choose at least two sources for one guidebook.',
  order_mismatch:'The part order does not match the chosen sources. Choose them again.',
  request_conflict:'This change was already sent with other choices. Try again.',
  invalid_workspace_request:'The grouping was not accepted. Choose the sources again.'} as const;
export function groupingError(error:unknown){
  if(error instanceof ApiError&&error.code in errors)return t(errors[error.code as keyof typeof errors]);
  return error instanceof Error?error.message:t('The request could not be completed.');
}

/** "Part 2 of 16 · Sintra Boulder Guide · Malveira", or null when the source is in no guidebook of several parts. */
export function bookLabel(book:SourceBook|null|undefined){
  if(!book||book.parts.length<2)return null;
  const area=book.parts.find(part=>part.part===book.part)?.area;
  return t('Part {0} of {1} · {2}',book.part,book.parts.length,book.title)+(area?` · ${area}`:'');
}

/** The row after a decision: in the group it is now a part of, out of a group it left, or as it was. */
export function withGrouping<T extends GroupableSource>(row:T,result:SourceGroupDecisionResult):T{
  for(const group of result.groups){
    const part=group.parts.find(item=>item.sourceId===row.sourceId);
    if(part)return {...row,book:{...group,part:part.part}};
  }
  if(result.separated.includes(row.sourceId)||result.groups.some(group=>group.groupId===row.book?.groupId))return {...row,book:null};
  return row;
}

/** The order the dialog starts with: parts already in one guidebook by their part, then the rest by name. */
export function initialOrder(sources:readonly GroupableSource[]){
  const groups=[...new Set(sources.map(source=>source.book?.groupId).filter(Boolean))];
  const rank=(source:GroupableSource):[number,number]=>source.book?[groups.indexOf(source.book.groupId),source.book.part]:[groups.length,0];
  return [...sources].sort((a,b)=>{const [ga,pa]=rank(a),[gb,pb]=rank(b);
    return ga!==gb?ga-gb:pa!==pb?pa-pb:a.displayName.localeCompare(b.displayName,undefined,{numeric:true,sensitivity:'base'});});
}

export function BookTag({book,sourceId,names,onOpen}:{book:SourceBook|null|undefined;sourceId:string;names:ReadonlyMap<string,string>;onOpen:(id:string)=>void}){
  const label=bookLabel(book);
  if(!book||!label)return null;
  const parts=<ol className="source-book-parts">{book.parts.map(part=>{
    const name=names.get(part.sourceId)??part.area??t('Part {0}',part.part);
    return <li key={part.sourceId}>{part.sourceId===sourceId?<Text strong>{name}</Text>:
      <Button type="link" size="small" className="source-book-part" onClick={()=>onOpen(part.sourceId)}>{name}</Button>}</li>;})}</ol>;
  return <Popover trigger="click" title={book.title} content={<div className="source-book-popover">{parts}
    <Text type="secondary">{t(decidedBy[book.decidedBy])}</Text></div>}>
    <Button size="small" className="source-book-tag" icon={<BookOpen size={13} aria-hidden="true"/>}>{label}</Button>
  </Popover>;
}

function OneGuidebook({sources,onClose,onDecided}:{sources:readonly GroupableSource[];onClose:()=>void;onDecided:(result:SourceGroupDecisionResult)=>void}){
  const [order,setOrder]=useState(()=>initialOrder(sources));
  const [title,setTitle]=useState(()=>sources.find(source=>source.book)?.book?.title??'');
  // A changed choice is a new request: the engine refuses a repeated requestId with a different body.
  const [requestId,setRequestId]=useState(()=>crypto.randomUUID());
  const [busy,setBusy]=useState(false),[error,setError]=useState<string>();
  const move=(index:number,by:number)=>{setRequestId(crypto.randomUUID());setOrder(current=>{const next=[...current];
    const [item]=next.splice(index,1);next.splice(index+by,0,item!);return next;});};
  const submit=async()=>{setBusy(true);setError(undefined);
    const input:SourceGroupDecisionInput={requestId,sourceIds:order.map(source=>source.sourceId),decision:'one_guidebook',
      order:order.map(source=>source.sourceId),...(title.trim()?{title:title.trim()}:{})};
    try{onDecided(await ingestApi.decideSourceGroups(input));}catch(reason){setError(groupingError(reason));}finally{setBusy(false);}};
  return <Modal open title={t('Parts of one guidebook')} onCancel={onClose} onOk={()=>void submit()} okText={t('Group as one guidebook')}
    cancelText={t('Cancel')} confirmLoading={busy}>
    <Paragraph>{t('Rockingest reads these sources together as one guidebook, in this order.')}</Paragraph>
    <label className="source-group-title"><Text strong>{t('Guidebook title (optional)')}</Text>
      <Input value={title} maxLength={200} onChange={event=>{setTitle(event.target.value);setRequestId(crypto.randomUUID());}}/></label>
    <ol className="source-group-order" aria-label={t('Part order')}>{order.map((source,index)=><li key={source.sourceId}>
      <Text className="source-group-order-name">{t('Part {0}',index+1)} · {source.displayName}</Text>
      <Button size="small" type="text" icon={<ArrowUp size={15}/>} disabled={index===0} aria-label={t('Move {0} up',source.displayName)} onClick={()=>move(index,-1)}/>
      <Button size="small" type="text" icon={<ArrowDown size={15}/>} disabled={index===order.length-1} aria-label={t('Move {0} down',source.displayName)} onClick={()=>move(index,1)}/>
    </li>)}</ol>
    {error?<Alert type="error" showIcon message={error}/>:null}
  </Modal>;
}

function Separate({sources,onClose,onDecided}:{sources:readonly GroupableSource[];onClose:()=>void;onDecided:(result:SourceGroupDecisionResult)=>void}){
  const [requestId]=useState(()=>crypto.randomUUID());
  const [busy,setBusy]=useState(false),[error,setError]=useState<string>();
  const submit=async()=>{setBusy(true);setError(undefined);
    try{onDecided(await ingestApi.decideSourceGroups({requestId,sourceIds:sources.map(source=>source.sourceId),decision:'separate'}));}
    catch(reason){setError(groupingError(reason));}finally{setBusy(false);}};
  return <Modal open title={t('Keep these as separate guidebooks?')} onCancel={onClose} onOk={()=>void submit()} okText={t('Keep separate')}
    cancelText={t('Cancel')} confirmLoading={busy}>
    <Paragraph>{t('Rockingest will not put these sources in one guidebook again from their content. You can still group them yourself.')}</Paragraph>
    <ul className="source-group-order">{sources.map(source=><li key={source.sourceId}><Text>{source.displayName}</Text></li>)}</ul>
    {error?<Alert type="error" showIcon message={error}/>:null}
  </Modal>;
}

/** The chosen sources and what a person can decide about them. */
export function SourceGroupBar({sources,onClear,onDecided}:{sources:readonly GroupableSource[];onClear:()=>void;onDecided:(result:SourceGroupDecisionResult)=>void}){
  const [dialog,setDialog]=useState<'one'|'separate'>();
  const decided=(result:SourceGroupDecisionResult)=>{setDialog(undefined);onDecided(result);};
  return <div className="source-group-bar" role="region" aria-label={t('Chosen sources')}>
    <Text strong>{t(sources.length===1?'1 source chosen':'{0} sources chosen',sources.length)}</Text>
    <Button disabled={sources.length<2} onClick={()=>setDialog('one')}>{t('Parts of one guidebook')}</Button>
    <Button onClick={()=>setDialog('separate')}>{t('Separate guidebooks')}</Button>
    <Button type="text" onClick={onClear}>{t('Clear choice')}</Button>
    {dialog==='one'?<OneGuidebook sources={sources} onClose={()=>setDialog(undefined)} onDecided={decided}/>:null}
    {dialog==='separate'?<Separate sources={sources} onClose={()=>setDialog(undefined)} onDecided={decided}/>:null}
  </div>;
}
