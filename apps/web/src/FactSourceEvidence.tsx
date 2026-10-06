import {Button,Collapse,Empty,Space,Typography} from 'antd';
import {ZoomIn,ZoomOut,ScanLine} from 'lucide-react';
import {useEffect,useRef,useState} from 'react';
import type {FactWorkspace,SourceFactSubject} from '@topomare/rockingest-core';
import {t} from './i18n.js';

export function FactSourceEvidence({workspace,pageIds,subject}:{workspace:FactWorkspace;pageIds:string[];subject:SourceFactSubject|undefined}){
  const currentPages=workspace.pages.filter(page=>pageIds.includes(page.id));
  const pages=currentPages.length?currentPages:[...new Map((subject?.facts??[]).map(fact=>[fact.citation.pageId,{
    id:fact.citation.pageId,pageNumber:fact.citation.pageNumber,imageUrl:fact.citation.imageUrl,
    text:fact.citation.sourceText,sourceUrl:null,width:null,height:null,textHeight:null}])).values()].sort((a,b)=>a.pageNumber-b.pageNumber);
  const viewport=useRef<HTMLDivElement>(null);
  const locations=subject?.facts.flatMap(fact=>fact.sourceLocations??[])??[];
  const unique=[...new Map(locations.flatMap(location=>location.boxes.map(box=>[`${location.pageId}:${JSON.stringify(box)}`,{...box,pageId:location.pageId}] as const))).values()];
  const [scale,setScale]=useState(()=>pages[0]?.textHeight?Math.max(.1,Math.min(4,16/pages[0].textHeight)):1);
  const drag=useRef<{x:number;y:number;left:number;top:number}|null>(null);
  const reveal=()=>{
    const root=viewport.current,box=unique[0];if(!root||!box)return;
    const element=root.querySelector<HTMLElement>(`[data-evidence-page="${box.pageId}"]`);if(!element)return;
    root.scrollTo({top:element.offsetTop+box.y*element.offsetHeight-60,left:Math.max(0,box.x*element.offsetWidth-24),behavior:'smooth'});
  };
  useEffect(reveal,[subject?.key]);
  return <aside className="review-evidence" aria-label={t('Source evidence')}>
    <div className="evidence-heading"><Typography.Title level={5}>{t('Source evidence')}</Typography.Title>
      <Space><Button aria-label={t('Zoom out')} icon={<ZoomOut size={16}/>} onClick={()=>setScale(value=>Math.max(.1,value/1.25))}/>
        <Typography.Text>{Math.round(scale*100)}%</Typography.Text>
        <Button aria-label={t('Zoom in')} icon={<ZoomIn size={16}/>} onClick={()=>setScale(value=>Math.min(8,value*1.25))}/>
        <Button aria-label={t('Fit width')} icon={<ScanLine size={16}/>} onClick={()=>setScale((viewport.current?.clientWidth??800)/(pages[0]?.width??1191))}/></Space></div>
    <div className="source-page-viewport" ref={viewport} onPointerDown={event=>{
      if(event.button!==0||(event.target as HTMLElement).closest('a,button'))return;const root=event.currentTarget;drag.current={x:event.clientX,y:event.clientY,left:root.scrollLeft,top:root.scrollTop};root.setPointerCapture(event.pointerId);
    }} onPointerMove={event=>{if(drag.current){event.currentTarget.scrollLeft=drag.current.left+drag.current.x-event.clientX;event.currentTarget.scrollTop=drag.current.top+drag.current.y-event.clientY;}}}
      onPointerUp={()=>{drag.current=null;}} onPointerCancel={()=>{drag.current=null;}}>
      {pages.map(page=><section className="source-rendered-page" key={page.id} style={{width:(page.width??1191)*scale}}>
        <Typography.Text className="source-page-label">{t('Page {0}',page.pageNumber)}</Typography.Text>
        {page.sourceUrl?<a href={page.sourceUrl} target="_blank" rel="noreferrer">{t('Open original source')}</a>:null}
        {page.imageUrl?<div className="source-page-surface" data-evidence-page={page.id}>
          <img src={page.imageUrl} alt={t('Captured source page {0}',page.pageNumber)} draggable={false} onLoad={reveal}/>
          {unique.filter(box=>box.pageId===page.id).map((box,index)=><div key={index} className="source-fact-highlight" aria-label={t('Highlighted source region')}
            style={{left:`${box.x*100}%`,top:`${box.y*100}%`,width:`${box.width*100}%`,height:`${box.height*100}%`}}/>)}</div>:
          <pre className="evidence-text">{page.text||t('Text extraction is underway.')}</pre>}
      </section>)}
      {!pages.length?<Empty description={t('Historical or unlocated evidence')}/>:null}
    </div>
    {subject&&!unique.length?<Typography.Paragraph type="secondary">{t('An exact highlight is unavailable for this row.')}</Typography.Paragraph>:null}
    <Collapse ghost items={[{key:'text',label:t('Captured text'),children:pages.map(page=><pre className="evidence-text" key={page.id}>{page.text}</pre>)}]}/>
  </aside>;
}
