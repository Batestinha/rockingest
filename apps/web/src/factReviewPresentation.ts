import {TopoGeometrySchema,type FactWorkspace,type ReviewFact,type SourceFactSubject} from '@topomare/rockingest-core';

export function pageInterpretationMessage(pages:FactWorkspace['pages']):string|undefined {
  const states=pages.map(page=>page.interpretation?.state);
  if(states.includes('waiting'))return 'This page is not fully interpreted. Rockingest will retry automatically.';
  if(states.includes('repairing'))return 'Correcting an interpretation that did not match this page. Facts are not yet complete.';
  if(states.includes('verifying'))return 'Checking the extracted meaning against this page. Facts are not yet complete.';
  if(states.some(state=>state==='pending'||state==='processing'))return 'Reading this page, including its maps and images. Facts are not yet complete.';
  return undefined;
}

export const fieldLabel=(value:string)=>value==='parent'||value==='subject_relation'?'Belongs to':value==='spatial_observation'?'Location':value==='source_label'?'Source number':value==='climb_reference'?'Classic problem':value==='topo_line'?'Topo line':value==='topo_reference'?'Topo reference':
  // Fields named after a source heading (source_legendas_escalada_tradicional) show only that heading.
  value.startsWith('source_')&&value.length>7?value.slice(7).replace(/_/gu,' ').replace(/^./u,char=>char.toUpperCase()):value.replace(/([a-z])([A-Z])/gu,'$1 $2').replace(/_/gu,' ').replace(/^./u,char=>char.toUpperCase());
export const factFieldLabel=(fact:ReviewFact)=>fact.field==='subject_relation'&&fact.value&&typeof fact.value==='object'&&'relation' in fact.value&&fact.value.relation==='climb_reference'?'Linked climb':typeof fact.citation.locator.sourceField==='string'?fact.citation.locator.sourceField:fieldLabel(fact.field);
export function evidenceQuote(fact:ReviewFact,citation:ReviewFact['citation']):string {
  const value=fact.value;
  if(fact.field!=='climb_reference'||!value||typeof value!=='object'||!('summary' in value)||
      typeof value.summary!=='string'||citation.locator.evidenceKind==='visual')return citation.sourceText;
  const quote=value.summary.replace(/\s+/gu,' ').trim();
  return quote&&citation.sourceText.replace(/\s+/gu,' ').trim().includes(quote)?quote:citation.sourceText;
}
export const valueText=(value:unknown):string=>value===null?'—':typeof value==='object'&&'type' in value&&value.type==='topo_feature'?
  [String((value as Record<string,unknown>).label??''),String((value as Record<string,unknown>).meaning??'')].filter(Boolean).join(' · '):
  typeof value==='object'&&'type' in value&&value.type==='source_alternatives'?
    [...(Array.isArray((value as Record<string,unknown>).alternatives)?((value as Record<string,unknown>).alternatives as {value:unknown}[]).map(item=>valueText(item.value)):[]),
      String((value as Record<string,unknown>).explanation??'')].filter(Boolean).join(' · '):
  typeof value==='object'&&'subjectKey' in value&&'name' in value?('summary' in value&&typeof value.summary==='string'?value.summary:String(value.name)):typeof value==='object'?Array.isArray(value)?value.map(valueText).join(', '):
  Object.entries(value as Record<string,unknown>).map(([key,item])=>`${fieldLabel(key)}: ${valueText(item)}`).join('; '):String(value);
export function subjectTitle(subject:SourceFactSubject):string {
  if(subject.sourceLabel!==undefined)return subject.name;
  for(const field of ['name','heading','label']){
    const value=subject.facts.find(fact=>fact.field===field)?.value;
    if((typeof value==='string'&&value.trim())||typeof value==='number')return String(value);
  }
  return subject.name!=='Unnamed subject'?subject.name:`${fieldLabel(subject.kind)} ${subject.rowNumber??''}`.trim();
}
const primary=new Set(['spatial_observation','climbing_discipline','name','heading','grade','label','sourceLabel','sitStart','text','description','sectorNumber','map_position','topo_line','topo_reference','visual_description','climb_reference','access','hazard','history','protection','first_ascent']);
const areaKinds=new Set(['area','sector','place']);
const identity=new Set(['name','parent','subject_relation','source_label']);
export const narrativeField=(field:string)=>['text','description','access','hazard','history','protection','first_ascent','visual_description'].includes(field)||field.startsWith('source_')&&field!=='source_label';
// How a place connects to the rest of the source, not climbing information. These follow
// the place's approval and stay out of the way, unless a check found something about them.
const BOOKKEEPING=new Set(['subject_relation','parent','source_label','map_position','topo_feature']);
export const isBookkeeping=(fact:ReviewFact)=>BOOKKEEPING.has(fact.field)&&!fact.uncertain&&!fact.verificationNote&&!fact.removed&&!Object.hasOwn(fact,'previousValue');
// The order a guidebook prints an entry in: what it is, how hard, what it is like, then what to know.
const PRINTED_ORDER=['name','source_name','source_nome','heading','label','grade','source_grade','quality','source_stars','climbing_discipline','status',
  'description','text','access','hazard','protection','history'];
