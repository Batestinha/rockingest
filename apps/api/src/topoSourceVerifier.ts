import {z} from 'zod';
import {evidenceHash} from './evidenceReviewStore.js';
import {isMapAnnotation,type SourceUnit,type TopoIssue,type TopoPage,type TopoRecord} from './topoRecords.js';
import {matchesRenderedHtmlNote} from './topoHtmlText.js';
import {WebSemanticSchema,verifyWebSemantics,type WebContextPassage} from './webSemantics.js';
import {WEB_REVIEW_RECIPE,type WebSourceContext} from './webSourceContext.js';

const Hash=z.string().regex(/^[a-f0-9]{64}$/u);
const Id=z.string().uuid();
const Fields=z.record(z.unknown());
const Region=z.object({regionKey:z.string().min(1),decision:z.enum(['cited_labels','no_route_labels','unlinked_labels','unresolved']),
  labels:z.array(z.string())}).strict();
const Extraction=z.object({observations:z.array(z.object({sourceUnitKey:Hash,kind:z.string().min(1),
  fields:Fields}).strict()),imageRegions:z.array(Region),semantics:WebSemanticSchema.optional()}).strict();
const Census=z.object({rows:z.array(z.object({ordinal:z.number().int().nonnegative(),fields:Fields}).strict()),
  headings:z.array(z.string()),notes:z.array(z.object({heading:z.string(),text:z.string()}).strict()),
  imageRegions:z.array(Region),semantics:WebSemanticSchema.optional()}).strict();
const Envelope=z.object({schemaVersion:z.union([z.literal(1),z.literal(2)]),recipe:z.string().optional(),contextSha256:Hash.optional(),pageId:Id,sourceEvidenceSha256:Hash,
  sourceSha256:Hash,runSha256:Hash,
  inventorySha256:Hash,imageSha256:Hash,result:z.unknown()}).strict();
export interface TopoModelPass { id:string;source_page_id:string;pass_kind:string;pass_number:number;
  source_evidence_sha256:string;source_sha256:string;run_sha256:string;
  inventory_sha256:string;image_sha256:string;raw_sha256:string|null;
  model:string;reasoning_effort:string;output_json:unknown;output_sha256:string;
  agent_call_id?:string|null;controller_verified?:boolean|null }
export interface TopoImageAssessment {pageId:string;imageSha256:string;regionKey:string;
  decision:'cited_labels'|'no_route_labels'|'unresolved'|'unlinked_labels';labels:string[];sourcePassId:string|null;
  humanCorrectionId?:string;sourceAssetSha256?:string}

function capturedRegionAssetSha256(page:TopoPage,regionKey:string):string|undefined {
  const artifact=page.artifact as {source?:{kind?:unknown};imageRegions?:unknown};
  if(artifact.source?.kind!=='web_snapshot'||!Array.isArray(artifact.imageRegions))return undefined;
  const index=Number(regionKey);
  if(!Number.isSafeInteger(index)||index<0||String(index)!==regionKey)return undefined;
  const region=artifact.imageRegions[index];
  if(!region||typeof region!=='object'||Array.isArray(region))return undefined;
  const value=region as Record<string,unknown>,sha=value.sha256,path=value.archiveStoragePath;
  if(typeof sha!=='string'||!Hash.safeParse(sha).success||
    path!==`blobs/sha256/${sha.slice(0,2)}/${sha}`)return undefined;
  return sha;
}

const routeKinds=new Set(['sport_route','boulder_problem','multipitch_route']);
const comparableFields=['name','grade','label','sectorName','areaName','subsectorName','type','style',
  'firstAscent','description','quality','rockType','openedDate','boltConditions','rebolted',
  'sitStart','classification','safetyWarnings'] as const;
const printedPdfFields=['name','grade','label','sectorName','description','firstAscent',
  'sitStart','classification','safetyWarnings'] as const;
