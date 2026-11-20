import {Button,Checkbox,Tag,Typography} from 'antd';
import {ChevronDown,ChevronUp} from 'lucide-react';
import type {FactWorkspace,ReviewFact,SourceFactSubject} from '@topomare/rockingest-core';
import {memo,useMemo,useRef,useState} from 'react';
import {fieldLabel,factFieldLabel,isBookkeeping,printedOrder,rowFields,subjectTitle,valueText,narrativeField} from './factReviewPresentation.js';
import {t} from './i18n.js';
import {rowIdentity,secondaryFacts} from './reviewCounts.js';
import {isSpatial,SpatialFact} from './SpatialFact.js';

type Props={workspace:FactWorkspace;subjects:SourceFactSubject[];selected:React.Key[];activeRow?:string|undefined;activeFact?:string|undefined;
  busy:boolean;canReview:boolean;reviewable:(fact:ReviewFact)=>boolean;onSelect:(keys:string[],checked:boolean)=>void;
  onFocus:(subject:SourceFactSubject,fact?:ReviewFact)=>void;onEdit:(subject:SourceFactSubject,fact:ReviewFact)=>void;
  canSubmit?:boolean;onReject?:((subject:SourceFactSubject,fact:ReviewFact)=>void)|undefined;
  onReference?:((subjectKey:string)=>void)|undefined;
  onApprovePlace?:((subjects:SourceFactSubject[])=>void)|undefined;
  expanded:Set<string>;onExpand:(key:string)=>void;detail?:boolean;
  // Proposal review on: facts are the evidence behind climb proposals, shown without review prompts.
  evidenceOnly?:boolean};

// The disciplines of rockdb-reviewed ClimbingDisciplineFactV1, named as a climber says them.
const DISCIPLINES={bouldering:'Bouldering',sport:'Sport climbing',trad:'Traditional climbing',multipitch:'Multi-pitch',ice:'Ice climbing',mixed:'Mixed climbing'};

function FactText({fact,workspace,onReference}:{fact:ReviewFact;workspace:FactWorkspace;onReference?:((key:string)=>void)|undefined}){
  const [expanded,setExpanded]=useState(false),text=valueText(fact.value);
  const record=fact.value&&typeof fact.value==='object'&&!Array.isArray(fact.value)?fact.value as Record<string,unknown>:undefined;
  if(isSpatial(fact.value))return <SpatialFact value={fact.value}/>;
  // {disciplines:['bouldering']} read as "Disciplines bouldering"; a reader wants the discipline itself.
  const disciplines=fact.field==='climbing_discipline'?record?.disciplines:undefined;
  if(Array.isArray(disciplines)&&disciplines.length&&disciplines.every(item=>typeof item==='string'&&Object.hasOwn(DISCIPLINES,item)))
    return <div className="fact-readable-value">{(disciplines as (keyof typeof DISCIPLINES)[]).map(item=>t(DISCIPLINES[item])).join(', ')}</div>;
  if(record?.contract==='source.subject-relation.v1'){
    const linked=workspace.subjects.find(subject=>subject.sourceSubjectId===record.targetSourceSubjectId);
    return linked?<Button type="link" onClick={event=>{event.stopPropagation();onReference?.(linked.key);}}>{subjectTitle(linked)}</Button>:<Typography.Text>{t('Related source subject')}</Typography.Text>;
  }
  if(record?.type==='topo_feature')return <div className="fact-readable-value">
    {record.kind==='topo_reference'?<Tag style={{whiteSpace:'normal',maxWidth:'100%'}}>{t('Reference image · detailed lines not mapped')}</Tag>:null}<p>{text}</p>
    <div className="topo-subject-links" role="group" aria-label={t('Linked subjects')}>{(Array.isArray(record.subjectKeys)?record.subjectKeys:[]).map(key=>{
      const linked=workspace.subjects.find(subject=>subject.key===key);return linked?<Button key={String(key)} type="link" size="small"
        onClick={event=>{event.stopPropagation();onReference?.(String(key));}}>{subjectTitle(linked)}</Button>:null;
    })}</div><Typography.Text type="secondary">{t(record.kind==='topo_reference'?'Select to open the original topo diagram.':'Select to inspect the marking on the source image.')}</Typography.Text></div>;
  if(record?.type==='source_alternatives')return <div className="fact-readable-value"><Tag color="orange">{t('Source uncertainty')}</Tag>
    {Array.isArray(record.alternatives)&&record.alternatives.length?<ul>{record.alternatives.map((item,index)=><li key={index}>{valueText((item as {value:unknown}).value)}</li>)}</ul>:null}
    <p>{typeof record.explanation==='string'?record.explanation:text}</p></div>;
  const long=text.length>180||text.split('\n').length>3;
  return <div className="fact-readable-value">
    <div className={long&&!expanded?'fact-preview':''}>{fact.value!==null&&typeof fact.value==='object'&&!Array.isArray(fact.value)&&!('subjectKey' in fact.value)?
      <dl>{Object.entries(fact.value as Record<string,unknown>).map(([key,value])=><div key={key}><dt>{fieldLabel(key)}</dt><dd>{valueText(value)}</dd></div>)}</dl>:
      Array.isArray(fact.value)?<ul>{fact.value.map((value,index)=><li key={index}>{valueText(value)}</li>)}</ul>:
      fact.field==='climb_reference'&&onReference&&fact.value!==null&&typeof fact.value==='object'&&'subjectKey' in fact.value?
        <Button type="link" onClick={event=>{event.stopPropagation();onReference(String((fact.value as {subjectKey:unknown}).subjectKey));}}>{text}</Button>:text}</div>
    {long?<Button type="link" size="small" aria-expanded={expanded} onClick={event=>{event.stopPropagation();setExpanded(!expanded);}}>{t(expanded?'Show less':'Read more')}</Button>:null}
  </div>;
}

