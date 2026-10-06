import {columnLetter,type ReviewFact,type FactWorkspace} from '@topomare/rockingest-core';
import {evidenceHash} from './evidenceReviewStore.js';

type Row=Record<string,any>;
type Box={x:number;y:number;width:number;height:number};
const obj=(value:unknown):Row=>value&&typeof value==='object'&&!Array.isArray(value)?value as Row:{};
const array=(value:unknown):Row[]=>Array.isArray(value)?value.map(obj):[];
const normalized=(value:unknown)=>String(value??'').normalize('NFC').replace(/\s+/gu,' ').trim();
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
  const readingPosition=(location:NonNullable<ReviewFact['sourceLocations']>[number])=>{
    const rotation=workspace.pages.find(page=>page.id===location.pageId)?.presentation?.rotation;
    const box=location.boxes[0];
    const order=!box?location.order:rotation===90?[box.x,1-box.y-box.height]:rotation===180?[1-box.y-box.height,1-box.x-box.width]:rotation===270?[1-box.x-box.width,box.y]:location.order;
    return {pageNumber:location.pageNumber,order};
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
    const left=position(a),right=position(b);
    return left&&right?left.pageNumber-right.pageNumber||compare(left.order,right.order):left?-1:right?1:0;
  });
  workspace.subjects.forEach((subject,index)=>{subject.rowNumber=index+1;});
  const encountered=[...new Set(workspace.subjects.flatMap(subject=>subject.facts.map(fact=>fact.field)))];
  const preferred=['name','grade','label','sourceLabel','sitStart','sectorName','description','firstAscent'];
  const fields=[...preferred.filter(field=>encountered.includes(field)),...encountered.filter(field=>!preferred.includes(field))];
  workspace.columns=['$subject',...fields].map((field,index)=>({field,letter:columnLetter(index)}));
  workspace.reviewRevision=evidenceHash({runId:workspace.runId,columns:workspace.columns,
    rows:workspace.subjects.map(subject=>({key:subject.key,facts:subject.facts.map(fact=>[fact.key,fact.factSha256,fact.citation.evidenceSha256])}))});
  return workspace;
}
function compare(a:number[],b:number[]):number{for(let i=0;i<Math.max(a.length,b.length);i++){const delta=(a[i]??0)-(b[i]??0);if(delta)return delta;}return 0;}