// Display whitespace is comparison-only; records keep the source values.
function printedColumns(value:unknown):unknown {
  if(!Array.isArray(value))return null;
  const columns=[];
  for(const item of value) {
    if(!item||typeof item!=='object'||Array.isArray(item))return null;
    const column=item as Record<string,unknown>;
    if(!Number.isSafeInteger(column.columnIndex)||Number(column.columnIndex)<0||
      typeof column.header!=='string'||typeof column.rawValue!=='string'||
      Object.keys(column).some(key=>!['columnIndex','header','rawValue','domPath'].includes(key))||
      column.domPath!==undefined&&typeof column.domPath!=='string')return null;
    columns.push({columnIndex:column.columnIndex,header:displayText(column.header),
      rawValue:displayText(column.rawValue)});
  }
  return columns;
}
function observedWebColumns(value:unknown,source:NonNullable<SourceUnit['columns']>):unknown {
  if(!Array.isArray(value)||value.length!==source.length)return null;
  if(value.every(item=>item&&typeof item==='object'&&!Array.isArray(item)&&
    ['header,value','header,rawValue'].includes(Object.keys(item).sort().join(','))&&
    typeof item.header==='string'&&
    typeof (Object.hasOwn(item,'value')?item.value:item.rawValue)==='string'))
    return printedColumns(value.map((item,index)=>({columnIndex:source[index]!.columnIndex,
      header:item.header as string,rawValue:(Object.hasOwn(item,'value')?item.value:item.rawValue) as string})));
  return printedColumns(value);
}
function same(a:unknown,b:unknown):boolean{
  return a!==undefined&&b!==undefined&&evidenceHash(a)===evidenceHash(b);
}
function displayText(value:string):string {return value.replace(/[\s\u200b]+/gu,' ').trim();}
function sameDisplayField(observed:unknown,printed:unknown):boolean {
  return typeof observed==='string'&&typeof printed==='string'?
    displayText(observed)===displayText(printed):same(observed,printed);
}
function samePdfField(field:string,observed:unknown,printed:unknown):boolean {
  // A wrapped PDF paragraph can be transcribed with its visible line break.
  // Keep names, labels, grades, punctuation and accents exact.
  if(['description','firstAscent'].includes(field)&&
    typeof observed==='string'&&typeof printed==='string') {
    const wrapped=(value:string)=>value.replace(/[ \t\r\n\f]+/gu,' ').trim();
    return wrapped(observed)===wrapped(printed);
  }
  return same(observed,printed);
}
function sameDisplayHeadings(observed:string[],printed:string[]):boolean {
  return same(observed.map(displayText),printed.map(displayText));
}
function samePdfHeadings(observed:string[],units:readonly SourceUnit[]):boolean {
  const required=units.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText);
  const context=units.filter(unit=>unit.kind==='text_region'&&!unit.fieldHints?.noteKind&&
    !unit.fieldHints?.sectionHeading&&!required.some(heading=>displayText(heading)===displayText(unit.rawText)));
  const used=new Set<string>();let next=0;
  for(const heading of observed){
    if(heading===required[next]){next++;continue;}
    // A cover title may already be retained as source text without claiming an
    // area/sector entity. The independent census can identify that whole title;
    // it cannot invent wording, repeat it, or replace a required place heading.
    const matching=context.filter(unit=>displayText(unit.rawText)===displayText(heading));
    if(matching.length!==1||used.has(matching[0]!.key))return false;
    used.add(matching[0]!.key);
  }
  return next===required.length;
}
function sameDisplayNotes(observed:{heading:string;text:string}[],printed:{heading:string;text:string}[]):boolean {
  const normalized=(notes:typeof observed)=>notes.map(note=>({heading:displayText(note.heading),text:displayText(note.text)}));
  return same(normalized(observed),normalized(printed));
}
function sameRenderedNotes(observed:{heading:string;text:string}[],records:TopoRecord[],page:TopoPage):boolean {
  return observed.length===records.length&&records.every((record,index)=>{
    const note=observed[index]!;
    return displayText(note.heading)===displayText(String(record.fields.heading??''))&&
      (sameDisplayField(note.text,record.fields.text)||matchesRenderedHtmlNote(page,
        record.citations.text?.locator.sectionKey,note.text,record.fields.text));
  });
}
function omitsStandaloneLocationLabel(record:TopoRecord,page:TopoPage,field:string,
  observed:unknown,expected:unknown):boolean {
  if(record.kind!=='area'||field!=='description'||typeof observed!=='string'||
    typeof expected!=='string'||!expected.endsWith('\nLocation')||
    observed!==expected.slice(0,-'\nLocation'.length))return false;
  const artifact=page.artifact;
  if(!artifact||typeof artifact!=='object'||Array.isArray(artifact))return false;
  const source=artifact as Record<string,unknown>;
  const sectionKey=record.citations.description?.locator.sectionKey;
  const section=Array.isArray(source.sections)?source.sections.find(item=>item&&
    typeof item==='object'&&!Array.isArray(item)&&
    (item as Record<string,unknown>).sectionKey===sectionKey) as Record<string,unknown>|undefined:undefined;
  const bodyBlockKeys=section?.bodyBlockKeys;
  if(section?.bodyText!==expected||!Array.isArray(bodyBlockKeys)||bodyBlockKeys.length<2)return false;
  const lastKey=bodyBlockKeys[bodyBlockKeys.length-1];
  return Array.isArray(source.textBlocks)&&source.textBlocks.some(item=>item&&
    typeof item==='object'&&!Array.isArray(item)&&
    (item as Record<string,unknown>).blockKey===lastKey&&
    (item as Record<string,unknown>).text==='Location');
}
function issue(code:string,pageId:string,message:string,sourceUnitKey?:string,field?:string):TopoIssue {
  return {code,pageId,message,...(sourceUnitKey?{sourceUnitKey}:{}),...(field?{field}:{})};
}