type TreeProps=Props&{root:SourceFactSubject;childrenByParent:Map<string,SourceFactSubject[]>;selectedSet:Set<string>;signature:string};
// One top-level subject and its nested entries. It re-renders only when its own
// signature changes, so a source page with hundreds of subjects stays responsive.
const RowTree=memo(function RowTree(props:TreeProps){
  const {workspace,busy,canReview,reviewable,onSelect,onFocus,onEdit,onApprovePlace,onReject,expanded,onExpand,childrenByParent,selectedSet}=props;
  const selected={includes:(key:React.Key)=>selectedSet.has(String(key))};
  const canSubmit=props.canSubmit??true;
  const renderFact=(subject:SourceFactSubject,fact:ReviewFact)=>{
    const delivery=fact.delivery??fact.deliverySummary;
    // Revision 1 with the source's usual visibility says nothing; show only what differs.
    const notableDelivery=delivery&&(delivery.revision>1||(workspace.factVisibility&&delivery.visibility!==workspace.factVisibility))?delivery:undefined;
    const label=t(factFieldLabel(fact)),title=subjectTitle(subject);
    return <div key={fact.key} data-fact-key={fact.key} data-field={fact.field} className={`adaptive-fact ${props.activeFact===fact.key?'active':''} ${narrativeField(fact.field)?'narrative-fact':''} ${isSpatial(fact.value)?'spatial-fact-card':''}`}>
      <div className="adaptive-fact-label">
        {/* Only a reviewer selects facts: read-only evidence (proposal review, automatic mode) shows none. */}
        {canReview?<Checkbox aria-label={t('Select {0} for {1}',label,title)} checked={selected.includes(fact.key)} disabled={busy||!reviewable(fact)}
          onChange={event=>onSelect([fact.key],event.target.checked)}/>:null}
        <Button type="text" className="fact-evidence-link" aria-label={t('Show evidence for {0}',`${label} · ${title}`)} onClick={()=>onFocus(subject,fact)}>{label}</Button>
      </div>
      <div onClick={event=>{event.stopPropagation();if(!(event.target as HTMLElement).closest('button,a'))onFocus(subject,fact);}}><FactText fact={fact} workspace={workspace} onReference={props.onReference}/></div>
      <div className="fact-state">
        {notableDelivery?<Tag title={t('Visibility after approval')}>{t(fieldLabel(notableDelivery.visibility.toLowerCase()))} · {t('Revision {0}',notableDelivery.revision)}</Tag>:null}
        {fact.removed?<Tag color="orange">{t('Removed')}</Tag>:null}
        {fact.automatic?<Tag title={t('Passed every automatic check, so it was published without review.')}>{t('Published automatically')}</Tag>:null}
        {!subject.facts.every(f=>f.decision==='approved')&&(fact.decision!=='pending'||!fact.ready)?<Tag color={fact.decision==='approved'?'green':fact.decision==='corrected'?'blue':fact.decision==='rejected'||props.evidenceOnly?'default':'gold'}>
          {t(!fact.ready?'Verifying':fact.decision==='approved'?'Approved':fact.decision==='rejected'?'Rejected':props.evidenceOnly?'Not yet approved':fact.decision==='corrected'?'Correction to review':'Needs review')}</Tag>:null}
        {canReview&&reviewable(fact)&&!fact.removed?<span className="fact-actions">
          {onReject?<Button type="text" size="small" disabled={busy} aria-label={t('Reject {0}',`${label} · ${title}`)} onClick={()=>onReject(subject,fact)}>{t('Reject')}</Button>:null}
          <Button type="text" size="small" disabled={busy} aria-label={t('Edit {0}',`${label} · ${title}`)} onClick={()=>onEdit(subject,fact)}>{t('Edit')}</Button></span>:null}
        {fact.approval?<details className="fact-approval"><summary>{t('Approval history')}</summary><a href={`?view=source&source=${workspace.sourceId}&document=${fact.approval.documentId}`}>{t('Original approval source version')}</a></details>:null}
      </div>
      {fact.repeatedFactKeys?.length?<details className="fact-repeats"><summary>{t(fact.repeatedFactKeys.length===1?
        'Also extracted from 1 other place. Your decision covers both.':'Also extracted from {0} other places. Your decision covers all of them.',fact.repeatedFactKeys.length)}</summary>
        {fact.repeatedPageIds?.length?<Typography.Text type="secondary">{t('Pages: {0}',fact.repeatedPageIds.map(id=>{const page=workspace.pages.find(item=>item.id===id);
          const title=workspace.guidebook?.document?.pages.find(item=>item.id===id)?.title;return `${page?.reviewOrder??page?.pageNumber??'?'}${title?` (${title})`:''}`;}).join(', '))}</Typography.Text>:null}</details>:null}
      {Object.hasOwn(fact,'previousValue')?<Typography.Text type="secondary">{t('Previously:')} {valueText(fact.previousValue)}</Typography.Text>:null}
      {fact.verificationNote?<Typography.Paragraph className="fact-verification-note"><strong>{t('Automatic check:')}</strong> {t(fact.verificationNote)}</Typography.Paragraph>:null}
      {fact.alternatives?.length?<details><summary>{t('Other source versions')}</summary>{fact.alternatives.map((variant,index)=><div key={index}>
        <Tag>{workspace.pages.find(p=>p.id===variant.citation.pageId)?.language?.toUpperCase()} · {t('Page {0}',variant.citation.pageNumber)}</Tag>
        <Typography.Paragraph style={{whiteSpace:'pre-wrap'}}>{valueText(variant.value)}</Typography.Paragraph></div>)}</details>:null}
    </div>;
  };
  const renderSubject=(subject:SourceFactSubject,ancestors=new Set<string>()):React.ReactNode=>{
    if(ancestors.has(subject.key))return null;
    const children=childrenByParent.get(subject.key)??[];
    const title=subjectTitle(subject),fields=rowFields(subject),keys=subject.facts.filter(reviewable).map(f=>f.key),checked=keys.filter(key=>selected.includes(key)).length;
    const open=props.detail||expanded.has(subject.key),pending=subject.facts.filter(f=>f.ready&&['pending','corrected'].includes(f.decision)&&!isBookkeeping(f)).length;
    // One approval covers the place, and a boulder's problems with it. A sector or area
    // only covers its own facts: its problems are many, and the page approves those.
    const covered=subject.kind==='boulder'?[subject,...children]:[subject],approvable=covered.reduce((total,item)=>total+item.facts.filter(reviewable).length,0);
    const identity=rowIdentity(subject),secondary=secondaryFacts(subject);
    // A parent place with no facts on this page is context: a plain heading, not a numbered row.
    if(!subject.facts.length)return <div key={subject.key} role="listitem" className="adaptive-fact-row context-only" data-subject-key={subject.key} data-parent-key={subject.parentKey??undefined} data-row-number={subject.rowNumber}>
      <div className="adaptive-row-heading"><span className="context-heading"><Typography.Text type="secondary">{t(fieldLabel(subject.kind))}</Typography.Text> <strong>{title}</strong></span></div>
      {children.length?<div className="adaptive-fact-children" role="list" aria-label={t('Entries in {0}',title)}>
        {children.map(child=>renderSubject(child,new Set([...ancestors,subject.key])))}</div>:null}
    </div>;
    return <div key={subject.key} role="listitem" className={`adaptive-fact-row ${!subject.facts.length?'context-only':''} ${props.activeRow===subject.key?'active-row':''}`} data-subject-key={subject.key} data-parent-key={subject.parentKey??undefined} data-row-number={subject.rowNumber} onClick={event=>{if((event.target as HTMLElement).closest('.adaptive-fact-row')===event.currentTarget&&!(event.target as HTMLElement).closest('button,a,input,label,summary,[role="button"]'))onFocus(subject);}}>
      <div className="adaptive-row-heading">
        {canReview?<Checkbox aria-label={t('Select facts for {0}',title)} checked={keys.length>0&&checked===keys.length} indeterminate={checked>0&&checked<keys.length} disabled={busy||!keys.length}
          onChange={event=>onSelect(keys,event.target.checked)}/>:null}
        <Button type="text" className="adaptive-row-title" aria-label={`${subject.rowNumber}. ${title}`} onClick={()=>onFocus(subject)}>
          <span><strong>{title}</strong></span></Button>
      {onApprovePlace&&canReview&&canSubmit&&approvable?<Button className="place-approve" type="primary" size="small" disabled={busy} aria-label={t('Approve {0}',title)}
        onClick={event=>{event.stopPropagation();onApprovePlace(covered);}}>{t(covered.length===2?'Approve with 1 problem':covered.length>2?'Approve with {0} problems':'Approve',covered.length-1)}</Button>:null}
        <span className="row-number" title={props.evidenceOnly?t('Row {0} in this source',String(subject.rowNumber)):t('Reference in this source: type @{0} in rejection instructions',String(subject.rowNumber))}>@{subject.rowNumber}</span>
        <span className="row-review-count">{!subject.facts.length?t('Context only'):onApprovePlace&&canSubmit&&approvable?null:pending?t(props.evidenceOnly?(pending===1?'1 not yet approved':'{0} not yet approved'):pending===1?'1 to review':'{0} to review',pending):subject.facts.some(f=>!f.ready)?t('Verifying'):subject.facts.every(f=>f.decision==='approved')?t('Approved'):t('All decided')}</span>
      </div>
      <div className="adaptive-row-context">{t(fieldLabel(subject.kind))}{subject.sourceLabel?` · ${subject.sourceLabel}`:''}</div>
      <div className="adaptive-fields">{printedOrder([...(identity&&open?[identity]:[]),...fields.primary.filter(f=>f!==identity),...(open?secondary:[])]).map(fact=>renderFact(subject,fact))}</div>
      {secondary.length&&!props.detail?<Button type="text" className="more-facts" icon={open?<ChevronUp size={16}/>:<ChevronDown size={16}/>} aria-expanded={open} onClick={()=>onExpand(subject.key)}>
        {open?t('Fewer details'):t(secondary.length===1?'1 more detail':'{0} more details',secondary.length)}</Button>:null}
      {children.length?<div className="adaptive-fact-children" role="list" aria-label={t('Entries in {0}',title)}>
        {children.map(child=>renderSubject(child,new Set([...ancestors,subject.key])))}</div>:null}
    </div>;
  };
  return <>{renderSubject(props.root)}</>;
},(a,b)=>a.root===b.root&&a.signature===b.signature&&a.childrenByParent===b.childrenByParent&&a.workspace.sourceId===b.workspace.sourceId);

