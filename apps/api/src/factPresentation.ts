import {columnLetter,type ReviewFact,type FactWorkspace} from '@topomare/rockingest-core';
import {evidenceHash} from './evidenceReviewStore.js';

type Row=Record<string,any>;
type Box={x:number;y:number;width:number;height:number};
const obj=(value:unknown):Row=>value&&typeof value==='object'&&!Array.isArray(value)?value as Row:{};
const array=(value:unknown):Row[]=>Array.isArray(value)?value.map(obj):[];
const normalized=(value:unknown)=>String(value??'').normalize('NFC').replace(/\s+/gu,' ').trim();
type WrappedLine={text:string;start:number;end:number};

/** Match Python textwrap's ordinary whitespace wrapping used by the immutable
 * offline web evidence sheets. Captured normalized text contains singleton
 * spaces, so retaining source offsets here also retains citation offsets. */
function wrappedLines(value:unknown,width:number):WrappedLine[]{
  const text=String(value??'').normalize('NFC');
  if(!text)return [{text:'',start:0,end:0}];
  const words=[...text.matchAll(/\S+/gu)].map(match=>({text:match[0],start:match.index,end:match.index+match[0].length}));
  if(!words.length)return [{text:'',start:0,end:0}];
  const result:WrappedLine[]=[];let line=words[0]!;
  for(const word of words.slice(1)){
    if(word.end-line.start<=width)line={text:text.slice(line.start,word.end),start:line.start,end:word.end};
    else{result.push(line);line=word;}
  }
  result.push(line);return result;
}
function sheetTextWidth(value:string):number{
  const lower='abcdefghijklmnopqrstuvwxyz',lowerWidths=[12.25,12.7031,11,12.7031,12.3125,7.0469,12.7031,12.6719,5.5625,5.5625,11.5781,5.5625,19.4844,12.6719,12.2344,12.7031,12.7031,8.2188,10.4219,7.8438,12.6719,11.8438,16.3594,11.8438,11.8438,10.5];
  const upper='ABCDEFGHIJKLMNOPQRSTUVWXYZ',upperWidths=[13.6875,13.7188,13.9688,15.4062,12.6406,11.5,15.5,15.0469,5.9062,5.9062,13.1094,11.1406,17.25,14.9688,15.75,12.0625,15.75,13.8906,12.7031,12.2188,14.6406,13.6875,19.7812,13.7031,12.2188,13.7031];
  const punctuation:Record<string,number>={' ':6.3594,'.':6.3594,',':6.3594,';':6.7344,':':6.7344,'!':8.0156,"'":5.5,'|':6.7344,'-':7.2188,'(':7.7969,')':7.7969,'/':6.7344,'%':19,'&':15.5938,'@':20};
  let width=0;
  for(const character of value){
    const base=character.normalize('NFD')[0]!,lowerIndex=lower.indexOf(base),upperIndex=upper.indexOf(base);
    if(lowerIndex>=0)width+=lowerWidths[lowerIndex]!;
    else if(upperIndex>=0)width+=upperWidths[upperIndex]!;
    else if(/[0-9]/u.test(character))width+=12.7188;
    else width+=punctuation[character]??12.5;
  }
  return width;
}
function evidenceSheetBoxes(citation:Row,page:Row,artifact:Row,locator:Row):Box[]{
  const web=obj(artifact.webSnapshot),visual=obj(web.visualEvidence);
  if(!/^offline-source-evidence-sheet-v[12]$/u.test(String(visual.renderMethod??'')))return [];
  const pageWidth=Number(page.width),pageHeight=Number(page.height),body=normalized(page.text_content);
  if(!(pageWidth>0&&pageHeight>0)||!body)return [];
  const count=(value:unknown,width:number)=>wrappedLines(value,width).length;
  let preceding=0;
  for(const [label,value] of [['Source URL',page.source_url],['Raw HTML SHA-256',obj(web.rawHtml).sha256],['Page title',page.source_title]])
    preceding+=count(`${label}: ${String(value??'')}`,95);
  preceding+=1;
  const blocks=array(artifact.textBlocks);
  for(const block of blocks.filter(block=>['h1','h2','h3'].includes(String(block.tag))))preceding+=count(block.text,110);
  preceding+=1;
  for(const table of array(artifact.tables))for(const row of array(table.rows)){
    const cells=array(row.cells),text=cells.length?cells.map(cell=>String(cell.text??'')).join(' | '):String(row.text??'');
    preceding+=count(text,110);
  }
  preceding+=1;
  const quote=normalized(citation.sourceText??citation.source_text);if(!quote)return [];
  let quoteStart=-1,cursor=0;
  for(const block of blocks){
    const text=normalized(block.text);if(!text)continue;
    const at=body.indexOf(text,cursor);if(at<0)continue;
    if(locator.blockKey&&block.blockKey===locator.blockKey){
      const requested=Number(locator.textStartCharacter??0),offset=Number.isSafeInteger(requested)&&requested>=0?requested:0;
      quoteStart=at+offset;break;
    }
    cursor=at+text.length;
  }
  if(quoteStart<0||normalized(body.slice(quoteStart,quoteStart+quote.length))!==quote)quoteStart=body.indexOf(quote);
  if(quoteStart<0)return [];
  const quoteEnd=quoteStart+quote.length,boxes:Box[]=[];
  for(const [index,line] of wrappedLines(body,110).entries()){
    const start=Math.max(line.start,quoteStart),end=Math.min(line.end,quoteEnd);if(start>=end)continue;
    const left=Math.max(24,28+sheetTextWidth(body.slice(line.start,start))-3);
    const right=Math.min(pageWidth-24,28+sheetTextWidth(body.slice(line.start,end))+3);
    const y=24+(preceding+index)*27+1;
    const box={x:left/pageWidth,y:y/pageHeight,width:Math.max(8,right-left)/pageWidth,height:25/pageHeight};
    const valid=validBox(box);if(valid)boxes.push(valid);
  }
  return boxes;
}
/** Coordinates come from the exact retained HTML render, never text-height guesses. */
function capturedHtmlBoxes(citation:Row,page:Row,artifact:Row,locator:Row):Box[]{
  const web=obj(artifact.webSnapshot),visual=obj(web.visualEvidence),locations=obj(page.visual_locations??visual.locations);
  if(visual.renderer!=='captured-html-print-v1'||locations.version!=='captured-html-print-locations-v1'||
    locations.imageSha256!==visual.sha256||locations.normalizedHtmlSha256!==obj(web.normalizedHtml).sha256||
    locations.width!==page.width||locations.height!==page.height)return [];
  const segments=array(locations.segments).map(s=>({path:String(s.domPath??''),text:String(s.text??''),box:validBox(s.boundingBox)}))
    .filter((s):s is {path:string;text:string;box:Box}=>Boolean(s.box&&s.text));
  // Printed line wrapping, inline elements and table separators change only
  // whitespace. Bind the full citation text before accepting a DOM hint.
  const content=(s:unknown)=>normalized(s).replace(/[\s|\u00ad]/gu,'');
  const quote=content(citation.sourceText??citation.source_text);if(!quote)return [];
  const match=(items:typeof segments):Box[]=>{
    let text='';const spans=items.map(item=>{const start=text.length;text+=content(item.text);return {item,start,end:text.length};});
    const at=text.indexOf(quote);if(at<0||text.indexOf(quote,at+1)>=0)return [];
    return spans.filter(s=>s.end>at&&s.start<at+quote.length).map(s=>s.item.box);
  };
  const block=array(artifact.textBlocks).find(b=>locator.blockKey&&b.blockKey===locator.blockKey);
  const table=array(artifact.tables).find(t=>locator.tableKey&&(t.tableKey??t.renderedTableKey)===locator.tableKey);
  const row=table&&array(table.rows).find(r=>r.rowIndex===locator.rowIndex);
  const paths=[locator.normalizedHtmlDomPath,block?.normalizedHtmlDomPath,row?.normalizedHtmlDomPath,locator.domPath]
    .filter((path):path is string=>typeof path==='string'&&path.length>0);
  const canonicalPath=(path:string)=>{
    const parts=path.split(' > '),root=parts.findIndex(part=>/^(main|article):nth-of-type\(/u.test(part));
    return (root>=0?parts.slice(root):parts.filter((part,index)=>index!==0||part!=='body:nth-of-type(1)'))
      .filter(part=>part!=='tbody:nth-of-type(1)').join(' > ');
  };
  for(const hint of paths){const path=canonicalPath(hint),selected=segments.filter(s=>{
    const actual=canonicalPath(s.path);return actual===path||actual.startsWith(path+' > ');});
    const boxes=match(selected);if(boxes.length)return boxes;
    // A printed table row can span two sheets. Reassemble its retained cells
    // in source column order before matching, keeping every real rectangle.
    if(row){const byCell=array(row.cells).sort((a,b)=>Number(a.columnIndex)-Number(b.columnIndex)).flatMap(cell=>{
      if(typeof cell.domPath!=='string')return [];
      const cellPath=canonicalPath(cell.domPath);
      return selected.filter(s=>{const actual=canonicalPath(s.path);return actual===cellPath||actual.startsWith(cellPath+' > ');});
    });const cellBoxes=match(byCell);if(cellBoxes.length)return cellBoxes;}
  }
  // Old captures retain DOM paths from before HTML normalization. A unique
  // exact quotation can still bind their actual rendered lines safely.
  return quote.length>=4?match(segments):[];
}
export function validBox(value:unknown):Box|null{
  const b=obj(value),values=['x','y','width','height'].map(key=>b[key]);
  return values.every(value=>typeof value==='number'&&Number.isFinite(value))&&b.x>=0&&b.y>=0&&b.width>0&&b.height>0&&
    b.x+b.width<=1.001&&b.y+b.height<=1.001?{x:b.x,y:b.y,width:b.width,height:b.height}:null;
}
function union(boxes:Box[]):Box{
  const x=Math.min(...boxes.map(b=>b.x)),y=Math.min(...boxes.map(b=>b.y));
  return {x,y,width:Math.max(...boxes.map(b=>b.x+b.width))-x,height:Math.max(...boxes.map(b=>b.y+b.height))-y};
}
export function locateCitation(citation:Row,page:Row):NonNullable<ReviewFact['sourceLocations']>[number]{
  const locator=obj(citation.locator??citation.sourceLocator),artifact=obj(page.presentation_artifact??page.artifact);
  const explicit=validBox(citation.boundingBox)??validBox(locator.boundingBox)??validBox(locator);
  let boxes:Box[]=explicit?[explicit]:[];
  if(!boxes.length)boxes=capturedHtmlBoxes(citation,page,artifact,locator);
  if(!boxes.length)boxes=evidenceSheetBoxes(citation,page,artifact,locator);
  const table=array(artifact.tables).find(t=>(t.tableKey??t.renderedTableKey)===locator.tableKey);
  const row=table&&array(table.rows).find(r=>r.rowIndex===locator.rowIndex);
  const tableRow=validBox(row?.boundingBox);
  if(!boxes.length&&tableRow)boxes=[tableRow];
  const quote=normalized(citation.sourceText??citation.source_text);
  const blocks=[...new Map(array(artifact.nativeTextBlocks).concat(array(artifact.textBlocks))
    .map(block=>({text:normalized(block.text),box:validBox(block.boundingBox)}))
    .filter((block):block is {text:string;box:Box}=>Boolean(block.text&&block.box))
    .map(block=>[JSON.stringify(block),block])).values()];
  if(!boxes.length&&quote){
    const exact=blocks.filter(block=>block.text===quote);
    if(exact.length===1)boxes=[exact[0]!.box];
    else {
      // Native PDF table cells have individual positioned lines. Reconstruct a
      // visual row from their actual baselines, never from a guessed row height.
      const bands:{y:number;height:number;blocks:typeof blocks}[]=[];
      for(const block of [...blocks].sort((a,b)=>a.box.y-b.box.y||a.box.x-b.box.x)){
        const band=bands.find(b=>Math.abs(b.y-block.box.y)<Math.min(b.height,block.box.height)*0.55);
        if(band)band.blocks.push(block);else bands.push({y:block.box.y,height:block.box.height,blocks:[block]});
      }
      const matches=bands.map(band=>{
        const cells=band.blocks.filter(block=>quote.includes(block.text));
        const assembled=normalized(cells.sort((a,b)=>a.box.x-b.box.x).map(block=>block.text).join(' '));
        return {cells,score:assembled.length/Math.max(1,quote.length),exact:assembled===quote};
      }).filter(match=>match.cells.length&&match.score>=0.8&&match.score<=1.05).sort((a,b)=>b.score-a.score);
      if(matches.length===1||matches[0]?.exact&&!matches[1]?.exact){
        const matching=matches[0]!.cells.map(cell=>cell.box);
        let region=union(matching);
        const tableBox=validBox(locator.tableBoundingBox);
        if(tableBox&&locator.routeOrdinal!==undefined)region={...region,x:tableBox.x,width:tableBox.width};
        boxes=[region];
      }
    }
  }
  const first=boxes[0];
  const line=Number(locator.lineIndex??locator.lineStart);
  // Reading coordinates make headings and table rows comparable. Retained
  // layout positions cover sources that have no usable spatial evidence.
  const order=first?[first.y,first.x]:Number.isFinite(line)?[line/Math.max(1,String(artifact.nativeLayoutText??'').split('\n').length),Number(locator.columnIndex??0)/100]:
    [1,Number(locator.sectionIndex??locator.textBlockIndex??locator.rowIndex??0)];
  return {pageId:String(page.id),pageNumber:Number(page.page_number),boxes,order};
}
export function citationLocations(citations:unknown,fallback:Row,pages:Map<string,Row>):NonNullable<ReviewFact['sourceLocations']>{
  const refs=Array.isArray(citations)?citations:[citations];
  const result:NonNullable<ReviewFact['sourceLocations']>=[];
  for(const raw of refs){
    const citation=obj(raw),id=citation.pageId??citation.sourcePageId;
    const page=id?pages.get(String(id)):citation.pageNumber?Array.from(pages.values()).find(p=>p.page_number===citation.pageNumber):fallback;
    if(page)result.push(locateCitation(citation,page));
  }
  return result.sort((a,b)=>a.pageNumber-b.pageNumber);
}
export function textHeight(page:Row):number|null{
  const heights=array(obj(page.presentation_artifact??page.artifact).nativeTextBlocks).map(b=>validBox(b.boundingBox)?.height)
    .filter((n):n is number=>typeof n==='number'&&n>0&&n<0.08).sort((a,b)=>a-b);
  return heights.length?heights[Math.floor(heights.length/2)]!*Number(page.height):null;
}
export function presentWorkspace<T extends FactWorkspace>(workspace:T):T{
  const pageIds=new Set(workspace.pages.map(p=>p.id));
  const pageOrder=new Map(workspace.pages.map(p=>[p.id,p.reviewOrder??p.pageNumber]));
  const readingPosition=(location:NonNullable<ReviewFact['sourceLocations']>[number])=>{
    const rotation=workspace.pages.find(page=>page.id===location.pageId)?.presentation?.rotation;
    const box=location.boxes[0];
    const order=!box?location.order:rotation===90?[box.x,1-box.y-box.height]:rotation===180?[1-box.y-box.height,1-box.x-box.width]:rotation===270?[1-box.x-box.width,box.y]:location.order;
    return {pageNumber:pageOrder.get(location.pageId)??location.pageNumber,order};
  };
  const position=(row:FactWorkspace['subjects'][number])=>{
    // A shared sector/header citation must not move all its route rows above
    // their actual names and printed labels in the source table.
    const identity=row.facts.filter(f=>['name','sourceLabel','label'].includes(f.field)&&
      f.sourceLocations?.some(location=>pageIds.has(location.pageId)));
    return (identity.length?identity:row.facts).flatMap(f=>f.sourceLocations??[])
      .filter(location=>pageIds.has(location.pageId)).map(readingPosition).sort((a,b)=>a.pageNumber-b.pageNumber||compare(a.order,b.order))[0];
  };
  workspace.subjects.sort((a,b)=>{
    if(workspace.reviewGroups?.length){const groups=workspace.reviewGroups;const groupOrder=(key:string|undefined)=>groups.find(g=>g.key===key)?.order??groups.length;
      const difference=groupOrder(a.groupKey)-groupOrder(b.groupKey);if(difference)return difference;}
    const left=position(a),right=position(b);
    return left&&right?left.pageNumber-right.pageNumber||compare(left.order,right.order):left?-1:right?1:0;
  });
  workspace.subjects.forEach((subject,index)=>{subject.rowNumber=index+1;});
  const encountered=[...new Set(workspace.subjects.flatMap(subject=>subject.facts.map(fact=>fact.field)))];
  const preferred=['name','grade','label','sourceLabel','sitStart','sectorName','description','firstAscent'];
  const fields=[...preferred.filter(field=>encountered.includes(field)),...encountered.filter(field=>!preferred.includes(field))];
  workspace.columns=['$subject',...fields].map((field,index)=>({field,letter:columnLetter(index)}));
  workspace.reviewRevision=evidenceHash({runId:workspace.runId,columns:workspace.columns,
    ...(workspace.reviewGroups?{reviewGroups:workspace.reviewGroups}:{}),
    rows:workspace.subjects.map(subject=>({key:subject.key,facts:subject.facts.map(fact=>[fact.key,fact.factSha256,fact.citation.evidenceSha256])}))});
  return workspace;
}
function compare(a:number[],b:number[]):number{for(let i=0;i<Math.max(a.length,b.length);i++){const delta=(a[i]??0)-(b[i]??0);if(delta)return delta;}return 0;}