/** Each bounded retry phase rechecks only the affected page and pass kinds. */
export function planTopoDiscrepancyRetry(issues:readonly TopoIssue[],units:readonly SourceUnit[]) {
  const extractionCodes=new Set(['model_field_mismatch','model_source_columns','model_route_count',
    'model_route_kind','model_record_count','model_image_region_mismatch',
    'unsupported_model_kind','unsupported_model_unit']);
  const byPage=new Map<string,{extraction:TopoIssue[];source_census:TopoIssue[]}>();
  for(let issue of issues) {
    const pageId=issue.pageId??units.find(unit=>unit.key===issue.sourceUnitKey)?.pageId;
    if(!pageId)continue;
    issue={...issue,pageId};
    if(['source_census_semantics','model_pass_missing','stale_model_pass','malformed_model_pass',
      'image_labels_unexamined','visual_verification_required'].includes(issue.code)){
      const page=byPage.get(pageId)??{extraction:[],source_census:[]};
      page.extraction.push(issue);page.source_census.push(issue);byPage.set(pageId,page);continue;
    }
    const kind=extractionCodes.has(issue.code)?'extraction':
      issue.code.startsWith('source_census_')||['census_record_difference','duplicate_census_row'].includes(issue.code)
        ?'source_census':null;
    if(!kind)continue;
    const page=byPage.get(pageId)??{extraction:[],source_census:[]};
    page[kind].push(issue);
    byPage.set(pageId,page);
  }
  return [...byPage].flatMap(([pageId,page])=>(['extraction','source_census'] as const)
    .filter(kind=>page[kind].length).map(kind=>({pageId,kind,issues:page[kind].map(issue=>{
      const ordinal=units.find(unit=>unit.key===issue.sourceUnitKey)?.locator.routeOrdinal;
      return {...issue,...(Number.isSafeInteger(ordinal)?{routeOrdinal:ordinal}:{})};
    })})));
}