export function FactRows(props:Props){
  const {subjects}=props;
  // Rows call the latest handlers even when they skip a render.
  const latest=useRef(props);latest.current=props;
  const handlers=useMemo(()=>({
    reviewable:(fact:ReviewFact)=>latest.current.reviewable(fact),
    onSelect:(keys:string[],checked:boolean)=>latest.current.onSelect(keys,checked),
    onFocus:(subject:SourceFactSubject,fact?:ReviewFact)=>latest.current.onFocus(subject,fact),
    onEdit:(subject:SourceFactSubject,fact:ReviewFact)=>latest.current.onEdit(subject,fact),
    onApprovePlace:(subjects:SourceFactSubject[])=>latest.current.onApprovePlace?.(subjects),
    onReject:(subject:SourceFactSubject,fact:ReviewFact)=>latest.current.onReject?.(subject,fact),
    onReference:(key:string)=>latest.current.onReference?.(key),
    onExpand:(key:string)=>latest.current.onExpand(key)}),[]);
  const tree=useMemo(()=>{
    const included=new Set(subjects.map(subject=>subject.key));
    const childrenByParent=new Map<string,SourceFactSubject[]>();
    for(const subject of subjects)if(subject.parentKey){const siblings=childrenByParent.get(subject.parentKey)??[];
      siblings.push(subject);childrenByParent.set(subject.parentKey,siblings);}
    const roots=subjects.filter(s=>!s.parentKey||!included.has(s.parentKey));
    const members=(root:SourceFactSubject)=>{const found:SourceFactSubject[]=[],seen=new Set<string>(),stack=[root];
      while(stack.length){const next=stack.pop()!;if(seen.has(next.key))continue;seen.add(next.key);found.push(next);stack.push(...(childrenByParent.get(next.key)??[]));}return found;};
    return {childrenByParent,roots:roots.map(root=>({root,members:members(root)}))};
  },[subjects]);
  const selectedSet=useMemo(()=>new Set(props.selected.map(String)),[props.selected]);
  const shared=`${props.busy?1:0}${props.canReview?1:0}${props.canSubmit===false?0:1}${props.detail?1:0}${props.onApprovePlace?1:0}${props.onReject?1:0}${props.evidenceOnly?1:0}`;
  return <div className="adaptive-facts" role="list" aria-label={t('Fact rows')}>{tree.roots.map(({root,members})=>{
    let signature=shared;
    for(const member of members){
      if(props.activeRow===member.key)signature+=`|r${member.key}`;
      if(props.expanded.has(member.key))signature+=`|e${member.key}`;
      for(const fact of member.facts){signature+=selectedSet.has(fact.key)?'1':'0';if(props.activeFact===fact.key)signature+=`|f${fact.key}`;}
    }
    return <RowTree key={root.key} {...props} {...handlers} {...(props.onApprovePlace?{}:{onApprovePlace:undefined})} {...(props.onReject?{}:{onReject:undefined})} {...(props.onReference?{}:{onReference:undefined})}
      root={root} childrenByParent={tree.childrenByParent} selectedSet={selectedSet} signature={signature}/>;
  })}</div>;
}
