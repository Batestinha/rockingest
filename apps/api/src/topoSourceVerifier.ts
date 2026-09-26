import {z} from 'zod';
import {evidenceHash} from './evidenceReviewStore.js';
import {type SourceUnit,type TopoIssue,type TopoPage,type TopoRecord} from './topoRecords.js';

const Hash=z.string().regex(/^[a-f0-9]{64}$/u);
const Id=z.string().uuid();
const Fields=z.record(z.unknown());
const Region=z.object({regionKey:z.string().min(1),decision:z.enum(['cited_labels','no_route_labels','unresolved']),
  labels:z.array(z.string())}).strict();
const Extraction=z.object({observations:z.array(z.object({sourceUnitKey:Hash,kind:z.string().min(1),
  fields:Fields}).strict()),imageRegions:z.array(Region)}).strict();
const Census=z.object({rows:z.array(z.object({ordinal:z.number().int().nonnegative(),fields:Fields}).strict()),
  headings:z.array(z.string()),notes:z.array(z.object({heading:z.string(),text:z.string()}).strict()),
  imageRegions:z.array(Region)}).strict();
const Envelope=z.object({schemaVersion:z.literal(1),pageId:Id,sourceEvidenceSha256:Hash,
  sourceSha256:Hash,runSha256:Hash,
  inventorySha256:Hash,imageSha256:Hash,result:z.unknown()}).strict();
export interface TopoModelPass { id:string;source_page_id:string;pass_kind:string;pass_number:number;
  source_evidence_sha256:string;source_sha256:string;run_sha256:string;
  inventory_sha256:string;image_sha256:string;raw_sha256:string|null;
  model:string;reasoning_effort:string;output_json:unknown;output_sha256:string }
export interface TopoImageAssessment {pageId:string;imageSha256:string;regionKey:string;
  decision:'cited_labels'|'no_route_labels'|'unresolved';labels:string[];sourcePassId:string|null;
  humanCorrectionId?:string}

const routeKinds=new Set(['sport_route','boulder_problem','multipitch_route']);
const comparableFields=['name','grade','label','sectorName','areaName','subsectorName','type','style',
  'firstAscent','description','quality','rockType','openedDate','boltConditions','rebolted',
  'sitStart','classification','safetyWarnings'] as const;
const printedPdfFields=['name','grade','label','sectorName','description','firstAscent',
  'sitStart','classification','safetyWarnings'] as const;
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
    columns.push({columnIndex:column.columnIndex,header:column.header,rawValue:column.rawValue});
  }
  return columns;
}
function same(a:unknown,b:unknown):boolean{
  return a!==undefined&&b!==undefined&&evidenceHash(a)===evidenceHash(b);
}
function issue(code:string,pageId:string,message:string,sourceUnitKey?:string,field?:string):TopoIssue {
  return {code,pageId,message,...(sourceUnitKey?{sourceUnitKey}:{}),...(field?{field}:{})};
}