/** Model output is evidence only after both passes match the same immutable input. */
export function compareTopoPasses(input:{units:readonly SourceUnit[];records:TopoRecord[];pages:readonly TopoPage[];
  passes:readonly TopoModelPass[];sourceEvidenceSha256:string;inventorySha256:string;
  sourceSha256:string;runSha256:string;
  imageSha256ByPage:Readonly<Record<string,string>>;webContext?:WebSourceContext}):{
    issues:TopoIssue[];assessments:TopoImageAssessment[];censusSha256:string;records:TopoRecord[];
    confirmedEmptyPageIds:string[];context:WebContextPassage[]
  } {
  const issues:TopoIssue[]=[];
  const assessments:TopoImageAssessment[]=[];
  const censusOutputs:unknown[]=[];
  const confirmedEmptyPageIds:string[]=[];
  const context:WebContextPassage[]=[];
  const dispositions=new Map<string,{pageId:string;key:string;sha256:string}>();
  const semantic=Boolean(input.webContext);
  if(input.webContext)issues.push(...input.webContext.issues);
  const byUnit=new Map(input.units.map(unit=>[unit.key,unit]));
  const records=input.records.map(record=>({...record,fields:{...record.fields},citations:{...record.citations}}));
  for(const page of input.pages) {
    const pageUnits=input.units.filter(unit=>unit.pageId===page.id);
    const rows=pageUnits.filter(unit=>unit.kind==='route_row');
    const pagePasses=input.passes.filter(pass=>pass.source_page_id===page.id);
    const parsed:Record<string,{id:string;result:z.infer<typeof Extraction>|z.infer<typeof Census>}>={};
    for(const kind of ['extraction','source_census'] as const) {
      // Retain every previous attempt, selecting the latest pass of this kind.
      // Inspect the envelope to preserve older census retries numbered one.
      const retry=pagePasses.filter(pass=>{
        if(pass.pass_kind!=='discrepancy_retry')return false;
        const envelope=Envelope.safeParse(pass.output_json);
        return envelope.success&&(kind==='extraction'?Extraction:Census).safeParse(envelope.data.result).success;
      }).sort((a,b)=>b.pass_number-a.pass_number)[0];
      const selectedKind=retry?'discrepancy_retry':kind;
      const candidates=pagePasses.filter(pass=>pass.pass_kind===selectedKind&&
        pass.pass_number===(selectedKind==='discrepancy_retry'?retry!.pass_number:1));
      if(candidates.length!==1) {issues.push(issue('model_pass_missing',page.id,`Page ${page.pageNumber} needs one ${kind} pass`));continue;}
      const pass=candidates[0]!;
      const envelope=Envelope.safeParse(pass.output_json);
      // Retained pre-migration passes keep their source proof. Every new pass
      // carries a provider-independent controller receipt checked by SQL.
      if(!envelope.success||semantic&&(envelope.data.schemaVersion!==2||envelope.data.recipe!==WEB_REVIEW_RECIPE||envelope.data.contextSha256!==input.webContext!.sha256)||!pass.model||pass.agent_call_id&&pass.controller_verified!==true||
        pass.source_evidence_sha256!==input.sourceEvidenceSha256||
        pass.source_sha256!==input.sourceSha256||pass.run_sha256!==input.runSha256||
        pass.inventory_sha256!==input.inventorySha256||
        pass.image_sha256!==input.imageSha256ByPage[page.id]||
        pass.output_sha256!==evidenceHash(pass.output_json)||
        envelope.data.pageId!==page.id||envelope.data.sourceEvidenceSha256!==input.sourceEvidenceSha256||
        envelope.data.sourceSha256!==input.sourceSha256||envelope.data.runSha256!==input.runSha256||
        envelope.data.inventorySha256!==input.inventorySha256||
        envelope.data.imageSha256!==input.imageSha256ByPage[page.id]||
        pass.raw_sha256!==(page.rawSha256??null)) {
        issues.push(issue('stale_model_pass',page.id,`${kind} is not bound to this source, run, image and inventory`));continue;
      }
      const result=(kind==='extraction'?Extraction:Census).safeParse(envelope.data.result);
      if(!result.success) {issues.push(issue('malformed_model_pass',page.id,`${kind} has invalid output`));continue;}
      parsed[kind]={id:pass.id,result:result.data};
    }
    const extraction=parsed.extraction?.result as z.infer<typeof Extraction>|undefined;
    if(extraction) {
      const observations=new Map<string,z.infer<typeof Extraction>['observations']>();
      for(const observation of extraction.observations) {
        const values=observations.get(observation.sourceUnitKey)??[];
        values.push(observation);observations.set(observation.sourceUnitKey,values);
        if(!byUnit.has(observation.sourceUnitKey)||byUnit.get(observation.sourceUnitKey)?.pageId!==page.id)
          issues.push(issue('unsupported_model_unit',page.id,'Model observation cites no unit on this page',observation.sourceUnitKey));
        else if(!records.some(record=>record.sourceUnitKey===observation.sourceUnitKey&&record.kind===observation.kind))
          issues.push(issue('unsupported_model_kind',page.id,'Model observation kind has no printed record',observation.sourceUnitKey));
      }
      for(const unit of rows) {
        const seen=(observations.get(unit.key)??[]).filter(item=>routeKinds.has(item.kind));
        if(seen.length!==1) {issues.push(issue('model_route_count',page.id,`Model extraction has ${seen.length} observations for a printed row`,unit.key));continue;}
        const record=records.find(candidate=>candidate.sourceUnitKey===unit.key&&routeKinds.has(candidate.kind));
        if(!record||seen[0]!.kind!==record.kind) {issues.push(issue('model_route_kind',page.id,'Model route kind differs from printed source',unit.key));continue;}
        const columnsMatch=!unit.columns||same(observedWebColumns(seen[0]!.fields.sourceColumns,unit.columns),
          printedColumns(unit.columns));
        if(!columnsMatch) {
          issues.push(issue('model_source_columns',page.id,'Model extraction did not reproduce every printed table cell',unit.key));
          continue;
        }
        // The independent model may return raw ordered cells instead of the
        // parser's named projection. Infer absent named fields only after all
        // ordered displayed cells match; an explicit conflicting value still fails.
        const observedFields=unit.columns?{...record.fields,...seen[0]!.fields}:seen[0]!.fields;
        if(semantic&&unit.columns)for(const field of ['areaName','sectorName'])observedFields[field]=seen[0]!.fields[field];
        for(const field of comparableFields) {
          const expected=record.fields[field];
          if(expected===undefined)continue;
          const actual=observedFields[field];
          if(actual===undefined||!(unit.columns?sameDisplayField(actual,expected):same(actual,expected)))
            issues.push(issue('model_field_mismatch',page.id,`Model ${field} differs from printed source`,unit.key,field));
          else record.fields[field]=unit.columns?expected:actual;
        }
        record.extraction='codex';
      }
      for(const record of records.filter(candidate=>{
        const unit=byUnit.get(candidate.sourceUnitKey);
        return unit?.pageId===page.id&&(
          ['area','sector'].includes(candidate.kind)&&unit.kind==='place_heading'||
          ['access_note','safety_note'].includes(candidate.kind));
      })) {
        const seen=(observations.get(record.sourceUnitKey)??[]).filter(item=>item.kind===record.kind);
        if(seen.length!==1) {
          issues.push(issue('model_record_count',page.id,`Model extraction has ${seen.length} observations for a printed place or note`,record.sourceUnitKey));
          continue;
        }
        for(const [field,value] of Object.entries(record.fields))if(!same(seen[0]!.fields[field],value)&&
          !omitsStandaloneLocationLabel(record,page,field,seen[0]!.fields[field],value)&&
          !(field==='text'&&['access_note','safety_note'].includes(record.kind)&&
            matchesRenderedHtmlNote(page,record.citations.text?.locator.sectionKey,seen[0]!.fields[field],value)))
          issues.push(issue('model_field_mismatch',page.id,`Model ${field} differs from printed source`,record.sourceUnitKey,field));
        record.extraction='codex';
      }
    }
    const census=parsed.source_census?.result as z.infer<typeof Census>|undefined;
    if(census) {
      censusOutputs.push({pageId:page.id,result:census});
      if(census.rows.length!==rows.length)
        issues.push(issue('source_census_count',page.id,`Source census found ${census.rows.length} rows; inventory has ${rows.length}`));
      const ordinals=new Set<number>();
      for(const entry of census.rows) {
        if(ordinals.has(entry.ordinal))issues.push(issue('duplicate_census_row',page.id,'Source census repeated a row ordinal'));
        ordinals.add(entry.ordinal);
        const unit=rows[entry.ordinal];
        if(!unit) {
          issues.push(issue('source_census_extra_row',page.id,'Source census row has no printed inventory row'));
          continue;
        }
        const record=records.find(candidate=>candidate.sourceUnitKey===unit.key&&routeKinds.has(candidate.kind));
        if(!record)continue;
        const columnsMatch=!unit.columns||same(printedColumns(entry.fields.sourceColumns),printedColumns(unit.columns));
        if(unit.columns) {
          if(!columnsMatch)
            issues.push(issue('source_census_columns',page.id,'Census did not reproduce every printed table cell',unit.key));
        } else {
          for(const field of printedPdfFields) {
            const value=unit.fieldHints?.[field];
            if(value===undefined||!samePdfField(field,entry.fields[field],value))
              issues.push(issue('source_census_field',page.id,`Census ${field} differs from the printed PDF`,unit.key,field));
          }
        }
        if(!same(entry.fields.routeKind,record.kind))
          issues.push(issue('source_census_route_kind',page.id,'Independent route kind differs from the source record',unit.key));
        // A web census can report only ordered source cells. A cell mismatch is
        // already blocking above; it must not invent missing normalized-field
        // differences. Explicit normalized fields still override and compare.
        const observedFields=unit.columns?{...record.fields,...entry.fields}:entry.fields;
        if(semantic&&unit.columns)for(const field of ['areaName','sectorName'])observedFields[field]=entry.fields[field];
        for(const field of comparableFields)if(record.fields[field]!==undefined&&
          !(unit.columns?sameDisplayField(observedFields[field],record.fields[field]):
            samePdfField(field,observedFields[field],record.fields[field])))
          issues.push(issue('census_record_difference',page.id,`Independent ${field} differs from the record`,unit.key,field));
      }
      for(let ordinal=0;ordinal<rows.length;ordinal++)if(!ordinals.has(ordinal))
        issues.push(issue('source_census_missing_row',page.id,
          `Source census omitted printed row ${ordinal+1}`,rows[ordinal]!.key));
      const headings=pageUnits.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText);
      const webPage=(page.artifact as {source?:{kind?:string}})?.source?.kind==='web_snapshot';
      if(!(webPage?sameDisplayHeadings(census.headings,headings):samePdfHeadings(census.headings,pageUnits)))
        issues.push(issue('source_census_headings',page.id,'Printed headings differ from the independent census'));
      const noteRecords=records.filter(record=>['access_note','safety_note'].includes(record.kind)&&
        byUnit.get(record.sourceUnitKey)?.pageId===page.id);
      const notes=noteRecords.map(record=>({heading:String(record.fields.heading??''),
          text:String(record.fields.text??'')}));
      if(!semantic&&!(webPage?(sameDisplayNotes(census.notes,notes)||sameRenderedNotes(census.notes,noteRecords,page)):
        same(census.notes,notes)))
        issues.push(issue('source_census_notes',page.id,'Access or safety notes differ from the independent source census'));
      const expectedRegions=pageUnits.filter(unit=>unit.kind==='image_region').map(unit=>String(unit.locator.imageRegionIndex));
      const regions=expectedRegions.length?expectedRegions:['page'];
      const extractionRegions=new Map<string,z.infer<typeof Region>>();
      if(extraction) {
        for(const region of extraction.imageRegions) {
          if(!regions.includes(region.regionKey)||extractionRegions.has(region.regionKey))
            issues.push(issue('model_image_region_mismatch',page.id,
              'Extraction image assessment has an unknown or repeated region',undefined,region.regionKey));
          else extractionRegions.set(region.regionKey,region);
        }
        for(const regionKey of regions)if(!extractionRegions.has(regionKey))
          issues.push(issue('model_image_region_mismatch',page.id,
            `Extraction omitted source image region ${regionKey}`,undefined,regionKey));
      }
      const observed=new Set<string>();
      for(const region of census.imageRegions) {
        if(observed.has(region.regionKey)||!regions.includes(region.regionKey)) {
          issues.push(issue('image_region_mismatch',page.id,'Image assessment has an unknown or repeated region'));
          continue;
        }
        observed.add(region.regionKey);
        const extractedRegion=extractionRegions.get(region.regionKey);
        const independentImageAgreement=extractedRegion?.decision===region.decision&&
          same([...extractedRegion.labels].sort(),[...region.labels].sort());
        if(extractedRegion&&!independentImageAgreement)
          issues.push(issue('image_pass_disagreement',page.id,
            `Independent passes disagree about source image region ${region.regionKey}`,undefined,region.regionKey));
        if(region.decision==='unresolved')issues.push(issue('image_unresolved',page.id,
          `Source image region ${region.regionKey} remains unresolved`,undefined,region.regionKey));
        if(region.decision==='no_route_labels'&&region.labels.length)
          issues.push(issue('image_assessment_contradiction',page.id,'A no-label assessment contains labels',undefined,region.regionKey));
        if(region.decision==='no_route_labels'&&region.regionKey==='page'&&
          pageUnits.some(unit=>unit.kind==='image_label'&&!isMapAnnotation(unit,page)))
          issues.push(issue('image_assessment_contradiction',page.id,
            'A no-label page assessment contradicts cited source image labels',undefined,region.regionKey));
        const sourceAssetSha256=region.decision==='unlinked_labels'?
          capturedRegionAssetSha256(page,region.regionKey):undefined;
        if(region.decision==='unlinked_labels'&&(!region.labels.length||
          region.labels.some(label=>!label.trim())||!independentImageAgreement||!sourceAssetSha256))
          issues.push(issue('image_assessment_contradiction',page.id,
            'Unlinked image labels require two agreeing passes and the exact captured source asset',
            undefined,region.regionKey));
        if(region.decision==='cited_labels')for(const label of region.labels) {
          // Native PDF tables and diagrams share the same immutable page.
          // Both independently bound image passes must agree before a diagram
          // number can use an exact cited printed row. Web gallery numbers do
          // not establish that relationship, and reused numbers stay ambiguous.
          const pdfRows=pageUnits.filter(unit=>unit.kind==='route_row');
          const citedPdfLabel=independentImageAgreement&&pdfRows.length>0&&
            pdfRows.every(unit=>unit.locator.source==='native_pdf_layout'&&!unit.columns)&&
            citedPrintedRouteLabelLinked(pageUnits,records,page.id,label);
          if(!citedImageLabelLinked(pageUnits,records,label)&&!citedPdfLabel)issues.push(issue('uncited_image_label',page.id,
            `Image label ${label} has no cited, uniquely linked source route`,undefined,region.regionKey));
        }
        assessments.push({pageId:page.id,imageSha256:input.imageSha256ByPage[page.id]!,regionKey:region.regionKey,
          decision:region.decision,labels:region.labels,sourcePassId:parsed.source_census!.id,
          ...(sourceAssetSha256?{sourceAssetSha256}:{})});
      }
      for(const region of regions)if(!observed.has(region))
        issues.push(issue('image_region_unassessed',page.id,`Image region ${region} has no assessment`,undefined,region));
      if(!rows.length&&!headings.length&&!pageUnits.some(unit=>unit.kind==='text_region')&&
        !census.rows.length&&!census.headings.length&&
        census.imageRegions.length===regions.length&&
        census.imageRegions.every(region=>region.decision==='no_route_labels'))
        confirmedEmptyPageIds.push(page.id);
    }
    if(semantic){
      const checked=verifyWebSemantics(page,pageUnits,extraction?.semantics,census?.semantics);
      records.push(...checked.records);context.push(...checked.context);issues.push(...checked.issues);
      for(const entry of checked.dispositions){
        const unit=byUnit.get(entry.sourceUnitKey);if(!unit)continue;
        const contextKey=evidenceHash({family:input.webContext!.pages.find(p=>p.pageId===page.id)?.familyKey,
          heading:unit.fieldHints?.sectionHeading??'',text:displayText(unit.rawText)});
        const sha256=evidenceHash({contextKind:entry.contextKind,notes:entry.notes.map(({rationale:_rationale,...note})=>({...note,text:displayText(note.text)})).sort((a,b)=>evidenceHash(a).localeCompare(evidenceHash(b)))});
        const previous=dispositions.get(contextKey);
        if(previous&&previous.sha256!==sha256){
          issues.push(issue('source_census_semantics',page.id,'Repeated source prose has contradictory semantic dispositions',unit.key),
            issue('source_census_semantics',previous.pageId,'Repeated source prose has contradictory semantic dispositions',previous.key));
        }else dispositions.set(contextKey,{pageId:page.id,key:unit.key,sha256});
      }
    }
  }
  return {issues,assessments,censusSha256:evidenceHash(censusOutputs),records,confirmedEmptyPageIds,context};
}

