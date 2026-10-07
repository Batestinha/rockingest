import {evidenceHash} from './evidenceReviewStore.js';
import {enumerateTopoUnits,verifyTopoRecords,type TopoPage,type TopoRecord} from './topoRecords.js';
import {compareTopoPasses,type TopoModelPass} from './topoSourceVerifier.js';
import {displayText,WEB_REVIEW_RECIPE,type WebSourceContext} from './webSourceContext.js';
import {provisionalWebContext,type WebContextPassage} from './webSemantics.js';
import {webReviewRecords} from './webReviewRecords.js';

type Row=Record<string,any>;
export type RawFactSubject={key:string;kind:string;fields:Row;citations:Row;allCitations?:Row;page:Row;
  uncertain:boolean;legacy:Row|null;ready:boolean;groupKey?:string;placeKey?:string;alternatives?:Record<string,{value:unknown;citation:Row}[]>};
const canonical=(v:unknown)=>typeof v==='string'?displayText(v):v;
const routeKinds=new Set(['sport_route','boulder_problem','multipitch_route']);

/** Only source-established page families and unambiguous printed identities
 * may combine. Grade equality or a reused diagram number alone is insufficient. */
export function combineWebSubjects(subjects:RawFactSubject[],context:WebSourceContext):RawFactSubject[]{
  const pageContext=new Map(context.pages.map(p=>[p.pageId,p]));
  const groups=new Map<string,RawFactSubject[]>();
  for(const subject of subjects){
    const page=pageContext.get(String(subject.page.id));if(!page)continue;
    const name=displayText(subject.fields.name),label=displayText(subject.fields.label);
    const groupKey=String(subject.fields.webReviewGroupKey??page.groupKey),familyKey=String(subject.fields.webIdentityFamilyKey??page.familyKey);
    const placeKey=evidenceHash({group:groupKey,area:displayText(subject.fields.areaName),sector:displayText(subject.fields.sectorName)});
    const identity=routeKinds.has(subject.kind)&&name&&name!=='?'?{family:familyKey,placeKey,name,label}:
      ['area','sector'].includes(subject.kind)&&name?{group:page.groupKey,name,area:displayText(subject.fields.areaName)}:
      // Repeated pagination prose can combine only when the exact scope and text agree.
      ['access_note','safety_note'].includes(subject.kind)?{family:page.familyKey,placeKey,text:displayText(subject.fields.text),scope:subject.fields.temporalScope}:
      {unit:subject.key};
    const key=evidenceHash({recipe:WEB_REVIEW_RECIPE,kind:subject.kind,identity});
    groups.set(key,[...(groups.get(key)??[]),{...subject,groupKey,placeKey}]);
  }
  const result:RawFactSubject[]=[];
  for(const [key,members] of groups){
    members.sort((a,b)=>Number(Boolean(a.fields.webIdentityFamilyKey))-Number(Boolean(b.fields.webIdentityFamilyKey))||pageContext.get(String(a.page.id))!.order-pageContext.get(String(b.page.id))!.order||a.key.localeCompare(b.key));
    const primary=members[0]!;
    // Repeated route names/labels within a language are ambiguous, even if grades match.
    const languages=members.filter(m=>!m.fields.webIdentityFamilyKey).map(m=>pageContext.get(String(m.page.id))!.language);
    if(routeKinds.has(primary.kind)&&new Set(languages).size!==languages.length){
      result.push(...members.map(m=>({...m,key:evidenceHash({identity:key,unit:m.key}),uncertain:true})));continue;
    }
    const combined:RawFactSubject={...primary,key,fields:{...primary.fields},citations:{...primary.citations},allCitations:{},alternatives:{},
      ready:members.every(m=>m.ready),uncertain:members.some(m=>m.uncertain)};
    for(const field of [...new Set(members.flatMap(m=>Object.keys(m.fields)))]){
      const values=members.filter(m=>Object.hasOwn(m.fields,field));
      const first=values[0]!;combined.fields[field]=first.fields[field];combined.citations[field]=first.citations[field]??Object.values(first.citations)[0];
      const citations=values.map(m=>m.citations[field]??Object.values(m.citations)[0]).filter(Boolean);
      combined.allCitations![field]=[...new Map(citations.map(c=>[evidenceHash(c),c])).values()].sort((a,b)=>evidenceHash(a).localeCompare(evidenceHash(b)));
      // Internal record keys differ across citations by design; the review uses stable place identities.
      if(['parentAreaRecordKey','parentSectorRecordKey','sourceColumns'].includes(field))continue;
      const differing=values.filter(m=>evidenceHash(canonical(m.fields[field]))!==evidenceHash(canonical(first.fields[field])));
      if(differing.length){combined.alternatives![field]=differing.map(m=>({value:m.fields[field],citation:m.citations[field]}));}
    }
    result.push(combined);
  }
  return result;
}