/** Model output is evidence only after both passes match the same immutable input. */
export function compareTopoPasses(input:{units:readonly SourceUnit[];records:TopoRecord[];pages:readonly TopoPage[];
  passes:readonly TopoModelPass[];sourceEvidenceSha256:string;inventorySha256:string;
  sourceSha256:string;runSha256:string;
  imageSha256ByPage:Readonly<Record<string,string>>}):{
    issues:TopoIssue[];assessments:TopoImageAssessment[];censusSha256:string;records:TopoRecord[];
    confirmedEmptyPageIds:string[]
  } {
  const issues:TopoIssue[]=[];
  const assessments:TopoImageAssessment[]=[];
  const censusOutputs:unknown[]=[];
  const confirmedEmptyPageIds:string[]=[];
  const byUnit=new Map(input.units.map(unit=>[unit.key,unit]));
  const records=input.records.map(record=>({...record,fields:{...record.fields},citations:{...record.citations}}));
  for(const page of input.pages) {
    const pageUnits=input.units.filter(unit=>unit.pageId===page.id);
    const rows=pageUnits.filter(unit=>unit.kind==='route_row');
    const pagePasses=input.passes.filter(pass=>pass.source_page_id===page.id);
    const parsed:Record<string,{id:string;result:z.infer<typeof Extraction>|z.infer<typeof Census>}>={};
    for(const kind of ['extraction','source_census'] as const) {
      const selectedKind=kind==='extraction'&&pagePasses.some(pass=>pass.pass_kind==='discrepancy_retry')?
        'discrepancy_retry':kind;
      const candidates=pagePasses.filter(pass=>pass.pass_kind===selectedKind&&pass.pass_number===1);
      if(candidates.length!==1) {issues.push(issue('model_pass_missing',page.id,`Page ${page.pageNumber} needs one ${kind} pass`));continue;}
      const pass=candidates[0]!;
      const envelope=Envelope.safeParse(pass.output_json);
      if(!envelope.success||pass.model!=='gpt-5.6-sol'||pass.reasoning_effort!=='high'||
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
        for(const field of comparableFields) {
          const expected=record.fields[field];
          if(expected===undefined)continue;
          const actual=seen[0]!.fields[field];
          if(actual===undefined||!same(actual,expected))
            issues.push(issue('model_field_mismatch',page.id,`Model ${field} differs from printed source`,unit.key,field));
          else record.fields[field]=actual;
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
        for(const [field,value] of Object.entries(record.fields))if(!same(seen[0]!.fields[field],value))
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
        if(unit.columns) {
          if(!same(printedColumns(entry.fields.sourceColumns),printedColumns(unit.columns)))
            issues.push(issue('source_census_columns',page.id,'Census did not reproduce every printed table cell',unit.key));
        } else {
          for(const field of printedPdfFields) {
            const value=unit.fieldHints?.[field];
            if(value===undefined||!same(entry.fields[field],value))
              issues.push(issue('source_census_field',page.id,`Census ${field} differs from the printed PDF`,unit.key,field));
          }
        }
        if(!same(entry.fields.routeKind,record.kind))
          issues.push(issue('source_census_route_kind',page.id,'Independent route kind differs from the source record',unit.key));
        for(const field of comparableFields)if(record.fields[field]!==undefined&&
          !same(entry.fields[field],record.fields[field]))
          issues.push(issue('census_record_difference',page.id,`Independent ${field} differs from the record`,unit.key,field));
      }
      for(let ordinal=0;ordinal<rows.length;ordinal++)if(!ordinals.has(ordinal))
        issues.push(issue('source_census_missing_row',page.id,
          `Source census omitted printed row ${ordinal+1}`,rows[ordinal]!.key));
      const headings=pageUnits.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText);
      if(!same(census.headings,headings))issues.push(issue('source_census_headings',page.id,'Printed headings differ from the independent census'));
      const notes=records.filter(record=>['access_note','safety_note'].includes(record.kind)&&
        byUnit.get(record.sourceUnitKey)?.pageId===page.id).map(record=>({heading:String(record.fields.heading??''),
          text:String(record.fields.text??'')}));
      if(!same(census.notes,notes))issues.push(issue('source_census_notes',page.id,'Access or safety notes differ from the independent source census'));
      const expectedRegions=pageUnits.filter(unit=>unit.kind==='image_region').map(unit=>String(unit.locator.imageRegionIndex));
      const regions=expectedRegions.length?expectedRegions:['page'];
      const observed=new Set<string>();
      for(const region of census.imageRegions) {
        if(observed.has(region.regionKey)||!regions.includes(region.regionKey)) {
          issues.push(issue('image_region_mismatch',page.id,'Image assessment has an unknown or repeated region'));
          continue;
        }
        observed.add(region.regionKey);
        if(region.decision==='unresolved')issues.push(issue('image_unresolved',page.id,
          `Source image region ${region.regionKey} remains unresolved`,undefined,region.regionKey));
        if(region.decision==='no_route_labels'&&region.labels.length)
          issues.push(issue('image_assessment_contradiction',page.id,'A no-label assessment contains labels',undefined,region.regionKey));
        if(region.decision==='no_route_labels'&&region.regionKey==='page'&&
          pageUnits.some(unit=>unit.kind==='image_label'))
          issues.push(issue('image_assessment_contradiction',page.id,
            'A no-label page assessment contradicts cited source image labels',undefined,region.regionKey));
        if(region.decision==='cited_labels')for(const label of region.labels) {
          if(!citedImageLabelLinked(pageUnits,records,label))issues.push(issue('uncited_image_label',page.id,
            `Image label ${label} has no cited, uniquely linked source route`,undefined,region.regionKey));
        }
        assessments.push({pageId:page.id,imageSha256:input.imageSha256ByPage[page.id]!,regionKey:region.regionKey,
          decision:region.decision,labels:region.labels,sourcePassId:parsed.source_census!.id});
      }
      for(const region of regions)if(!observed.has(region))
        issues.push(issue('image_region_unassessed',page.id,`Image region ${region} has no assessment`,undefined,region));
      if(!rows.length&&!headings.length&&!pageUnits.some(unit=>unit.kind==='text_region')&&
        !census.rows.length&&!census.headings.length&&
        census.imageRegions.length===regions.length&&
        census.imageRegions.every(region=>region.decision==='no_route_labels'))
        confirmedEmptyPageIds.push(page.id);
    }
  }
  return {issues,assessments,censusSha256:evidenceHash(censusOutputs),records,confirmedEmptyPageIds};
}

export function citedImageLabelLinked(units:readonly SourceUnit[],records:readonly TopoRecord[],label:string):boolean {
  const matching=units.filter(unit=>unit.kind==='image_label'&&unit.rawText.trim()===label.trim());
  return matching.length===1&&matching.some(unit=>records.some(record=>record.kind==='image_label'&&
    record.sourceUnitKey===unit.key&&typeof record.fields.routeRecordKey==='string'&&
    records.some(route=>route.key===record.fields.routeRecordKey&&routeKinds.has(route.kind))));
}
