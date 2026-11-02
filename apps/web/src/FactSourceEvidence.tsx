import {Button,Drawer,Dropdown,Empty,Typography} from 'antd';
import {ZoomIn,ZoomOut,ScanLine,RotateCcw,RotateCw,Focus,Maximize,FileText,Ellipsis} from 'lucide-react';
import {useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react';
import type {FactWorkspace,ReviewFact,SourceFactSubject} from '@topomare/rockingest-core';
import {imageTransform,readableScale,rotatedBox,mergedEvidenceBoxes,markedGeometry,evidenceQuote,type Box} from './factReviewPresentation.js';
import {sourceTextRanges} from './sourceText.js';
import {t} from './i18n.js';

export type EvidenceView={scale:number;rotation:number;manual:boolean;left:number;top:number;initialized:boolean;focusKey?:string;presentationVersion?:string|undefined};
export type EvidenceMemory={views:Map<string,EvidenceView>;pages:Map<string,string>};
type Props={workspace:FactWorkspace;pageIds:string[];subject:SourceFactSubject|undefined;fact?:ReviewFact|undefined;memory:EvidenceMemory;onExpand?:()=>void;compact?:boolean;locating?:boolean};
type SourcePassage={key:string;text:string;heading?:string;active:boolean};
const overlap=(a:Box,b:Box)=>Math.max(0,Math.min(a.x+a.width,b.x+b.width)-Math.max(a.x,b.x))*Math.max(0,Math.min(a.y+a.height,b.y+b.height)-Math.max(a.y,b.y));
const storedRotation=(id:string):number|null=>{try{const value=localStorage.getItem(`rockingest:page-rotation:${id}`);return value!==null&&[0,90,180,270].includes(Number(value))?Number(value):null;}catch{return null;}};
const normalized=(value:string)=>value.normalize('NFC').replace(/\s+/gu,' ').trim();

function citedPassages(workspace:FactWorkspace,pageId:string|undefined,subject:SourceFactSubject|undefined,fact:ReviewFact|undefined):SourcePassage[]{
  if(!pageId)return [];
  const active=new Set((fact?[fact]:subject?.facts??[]).map(item=>item.key));
  const passages=new Map<string,SourcePassage>();
  for(const row of workspace.subjects)for(const item of row.facts)for(const citation of [item.citation,...item.supportingCitations??[]]){
    if(citation.pageId!==pageId||!citation.sourceText.trim())continue;
    const quote=evidenceQuote(item,citation);
    const locator=citation.locator,identity=JSON.stringify([normalized(quote),locator.blockKey,locator.sectionKey,
      locator.normalizedHtmlDomPath,locator.domPath,locator.textStartCharacter,locator.textEndCharacter]);
    const existing=passages.get(identity),selected=active.has(item.key);
    if(existing){if(selected)existing.active=true;continue;}
    passages.set(identity,{key:identity,text:quote.trim(),
      ...(typeof locator.sectionHeading==='string'&&locator.sectionHeading.trim()?{heading:locator.sectionHeading.trim()}:{}),active:selected});
  }
  return [...passages.values()];
}

function HighlightedText({text,quotes}:{text:string;quotes:string[]}){
  const merged=sourceTextRanges(text,quotes);
  if(!merged.length)return <>{text}</>;
  const content=[];let cursor=0;
  for(const [index,range] of merged.entries()){
    if(range.start>cursor)content.push(<span key={`before-${index}`}>{text.slice(cursor,range.start)}</span>);
    content.push(<mark key={`mark-${index}`} className="source-text-highlight" aria-label={t('Highlighted source passage')}>{text.slice(range.start,range.end)}</mark>);cursor=range.end;
  }
  if(cursor<text.length)content.push(<span key="after">{text.slice(cursor)}</span>);
  return <>{content}</>;
}

export function FactSourceEvidence({workspace,pageIds,subject,fact,memory,onExpand,compact=false,locating=false}:Props){
  // Ancestor evidence is available after the group's own pages. It must not
  // turn "Page 12" into page 1 merely because the area heading is cited there.
  const selectedFacts=fact?[fact]:subject?.facts??[];
  const bookTitle=(id:string)=>workspace.guidebook?.document?.pages.find(item=>item.id===id)?.title;
  const languages=new Set(workspace.pages.map(item=>item.language).filter(Boolean)).size;
  // A highlight can continue onto another page; every page it marks stays reachable.
  const selectedIds=selectedFacts.length?new Set([pageIds[0],...selectedFacts.flatMap(item=>[item.citation.pageId,
    ...item.supportingCitations?.map(c=>c.pageId)??[],...item.sourceLocations?.filter(l=>l.boxes.length).map(l=>l.pageId)??[]])]):
    workspace.scope==='summary'?new Set(pageIds.slice(0,1)):null;
  const currentPages=workspace.pages.filter(page=>pageIds.includes(page.id)&&(!selectedIds||selectedIds.has(page.id))).sort((a,b)=>
    Number(b.id===pageIds[0])-Number(a.id===pageIds[0])||(a.reviewOrder??a.pageNumber)-(b.reviewOrder??b.pageNumber));
  const pages=currentPages.length?currentPages:[...new Map((subject?.facts??[]).map(item=>[item.citation.pageId,{
    id:item.citation.pageId,pageNumber:item.citation.pageNumber,imageUrl:item.citation.imageUrl,
    text:item.citation.sourceText,sourceUrl:null,width:null,height:null,textHeight:null,presentation:null}])).values()].sort((a,b)=>a.pageNumber-b.pageNumber);
  const locations=(fact?[fact]:subject?.facts??[]).flatMap(item=>item.sourceLocations??[]).sort((a,b)=>
    (workspace.pages.find(p=>p.id===a.pageId)?.reviewOrder??a.pageNumber)-(workspace.pages.find(p=>p.id===b.pageId)?.reviewOrder??b.pageNumber));
  const primaryFacts=fact?[fact]:subject?.facts.filter(item=>!['parent','name','source_label'].includes(item.field))??[];
  // For one fact, its main evidence is solid and supporting passages are dashed outlines.
  // A whole subject (no fact chosen) highlights all of its facts' evidence alike.
  const isMain=(location:typeof locations[number],index:number)=>!fact||(location.role?location.role==='main':index===0);
  const ownLocations=fact?.sourceLocations??[];
  const mainLocations=fact?ownLocations.filter(isMain):locations,supportLocations=fact?ownLocations.filter((location,index)=>!isMain(location,index)):[];
  const mainBoxes=(approximate:boolean)=>mergedEvidenceBoxes(mainLocations.filter(location=>Boolean(location.approximate)===approximate)
    .flatMap(location=>location.boxes.map(box=>({...box,pageId:location.pageId}))));
  const overlaps=(a:{x:number;y:number;width:number;height:number;pageId:string},b:typeof a)=>a.pageId===b.pageId&&
    Math.min(a.x+a.width,b.x+b.width)>Math.max(a.x,b.x)&&Math.min(a.y+a.height,b.y+b.height)>Math.max(a.y,b.y);
  // A drawn region never merges into, or sits over, words located exactly.
  const exact=mainBoxes(false);
  const unique=[...exact,...mainBoxes(true).filter(box=>!exact.some(main=>overlaps(main,box))).map(box=>({...box,approximate:true}))];
  const supporting=mergedEvidenceBoxes(supportLocations.flatMap(location=>location.boxes.map(box=>({...box,pageId:location.pageId}))))
    .filter(box=>!unique.some(main=>overlaps(main,box)));
  const mainPage=mainLocations.find(location=>location.boxes.length)?.pageId;
  const primaryPages=[...new Set([...(mainPage?[mainPage]:[]),...(primaryFacts.length?primaryFacts:subject?.facts??[]).flatMap(item=>item.reviewPageIds??[item.citation.pageId])])]
    .sort((a,b)=>Number(b===pageIds[0])-Number(a===pageIds[0])||Number(b===mainPage)-Number(a===mainPage));
  const groupKey=`${workspace.documentId}:${pageIds.join(',')}`;
  const [pageId,setPageId]=useState(()=>memory.pages.get(groupKey)??primaryPages[0]??pages[0]?.id);
  const page=pages.find(item=>item.id===pageId)??pages[0];
  const featureGeometry=markedGeometry(selectedFacts,page?.id);
  const boxes=unique.filter(box=>box.pageId===page?.id),supportBoxes=supporting.filter(box=>box.pageId===page?.id),target=boxes[0]??supportBoxes[0];
  const passages=citedPassages(workspace,page?.id,subject,fact),activePassages=passages.filter(passage=>passage.active);
  const activeQuotes=activePassages.map(passage=>passage.text),textHasHighlight=Boolean(page?.text&&sourceTextRanges(page.text,activeQuotes).length);
  const passageOverlay=Boolean(page?.imageUrl&&!boxes.length&&activePassages.length);
  const hasTextHighlight=textHasHighlight||(!page?.imageUrl&&activePassages.length>0)||passageOverlay;
  const viewReady=useRef(false);
  const root=useRef<HTMLDivElement>(null),[textOpen,setTextOpen]=useState(false),[smallToolbar,setSmallToolbar]=useState(true),[,render]=useState(0);
  const compactControls=compact||smallToolbar;
  const gestures=useRef(new Map<number,{x:number;y:number}>());
  const drag=useRef<{left:number;top:number;x:number;y:number;distance:number;scale:number}|undefined>(undefined);
  const saved=page?memory.views.get(page.id):undefined;
  const view:EvidenceView=saved??{scale:1,rotation:0,manual:false,left:0,top:0,initialized:false};
  if(page&&!saved)memory.views.set(page.id,view);
  const focusKey=`${subject?.key??''}:${fact?.key??''}`;
  const current=useRef({page,view,target,focusKey});current.current={page,view,target,focusKey};
  const width=page?.width??1191,height=page?.height??1684;
  const swapped=view.rotation===90||view.rotation===270,displayWidth=swapped?height:width,displayHeight=swapped?width:height;
  const pendingScroll=useRef<'evidence'|{left:number;top:number}|undefined>(undefined);
  const renderedScale=view.scale,renderedRotation=view.rotation;
  const update=()=>render(value=>value+1);
  const reveal=useCallback((animate=false)=>{
    const viewport=root.current,{page,view,target}=current.current;if(!viewport||!page)return;
    if(!target){const highlighted=viewport.querySelector<HTMLElement>('.source-text-highlight');if(!highlighted)return;
      if(viewport.scrollHeight>viewport.clientHeight+1)viewport.scrollTo({top:Math.max(0,highlighted.offsetTop-40),behavior:animate&&!matchMedia('(prefers-reduced-motion: reduce)').matches?'smooth':'instant'});
      else highlighted.scrollIntoView({block:'center',behavior:animate&&!matchMedia('(prefers-reduced-motion: reduce)').matches?'smooth':'instant'});
      return;
    }
    const behavior=animate&&!matchMedia('(prefers-reduced-motion: reduce)').matches?'smooth':'instant';
    const box=rotatedBox(target,view.rotation),swap=view.rotation===90||view.rotation===270;
    const w=(swap?page.height:page.width)??1191,h=(swap?page.width:page.height)??1684;
    // Keep the start of a long passage visible instead of centering its middle.
    const left=Math.max(0,box.x*w*view.scale-24),top=Math.max(0,box.y*h*view.scale-40);
    viewport.scrollTo({left,top,behavior});
  },[]);
  const focus=useCallback((reset=false)=>{
    const viewport=root.current,{page,view,target}=current.current;if(!viewport||!page||!viewport.clientWidth||!viewport.clientHeight)return;
    const firstOpen=!view.initialized;
    if(!page.imageUrl){view.initialized=true;view.focusKey=current.current.focusKey;pendingScroll.current='evidence';update();return;}
    if(!view.manual||reset){
      const matching=target?page.presentation?.regions.filter(region=>overlap(region.box,target)>0).sort((a,b)=>overlap(b.box,target)-overlap(a.box,target))[0]:undefined;
      view.rotation=storedRotation(page.id)??matching?.rotation??page.presentation?.rotation??0;
      const textHeight=matching?.textHeight??page.presentation?.textHeight??page.textHeight;
      const w=(view.rotation===90||view.rotation===270?page.height:page.width)??1191;
      view.scale=reset?readableScale(textHeight,w,viewport.clientWidth):Math.max(.1,viewport.clientWidth/w);
      view.manual=reset;
    }
    view.initialized=true;view.focusKey=current.current.focusKey;view.presentationVersion=page.presentation?.version;
    pendingScroll.current=firstOpen&&!target?{left:0,top:0}:'evidence';update();
  },[reveal]);
  useEffect(()=>{
    if(primaryPages.length&&!primaryPages.includes(page?.id??''))setPageId(primaryPages.find(id=>pages.some(p=>p.id===id))??pages[0]?.id);
    else if(!view.initialized||view.focusKey!==focusKey)focus();
  },[subject?.key,fact?.key]);
  useEffect(()=>{setPageId(memory.pages.get(groupKey)??primaryPages[0]??pages[0]?.id);},[groupKey]);
  useLayoutEffect(()=>{
    if(!page)return;memory.pages.set(groupKey,page.id);
    const viewport=root.current;if(!viewport)return;
    viewReady.current=false;
    const restore=()=>{if(!viewport.clientWidth||!viewport.clientHeight)return;
      setSmallToolbar(viewport.clientWidth<1000);
      if(!viewReady.current){viewReady.current=true;
        if(pendingScroll.current){update();return;}
        if(!view.initialized||view.focusKey!==current.current.focusKey)focus();else viewport.scrollTo({left:view.left,top:view.top});
      }else if(!view.manual){
        const currentPage=current.current.page;
        const w=(view.rotation===90||view.rotation===270?currentPage?.height:currentPage?.width)??1191;
        if(Math.abs(view.scale-Math.max(.1,viewport.clientWidth/w))>.001)focus();
        else if(current.current.target)reveal();
      }
    };
    restore();const observer=new ResizeObserver(restore);observer.observe(viewport);return()=>{viewReady.current=false;observer.disconnect();};
  },[page?.id]);
  useEffect(()=>{if(page?.presentation&&view.presentationVersion!==page.presentation.version&&!view.manual)focus();},[page?.presentation?.version]);
  // Locations arrive after the page's summary; show them unless the reviewer has moved the view.
  useEffect(()=>{if(!locating&&view.initialized&&!view.manual&&current.current.target)reveal(true);},[locating]);
  useLayoutEffect(()=>{if(!pendingScroll.current||!root.current?.clientWidth||!root.current.clientHeight||renderedScale!==view.scale||renderedRotation!==view.rotation)return;
    const pending=pendingScroll.current;pendingScroll.current=undefined;viewReady.current=true;
    if(pending==='evidence')reveal();else root.current.scrollTo(pending);
    view.left=root.current.scrollLeft;view.top=root.current.scrollTop;
  });
  const zoom=(scale:number,x?:number,y?:number)=>{
    const viewport=root.current;if(!viewport)return;
    const previous=view.scale,next=Math.max(.1,Math.min(8,scale));
    const px=x??viewport.clientWidth/2,py=y??viewport.clientHeight/2;
    const left=(viewport.scrollLeft+px)*next/previous-px,top=(viewport.scrollTop+py)*next/previous-py;
    view.scale=next;view.manual=true;pendingScroll.current={left,top};update();
  };
  const rotate=(delta:number)=>{
    if(!page)return;view.rotation=(view.rotation+delta+360)%360;view.manual=true;
    try{localStorage.setItem(`rockingest:page-rotation:${page.id}`,String(view.rotation));}catch{/* Browser storage may be unavailable. */}
    pendingScroll.current='evidence';update();
  };
  const pointerStart=(event:React.PointerEvent<HTMLDivElement>)=>{
    if(event.button!==0&&event.pointerType==='mouse')return;
    gestures.current.set(event.pointerId,{x:event.clientX,y:event.clientY});event.currentTarget.setPointerCapture(event.pointerId);
    const points=[...gestures.current.values()];drag.current={left:event.currentTarget.scrollLeft,top:event.currentTarget.scrollTop,x:points[0]!.x,y:points[0]!.y,
      distance:points.length>1?Math.hypot(points[1]!.x-points[0]!.x,points[1]!.y-points[0]!.y):0,scale:view.scale};
  };
  const pointerMove=(event:React.PointerEvent<HTMLDivElement>)=>{
    if(!gestures.current.has(event.pointerId)||!drag.current)return;
    gestures.current.set(event.pointerId,{x:event.clientX,y:event.clientY});const points=[...gestures.current.values()],start=drag.current;
    if(points.length>1&&start.distance){const rect=event.currentTarget.getBoundingClientRect();zoom(start.scale*Math.hypot(points[1]!.x-points[0]!.x,points[1]!.y-points[0]!.y)/start.distance,
      (points[0]!.x+points[1]!.x)/2-rect.left,(points[0]!.y+points[1]!.y)/2-rect.top);}
    else{event.currentTarget.scrollLeft=start.left+start.x-points[0]!.x;event.currentTarget.scrollTop=start.top+start.y-points[0]!.y;view.manual=true;}
  };
  const pointerEnd=(event:React.PointerEvent<HTMLDivElement>)=>{gestures.current.delete(event.pointerId);drag.current=undefined;if(gestures.current.size){const first=[...gestures.current.values()][0]!;
    drag.current={left:event.currentTarget.scrollLeft,top:event.currentTarget.scrollTop,x:first.x,y:first.y,distance:0,scale:view.scale};}};
  const fitWidth=()=>{view.manual=true;view.scale=Math.max(.1,(root.current?.clientWidth??800)/displayWidth);pendingScroll.current='evidence';update();};
  const wholePage=()=>{view.manual=true;view.scale=Math.max(.1,Math.min((root.current?.clientWidth??800)/displayWidth,(root.current?.clientHeight??600)/displayHeight));pendingScroll.current={left:0,top:0};update();};
  return <aside className="review-evidence" aria-label={t('Source evidence')}>
    <div className="evidence-controls">
    <div className="evidence-toolbar" role="toolbar" aria-label={t('Source view controls')}>
      <Typography.Text className="evidence-title" strong>{t('Source evidence')}</Typography.Text>
      {page?.imageUrl?<>
      {!compactControls?<><Button aria-label={t('Rotate left')} title={t('Rotate left')} icon={<RotateCcw size={18}/>} onClick={()=>rotate(-90)}/>
      <Button aria-label={t('Rotate right')} title={t('Rotate right')} icon={<RotateCw size={18}/>} onClick={()=>rotate(90)}/></>:null}
      <Button aria-label={t('Zoom out')} icon={<ZoomOut size={18}/>} onClick={()=>zoom(view.scale/1.25)}/><span className="source-zoom" aria-live="polite">{Math.round(view.scale*100)}%</span>
      <Button aria-label={t('Zoom in')} icon={<ZoomIn size={18}/>} onClick={()=>zoom(view.scale*1.25)}/>
      <Button className="source-focus-button" aria-label={t('Focus on evidence')} title={t('Focus on evidence')} icon={<Focus size={17}/>} onClick={()=>focus(true)}>{compactControls?null:t('Focus on evidence')}</Button>
      <Button aria-label={t('Fit width')} title={t('Fit width')} icon={<ScanLine size={17}/>} onClick={fitWidth}>{compactControls?null:t('Fit width')}</Button>
      {!compactControls?<Button onClick={wholePage}>{t('Whole page')}</Button>:<Dropdown trigger={['click']} menu={{items:[
        {key:'whole',label:t('Whole page'),onClick:wholePage},
        {key:'left',label:t('Rotate left'),icon:<RotateCcw size={17}/>,onClick:()=>rotate(-90)},
        {key:'right',label:t('Rotate right'),icon:<RotateCw size={17}/>,onClick:()=>rotate(90)},
        {key:'text',label:t('Captured text'),icon:<FileText size={17}/>,onClick:()=>setTextOpen(true)}
      ]}}><Button aria-label={t('More source controls')} icon={<Ellipsis size={20}/>}/></Dropdown>}
      </>:null}
      {(!compactControls||!page?.imageUrl)&&(pages.some(item=>item.text)||passages.length)?<Button title={t('Captured text')} aria-label={t('Captured text')} icon={<FileText size={18}/>} onClick={()=>setTextOpen(true)}/>:null}
      {onExpand?<Button className="source-expand-button" aria-label={t('Expand source')} title={t('Expand source')} icon={<Maximize size={18}/>} onClick={onExpand}/>:null}
    </div>
    <nav className="evidence-pages" aria-label={t('Evidence pages')}>
      {pages.length>1?<span className="evidence-pages-label">{t(selectedFacts.length?'Evidence on {0} pages:':'{0} pages:',pages.length)}</span>:null}
      {pages.map(item=>{const metadata=workspace.pages.find(p=>p.id===item.id),title=bookTitle(item.id),
        label=workspace.guidebook&&metadata&&metadata.reviewOrder===undefined?t('Website capture'):
          `${languages>1&&metadata?.language?`${metadata.language.toUpperCase()} · `:''}${t('Page {0}',metadata?.reviewOrder??item.pageNumber)}`;
        return <Button key={item.id} type={item.id===page?.id?'primary':'text'} aria-current={item.id===page?.id?'page':undefined} title={title?`${label} · ${title}`:label}
          onClick={()=>setPageId(item.id)}>{label}{item.id===mainPage&&fact&&pages.length>1?<span className="evidence-main-mark"> · {t('main')}</span>:null}</Button>;})}
      {page?.sourceUrl?<><a href={page.sourceUrl} target="_blank" rel="noreferrer">{t('Open original source')}</a>
        {workspace.guidebook?<a href={`/api/workspace/v1/pages/${page.id}/original`} download>{t('Download captured original')}</a>:null}</>:null}</nav>
    </div>
    <div className={`source-page-viewport ${page?.imageUrl?'':'textual-source'}`} ref={root} role="region" tabIndex={0} aria-label={page?.imageUrl?t('Pan source page'):t('Captured source text')}
      onPointerDown={page?.imageUrl?pointerStart:undefined} onPointerMove={page?.imageUrl?pointerMove:undefined} onPointerUp={page?.imageUrl?pointerEnd:undefined} onPointerCancel={page?.imageUrl?pointerEnd:undefined}
      onScroll={event=>{if(viewReady.current&&event.currentTarget.clientWidth&&event.currentTarget.clientHeight){view.left=event.currentTarget.scrollLeft;view.top=event.currentTarget.scrollTop;}}} onWheel={page?.imageUrl?()=>{view.manual=true;}:undefined}
      onKeyDown={page?.imageUrl?event=>{if(event.key.startsWith('Arrow'))view.manual=true;if(event.key==='+'||event.key==='='){event.preventDefault();zoom(view.scale*1.25);}if(event.key==='-'){event.preventDefault();zoom(view.scale/1.25);}}:undefined}>
      {passageOverlay?<div className="source-passage-overlay" onPointerDown={event=>event.stopPropagation()}>
        <Typography.Text type="secondary">{t('Captured passage · exact position unavailable')}</Typography.Text>
        {activePassages.map(passage=><p key={passage.key}><mark className="source-text-highlight" aria-label={t('Highlighted source passage')}>{passage.text}</mark></p>)}
      </div>:null}
      {page?.imageUrl?<div className="source-rendered-page" style={{width:displayWidth*view.scale,height:displayHeight*view.scale}} data-rotation={view.rotation}>
        <div className="source-page-surface" data-evidence-page={page.id} style={{width:displayWidth,height:displayHeight,transform:`scale(${view.scale})`,transformOrigin:'0 0'}}>
          <div className="source-page-coordinate-plane" style={{width,height,transform:imageTransform(width,height,view.rotation),transformOrigin:'0 0'}}>
            <img src={page.imageUrl} width={width} height={height} alt={t('Captured source page {0}',workspace.pages.find(p=>p.id===page.id)?.reviewOrder??page.pageNumber)} draggable={false} onLoad={()=>{if(!view.initialized)focus();}}/>
            {supportBoxes.map((box,index)=><div key={`s${index}`} className="source-fact-highlight supporting" aria-hidden="true" style={{left:`${box.x*100}%`,top:`${box.y*100}%`,width:`${box.width*100}%`,height:`${box.height*100}%`}}/>)}
            {boxes.map((box,index)=>{const drawn='approximate' in box,first=drawn&&boxes.findIndex(item=>'approximate' in item)===index;
              return <div key={index} className={`source-fact-highlight${drawn?' approximate':''}`} style={{left:`${box.x*100}%`,top:`${box.y*100}%`,width:`${box.width*100}%`,height:`${box.height*100}%`}}>
                {first?<span className={`source-fact-approximate-label${box.y<.03?' inside':''}`} style={{transform:`scale(${1/view.scale})`,transformOrigin:box.y<.03?'left top':'left bottom'}}>{t('Approximate area')}</span>:null}</div>;})}
            {featureGeometry.length?<svg aria-label={t('Linked topo markings')} role="img" viewBox="0 0 1000 1000" preserveAspectRatio="none"
              style={{position:'absolute',inset:0,width:'100%',height:'100%',pointerEvents:'none',overflow:'visible'}}>
              <title>{t('Linked topo markings')}</title>{featureGeometry.map((geometry,index)=>{
                const points=geometry.points.map(point=>`${point.x*1000},${point.y*1000}`).join(' ');
                const start=geometry.points[0]!;
                const shape=geometry.type==='point'?<circle cx={start.x*1000} cy={start.y*1000} r={6}/>:
                  geometry.type==='box'?<rect x={Math.max(0,Math.min(start.x,geometry.points[1]!.x)*1000-4)} y={Math.max(0,Math.min(start.y,geometry.points[1]!.y)*1000-4)}
                    width={Math.min(1000,Math.max(start.x,geometry.points[1]!.x)*1000+4)-Math.max(0,Math.min(start.x,geometry.points[1]!.x)*1000-4)}
                    height={Math.min(1000,Math.max(start.y,geometry.points[1]!.y)*1000+4)-Math.max(0,Math.min(start.y,geometry.points[1]!.y)*1000-4)}/>:
                  geometry.type==='polygon'?<polygon points={points}/>:<polyline points={points}/>;
                return <g key={index} fill="none" stroke="#00a86b" strokeWidth={3} strokeLinejoin="round" strokeLinecap="round"
                  style={{filter:'drop-shadow(0 0 1px white)'}}>{shape}</g>;
              })}</svg>:null}
          </div>
        </div>
      </div>:page?.text?<pre className="evidence-text"><HighlightedText text={page.text} quotes={activeQuotes}/></pre>:passages.length?<div className="evidence-text evidence-passages" role="group" aria-label={t('Captured source passages')}>
        {passages.map(passage=><section key={passage.key} className="evidence-passage">{passage.heading?<strong>{passage.heading}</strong>:null}
          <p>{passage.active?<mark className="source-text-highlight" aria-label={t('Highlighted source passage')}>{passage.text}</mark>:passage.text}</p></section>)}
      </div>:page?<div className="evidence-empty-text">{t('Captured text is unavailable. Open the original source to inspect this page.')}</div>:<Empty description={t('Historical or unlocated evidence')}/>}
    </div>
    {subject&&locating?<div className="evidence-notice" role="status">{t('Locating evidence…')}</div>:
      subject&&!unique.length&&!supporting.length&&!hasTextHighlight?<div className="evidence-notice">{t('An exact highlight is unavailable for this row.')}</div>:null}
    <Drawer title={t('Captured text')} zIndex={1300} open={textOpen} onClose={()=>setTextOpen(false)} width="min(600px, 100vw)">{pages.map(item=>{const itemPassages=citedPassages(workspace,item.id,subject,fact);return <section key={item.id}><Typography.Title level={5}>{t('Page {0}',workspace.pages.find(p=>p.id===item.id)?.reviewOrder??item.pageNumber)}</Typography.Title>
      {item.text?<pre className="evidence-text"><HighlightedText text={item.text} quotes={itemPassages.filter(passage=>passage.active).map(passage=>passage.text)}/></pre>:<div className="evidence-text evidence-passages">{itemPassages.map(passage=><p key={passage.key}>{passage.text}</p>)}</div>}</section>;})}</Drawer>
  </aside>;
}
