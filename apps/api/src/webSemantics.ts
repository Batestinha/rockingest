import {z} from 'zod';
import {evidenceHash} from './evidenceReviewStore.js';
import type {SourceUnit,TopoIssue,TopoPage,TopoRecord} from './topoRecords.js';
import {displayText} from './webSourceContext.js';

export const WebSemanticSchema=z.array(z.object({sourceUnitKey:z.string().regex(/^[a-f0-9]{64}$/u),
  contextKind:z.enum(['description','history','narrative','none']),
  notes:z.array(z.object({kind:z.enum(['access_note','safety_note']),text:z.string().min(1).max(16000),
    placeName:z.string().max(300),temporalScope:z.enum(['operational','historical']),rationale:z.string().min(1).max(1200)}).strict()).max(100)
}).strict()).max(2000);
export type WebSemantics=z.infer<typeof WebSemanticSchema>;
export type WebContextPassage={key:string;sourceUnitKey:string;pageId:string;kind:'description'|'history'|'narrative';heading:string;text:string;verified:boolean};
const object=(v:unknown):Record<string,any>=>v&&typeof v==='object'&&!Array.isArray(v)?v as Record<string,any>:{};

export function webTextUnits(units:readonly SourceUnit[]):SourceUnit[]{
  const prose=units.filter(u=>u.kind==='text_region'&&!u.columns&&displayText(u.rawText));
  // Section bodies and their constituent DOM blocks describe the same evidence.
  return prose.filter((unit,index)=>!prose.some((other,at)=>at!==index&&other.pageId===unit.pageId&&
    (displayText(other.rawText).length>displayText(unit.rawText).length||at<index&&displayText(other.rawText)===displayText(unit.rawText))&&
    displayText(other.rawText).includes(displayText(unit.rawText))));
}
type NoteSpan=Pick<WebSemantics[number]['notes'][number],'kind'|'placeName'|'temporalScope'>&{text:string;start:number;end:number};
function normalizedNotes(entry:WebSemantics[number],rawText:string):NoteSpan[]|null{
  const source=displayText(rawText),spans:NoteSpan[]=[];
  for(const note of entry.notes){
    const text=displayText(note.text),start=source.indexOf(text);
    if(!text||start<0||source.indexOf(text,start+1)>=0)return null;
    spans.push({kind:note.kind,placeName:displayText(note.placeName),temporalScope:note.temporalScope,
      text,start,end:start+text.length});
  }
  const scope=(note:NoteSpan)=>evidenceHash({kind:note.kind,placeName:note.placeName,temporalScope:note.temporalScope});
  spans.sort((a,b)=>scope(a).localeCompare(scope(b))||a.start-b.start);
  const merged:NoteSpan[]=[];
  for(const span of spans){
    const prior=merged.at(-1);
    if(prior&&scope(prior)===scope(span)){
      // Repeated/overlapping claims remain invalid. Only a whitespace boundary
      // between equivalent, independently source-proven spans is immaterial.
      if(span.start<prior.end)return null;
      if(!source.slice(prior.end,span.start).trim()){
        prior.end=span.end;prior.text=source.slice(prior.start,span.end);continue;
      }
    }
    merged.push({...span});
  }
  return merged;
}

/** The two agents classify the same raw spans independently. Literal matching
 * proves provenance only; it does not supply a semantic verdict. */