const AFTER_PRINTED=PRINTED_ORDER.length,LAST=new Set(['first_ascent','opened_by','opened_at','spatial_observation','topo_line','topo_reference','climb_reference']);
const printedRank=(fact:ReviewFact)=>{const rank=PRINTED_ORDER.indexOf(fact.field);return rank>=0?rank:LAST.has(fact.field)?AFTER_PRINTED+1:AFTER_PRINTED;};
/** Stable, so facts of equal rank keep the order they arrived in. */
export const printedOrder=(facts:ReviewFact[])=>[...facts].sort((a,b)=>printedRank(a)-printedRank(b));
export function rowFields(subject:SourceFactSubject):{primary:ReviewFact[];secondary:ReviewFact[];bookkeeping:ReviewFact[]} {
  const prominent=(fact:ReviewFact)=>primary.has(fact.field)||Boolean(fact.uncertain)||areaKinds.has(subject.kind)&&!identity.has(fact.field);
  const bookkeeping=subject.facts.filter(isBookkeeping),shown=subject.facts.filter(fact=>!isBookkeeping(fact));
  const main=printedOrder(shown.filter(prominent));
  return {primary:main.length?main:shown.slice(0,3),secondary:main.length?shown.filter(f=>!prominent(f)):shown.slice(3),bookkeeping};
}
export type QuarterTurn=0|90|180|270;
export type Box={x:number;y:number;width:number;height:number};
export function mergedEvidenceBoxes(boxes:(Box&{pageId:string})[]):(Box&{pageId:string})[] {
  const result:(Box&{pageId:string})[]=[];
  for(const box of boxes){
    let merged={...box},index=0;
    while(index<result.length){
      const other=result[index]!;
      if(other.pageId===merged.pageId&&Math.min(other.x+other.width,merged.x+merged.width)>Math.max(other.x,merged.x)&&
        Math.min(other.y+other.height,merged.y+merged.height)>Math.max(other.y,merged.y)){
        const x=Math.min(other.x,merged.x),y=Math.min(other.y,merged.y);
        merged={pageId:merged.pageId,x,y,width:Math.max(other.x+other.width,merged.x+merged.width)-x,
          height:Math.max(other.y+other.height,merged.y+merged.height)-y};
        result.splice(index,1);index=0;
      }else index++;
    }
    result.push(merged);
  }
  return result;
}
/**
 * Printed markings to draw over a page for these facts. A box geometry on a text fact
 * only repeats its verified region, which is often looser than the words: Baía's
 * "3 minutes from the parking" cites a "WALKING TIME" box that also covers two lines of
 * classic problems. Once such a fact has a highlight here, that highlight is the evidence.
 * Lines, points, polygons and the boxes of real topo features are markings in themselves.
 */
export function markedGeometry(facts:ReviewFact[],pageId:string|undefined) {
  return facts.flatMap(item=>{
    const value=item.value as {type?:unknown}|null;
    const printed=value?.type!=='topo_feature'&&Boolean(item.sourceLocations?.some(location=>location.pageId===pageId&&location.boxes.length));
    return [item.citation,...item.supportingCitations??[]].filter(citation=>citation.pageId===pageId).flatMap(citation=>{
      const result=TopoGeometrySchema.safeParse(citation.locator.featureGeometry);
      return result.success&&!(printed&&result.data.type==='box')?[result.data]:[];
    });
  });
}
export function rotatedBox(box:Box,rotation:number):Box {
  switch(rotation){
    case 90:return {x:1-box.y-box.height,y:box.x,width:box.height,height:box.width};
    case 180:return {x:1-box.x-box.width,y:1-box.y-box.height,width:box.width,height:box.height};
    case 270:return {x:box.y,y:1-box.x-box.width,width:box.height,height:box.width};
    default:return box;
  }
}
export function imageTransform(width:number,height:number,rotation:number):string {
  return rotation===90?`translate(${height}px,0) rotate(90deg)`:rotation===180?`translate(${width}px,${height}px) rotate(180deg)`:
    rotation===270?`translate(0,${width}px) rotate(270deg)`:'none';
}
export function readableScale(textHeight:number|null|undefined,width:number,viewportWidth:number):number {
  return Math.max(.1,Math.min(8,textHeight&&textHeight>0?16/textHeight:Math.max(1,viewportWidth/width)));
}