export function citedImageLabelLinked(units:readonly SourceUnit[],records:readonly TopoRecord[],label:string):boolean {
  const matching=units.filter(unit=>unit.kind==='image_label'&&unit.rawText.trim()===label.trim());
  return matching.length===1&&matching.some(unit=>records.some(record=>record.kind==='image_label'&&
    record.sourceUnitKey===unit.key&&typeof record.fields.routeRecordKey==='string'&&
    records.some(route=>route.key===record.fields.routeRecordKey&&routeKinds.has(route.kind))));
}

/** Bind a visually checked PDF diagram label only to exact cited printed rows. */
export function citedPrintedRouteLabelLinked(units:readonly SourceUnit[],records:readonly TopoRecord[],
  pageId:string,label:string):boolean {
  if(!label.trim())return false;
  const routeUnits=units.filter(unit=>unit.pageId===pageId&&unit.kind==='route_row');
  const matching=records.filter(record=>routeKinds.has(record.kind)&&record.fields.label===label&&
    routeUnits.some(unit=>unit.key===record.sourceUnitKey));
  if(!matching.length)return false;
  const linked=matching.map(record=>{
    const unit=routeUnits.find(candidate=>candidate.key===record.sourceUnitKey)!;
    const citation=record.citations.label;
    return {unit,valid:Boolean(citation&&citation.sourceUnitKey===unit.key&&citation.pageId===pageId&&
      citation.sourceText===unit.rawText&&evidenceHash(citation.locator)===evidenceHash(unit.locator))};
  });
  if(linked.some(item=>!item.valid))return false;
  // Web galleries can repeat unrelated route photos across pages; matching a table number is insufficient.
  if(linked.some(({unit})=>unit.columns))return false;
  if(matching.length===1)return true;
  // A PDF may print one number in a merged cell spanning adjacent route rows.
  if(linked.some(({unit})=>unit.fieldHints?.label!==label||
    unit.fieldHints?.labelState!=='printed'))return false;
  if(new Set(linked.map(({unit})=>unit.fieldHints?.sectorName)).size!==1)return false;
  const ordinals=linked.map(({unit})=>unit.locator.routeOrdinal);
  if(ordinals.some(ordinal=>!Number.isSafeInteger(ordinal)))return false;
  const sorted=(ordinals as number[]).sort((a,b)=>a-b);
  return sorted.every((ordinal,index)=>index===0||ordinal===sorted[index-1]!+1);
}