export function verifyWebSemantics(page:TopoPage,units:readonly SourceUnit[],extracted:unknown,census:unknown):{
  records:TopoRecord[];context:WebContextPassage[];issues:TopoIssue[];dispositions:WebSemantics
}{
  const records:TopoRecord[]=[],context:WebContextPassage[]=[],issues:TopoIssue[]=[];
  const a=WebSemanticSchema.safeParse(extracted),b=WebSemanticSchema.safeParse(census);
  const fail=(code:string,message:string,key?:string)=>issues.push({code,pageId:page.id,message,...(key?{sourceUnitKey:key}:{})});
  if(!a.success||!b.success){fail('source_census_semantics','Both source-bound semantic passes are required');return {records,context,issues,dispositions:[]};}
  const expected=webTextUnits(units),keys=new Set(expected.map(u=>u.key));
  for(const [kind,entries] of [['extraction',a.data],['census',b.data]] as const){
    const seen=new Set<string>();for(const entry of entries){if(!keys.has(entry.sourceUnitKey)||seen.has(entry.sourceUnitKey))fail('source_census_semantics',`${kind} repeated or invented a text region`,entry.sourceUnitKey);seen.add(entry.sourceUnitKey);}
    for(const key of keys)if(!seen.has(key))fail('source_census_semantics',`${kind} omitted a text region`,key);
  }
  for(const unit of expected){
    const left=a.data.find(s=>s.sourceUnitKey===unit.key),right=b.data.find(s=>s.sourceUnitKey===unit.key);
    if(!left||!right)continue;
    const leftNotes=normalizedNotes(left,unit.rawText),rightNotes=normalizedNotes(right,unit.rawText);
    if(!leftNotes||!rightNotes){fail('source_census_semantics','Both passes must cite unique retained note spans without repetition',unit.key);continue;}
    const agreement=left.contextKind===right.contextKind&&evidenceHash(leftNotes)===evidenceHash(rightNotes);
    if(!agreement){fail('source_census_semantics','Independent classifications disagree about relevance, scope or place',unit.key);continue;}
    if(left.contextKind!=='none')context.push({key:evidenceHash({unit:unit.key,kind:left.contextKind}),sourceUnitKey:unit.key,pageId:page.id,
      kind:left.contextKind,heading:String(unit.fieldHints?.sectionHeading??''),text:unit.rawText,verified:true});
    for(const note of leftNotes){
      const text=displayText(note.text),source=displayText(unit.rawText),at=source.indexOf(text);
      if(at<0||source.indexOf(text,at+1)>=0){fail('source_census_semantics','Note must cite a unique retained text span',unit.key);continue;}
      if(note.temporalScope==='historical'){
        if(!context.some(c=>c.sourceUnitKey===unit.key))context.push({key:evidenceHash({unit:unit.key,kind:'history'}),sourceUnitKey:unit.key,pageId:page.id,
          kind:'history',heading:String(unit.fieldHints?.sectionHeading??''),text:unit.rawText,verified:true});
        continue;
      }
      const heading=String(unit.fieldHints?.sectionHeading??''),locator={...unit.locator,semanticRecipe:'web-semantic-review-v1',
        normalizedTextStart:at,normalizedTextEnd:at+text.length};
      const cite={sourceUnitKey:unit.key,pageId:page.id,sourceText:text,locator};
      const headingUnit=units.find(u=>u.pageId===page.id&&u.kind==='place_heading'&&u.rawText===heading);
      const placeUnit=units.find(u=>u.pageId===page.id&&u.kind==='place_heading'&&u.rawText===note.placeName);
      if(note.placeName&&!placeUnit&&!source.includes(displayText(note.placeName))){fail('source_census_semantics','Note has an unsupported place scope',unit.key);continue;}
      const fields:Record<string,unknown>={text,temporalScope:'source_guidance',...(heading?{heading}:{}),...(note.placeName?{areaName:note.placeName}:{})};
      const citations:TopoRecord['citations']=Object.fromEntries(Object.keys(fields).map(k=>[k,cite]));
      if(heading)citations.heading={sourceUnitKey:(headingUnit??unit).key,pageId:page.id,sourceText:(headingUnit??unit).rawText,locator:(headingUnit??unit).locator};
      if(placeUnit)citations.areaName={sourceUnitKey:placeUnit.key,pageId:page.id,sourceText:placeUnit.rawText,locator:placeUnit.locator};
      records.push({key:evidenceHash({unit:unit.key,kind:note.kind,text}),kind:note.kind,sourceUnitKey:unit.key,fields,
        citations,extraction:'codex'});
    }
  }
  return {records,context,issues,dispositions:a.data};
}

/** Before verification, prose stays visible as source context, never as an
 * approvable approach/hazard. The model may later extract precise note spans. */
export function provisionalWebContext(pages:readonly TopoPage[],units:readonly SourceUnit[]):WebContextPassage[]{
  return webTextUnits(units).map(unit=>{
    const page=pages.find(p=>p.id===unit.pageId),heading=String(unit.fieldHints?.sectionHeading??'');
    const history=/\b(?:history|hist[oó]ria)\b/iu.test(`${page?.sourceUrl??''} ${heading}`);
    return {key:evidenceHash({unit:unit.key,context:true}),sourceUnitKey:unit.key,pageId:unit.pageId,
      kind:history?'history':object(page?.artifact).sections?.some((s:any)=>s.headingLevel===1&&s.heading===heading)?'description':'narrative',
      heading,text:unit.rawText,verified:false};
  });
}