/** Progressive reads use the same verifier and immutable pass bindings as final
 * materialization. A partly processed group cannot inherit candidate readiness. */
export function projectWebFacts(input:{pages:Row[];context:WebSourceContext;job?:Row;passes:TopoModelPass[]}):{
  subjects:RawFactSubject[];context:WebContextPassage[];issues:Row[];verifiedGroupKeys:string[]
}{
  const pages:TopoPage[]=input.pages.map(p=>({id:String(p.id),pageNumber:Number(p.page_number),sourceUrl:p.source_url,
    sourceTitle:p.source_title,text:p.text_content,artifact:p.artifact,
    rawSha256:input.job?.input_json?.pages?.find((item:Row)=>item.id===p.id)?.rawSha256??null}));
  const units=enumerateTopoUnits(pages),base=webReviewRecords(units,pages,input.context),records:TopoRecord[]=[];
  const context:WebContextPassage[]=[],issues:Row[]=[],verifiedGroupKeys:string[]=[];
  const job=input.job,validJob=job?.input_json?.recipe===WEB_REVIEW_RECIPE&&job.input_json.contextSha256===input.context.sha256&&job.inventory_sha256===evidenceHash(units);
  for(const group of input.context.groups){
    const groupPages=pages.filter(p=>group.pageIds.includes(p.id)),groupUnits=units.filter(u=>group.pageIds.includes(u.pageId));
    const groupRecords=base.filter(r=>groupUnits.some(u=>u.key===r.sourceUnitKey));
    const complete=validJob&&group.pageIds.every(id=>['extraction','source_census'].every(kind=>input.passes.some(p=>p.source_page_id===id&&p.pass_kind===kind)));
    if(!complete){records.push(...groupRecords);context.push(...provisionalWebContext(groupPages,groupUnits));continue;}
    const comparison=compareTopoPasses({units,records:groupRecords,pages:groupPages,passes:input.passes,
      sourceSha256:job.source_sha256,sourceEvidenceSha256:job.source_evidence_sha256,runSha256:job.run_sha256,
      inventorySha256:job.inventory_sha256,imageSha256ByPage:Object.fromEntries(job.input_json.pages.map((p:Row)=>[p.id,p.imageSha256])),
      webContext:{...input.context,issues:input.context.issues.filter(i=>group.pageIds.includes(i.pageId))}});
    const receipt=verifyTopoRecords(units,[...base.filter(r=>!groupUnits.some(u=>u.key===r.sourceUnitKey)),...comparison.records],{actualPageCount:groupPages.length,captureComplete:true,sourceReadable:true,pages:groupPages,
      independentSourceCheckPassed:comparison.issues.length===0,externalIssues:comparison.issues,
      assessedPageImages:comparison.assessments.filter(a=>a.decision!=='unresolved').map(a=>a.pageId),
      semanticWebPageIds:pages.map(p=>p.id),confirmedEmptyPageIds:comparison.confirmedEmptyPageIds});
    const failures=receipt.issues.filter(i=>i.code!=='no_route_rows'&&i.code!=='orphan_source_unit'&&
      (!i.sourceUnitKey||groupUnits.some(u=>u.key===i.sourceUnitKey))&&
      (!i.recordKey||groupRecords.some(r=>r.key===i.recordKey)||comparison.records.some(r=>r.key===i.recordKey)));
    issues.push(...failures);
    if(!failures.length)verifiedGroupKeys.push(group.key);
    records.push(...comparison.records);
    const classified=new Set(comparison.context.map(c=>c.sourceUnitKey));
    context.push(...comparison.context,...provisionalWebContext(groupPages,groupUnits).filter(c=>!classified.has(c.sourceUnitKey)&&
      failures.some(i=>i.sourceUnitKey===c.sourceUnitKey||!i.sourceUnitKey)));
  }
  const byUnit=new Map(units.map(u=>[u.key,u])),pageMap=new Map(input.pages.map(p=>[String(p.id),p]));
  const subjects=records.flatMap(record=>{
    const unit=byUnit.get(record.sourceUnitKey),page=unit&&pageMap.get(unit.pageId);if(!page)return [];
    const group=input.context.pages.find(p=>p.pageId===page.id)?.groupKey;
    return [{key:record.key,kind:record.kind,fields:{...record.fields,kind:record.kind},citations:record.citations,page,
      uncertain:false,legacy:null,ready:Boolean(group&&verifiedGroupKeys.includes(group))}];
  });
  return {subjects:combineWebSubjects(subjects,input.context),context,issues,verifiedGroupKeys};
}
