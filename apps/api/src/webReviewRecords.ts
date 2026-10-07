import {extractTopoRecords,type SourceUnit,type TopoPage,type TopoRecord} from './topoRecords.js';
import type {WebSourceContext} from './webSourceContext.js';
import {displayText} from './webSourceContext.js';

export function webTableHeading(unit:SourceUnit,units:readonly SourceUnit[]):SourceUnit|undefined{
  const container=(path:unknown)=>String(path??'').split(' > ').reduce((result,part,index,all)=>
    /^(?:section|article)(?::|$)/u.test(part)?all.slice(0,index+1).join(' > '):result,'');
  const scope=container(unit.locator.domPath);if(!scope)return undefined;
  const headings=units.filter(u=>u.pageId===unit.pageId&&u.kind==='place_heading'&&container(u.locator.domPath)===scope);
  return headings.length===1?headings[0]:undefined;
}

/** Tables establish route identity; prose is admitted by the semantic passes. */
export function webReviewRecords(units:readonly SourceUnit[],pages:readonly TopoPage[],context:WebSourceContext):TopoRecord[]{
  const records=extractTopoRecords(units,pages).filter(record=>!['access_note','safety_note'].includes(record.kind));
  for(const record of records)if(['area','sector'].includes(record.kind)){
    delete record.fields.description;delete record.citations.description;
  }
  const byUnit=new Map(units.map(unit=>[unit.key,unit]));
  for(const route of records.filter(r=>['sport_route','boulder_problem','multipitch_route'].includes(r.kind)&&!r.fields.sectorName)){
    const unit=byUnit.get(route.sourceUnitKey)!,heading=webTableHeading(unit,units);
    if(!heading)continue;
    const cite={sourceUnitKey:heading.key,pageId:heading.pageId,sourceText:heading.rawText,locator:heading.locator};
    route.fields.sourceScope=heading.rawText;route.citations.sourceScope=cite;
    const pageContext=context.pages.find(p=>p.pageId===unit.pageId)!;
    if(pageContext.role==='index'){
      route.fields.areaName='';route.citations.areaName=cite;
      delete route.fields.parentAreaRecordKey;delete route.citations.parentAreaRecordKey;
    }
    const linkedFamilies=new Set(pageContext.links.filter(l=>displayText(l.scopeHeading)===displayText(heading.rawText))
      .flatMap(l=>context.pages.filter(p=>pages.find(page=>page.id===p.pageId)?.sourceUrl===l.url).map(p=>p.familyKey)));
    const candidates=records.filter(r=>r.kind===route.kind&&r.fields.sectorName&&r.fields.name===route.fields.name&&r.fields.label===route.fields.label&&
      linkedFamilies.has(context.pages.find(p=>p.pageId===byUnit.get(r.sourceUnitKey)?.pageId)!.familyKey)&&
      (r.fields.name!=='?'||r.fields.grade===route.fields.grade&&r.fields.firstAscent===route.fields.firstAscent));
    const identities=new Set(candidates.map(r=>JSON.stringify([r.fields.areaName,r.fields.sectorName,r.fields.name,r.fields.label])));
    if(identities.size!==1)continue;
    candidates.sort((a,b)=>context.pages.find(p=>p.pageId===byUnit.get(a.sourceUnitKey)?.pageId)!.order-
      context.pages.find(p=>p.pageId===byUnit.get(b.sourceUnitKey)?.pageId)!.order);
    const target=candidates.find(r=>context.pages.find(p=>p.pageId===byUnit.get(r.sourceUnitKey)?.pageId)?.language===pageContext.language)??candidates[0]!;
    const targetContext=context.pages.find(p=>p.pageId===byUnit.get(target.sourceUnitKey)?.pageId)!;
    for(const field of ['areaName','sectorName','subsectorName','parentAreaRecordKey','parentSectorRecordKey'])if(target.fields[field]!==undefined){
      route.fields[field]=target.fields[field];route.citations[field]=target.citations[field]!;
    }
    route.fields.webIdentityFamilyKey=targetContext.familyKey;route.citations.webIdentityFamilyKey=cite;
    route.fields.webReviewGroupKey=targetContext.groupKey;route.citations.webReviewGroupKey=cite;
  }
  for(const record of records.filter(r=>['sport_route','boulder_problem','multipitch_route','sector'].includes(r.kind))){
    const pageId=byUnit.get(record.sourceUnitKey)?.pageId,page=context.pages.find(p=>p.pageId===pageId);
    if(!page)continue;
    const overview=context.pages.find(p=>p.groupKey===page.groupKey&&p.role==='overview'&&p.language===page.language)??
      context.pages.find(p=>p.groupKey===page.groupKey&&p.role==='overview');
    const parent=overview&&records.find(r=>r.kind==='area'&&byUnit.get(r.sourceUnitKey)?.pageId===overview.pageId&&r.fields.name===record.fields.areaName);
    if(parent){record.fields.parentAreaRecordKey=parent.key;record.citations.parentAreaRecordKey=parent.citations.name!;}
  }
  return records;
}
