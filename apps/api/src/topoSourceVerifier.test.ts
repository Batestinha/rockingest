import assert from 'node:assert/strict';
import test from 'node:test';
import {evidenceHash} from './evidenceReviewStore.js';
import {enumerateTopoUnits,extractTopoRecords,type TopoPage} from './topoRecords.js';
import {compareTopoPasses,type TopoModelPass} from './topoSourceVerifier.js';

const pageId='00000000-0000-4000-8000-000000000001';
const sourceHash='a'.repeat(64),runHash='b'.repeat(64),evidenceHashValue='c'.repeat(64),imageHash='d'.repeat(64);
const page:TopoPage={id:pageId,pageNumber:1,sourceUrl:'https://example.test/sectores/one',
  artifact:{source:{kind:'web_snapshot'},sections:[{heading:'Sector One',headingLevel:1,sectionKey:'h1'}],
    tables:[{tableKey:'routes',headers:['#','Route Name','Grade','Type'],rows:[0,1].map(rowIndex=>({
      rowIndex,text:'7 | Same | 6a | Sport',cells:['7','Same','6a','Sport'].map((text,columnIndex)=>({columnIndex,text}))}))}]}};
const units=enumerateTopoUnits([page]);
const records=extractTopoRecords(units,[page]);
const inventoryHash=evidenceHash(units);

function pass(kind:'extraction'|'source_census',result:unknown):TopoModelPass {
  const output_json={schemaVersion:1,pageId,sourceEvidenceSha256:evidenceHashValue,
    sourceSha256:sourceHash,runSha256:runHash,inventorySha256:inventoryHash,imageSha256:imageHash,result};
  return {id:kind==='extraction'?'00000000-0000-4000-8000-000000000011':'00000000-0000-4000-8000-000000000012',
    source_page_id:pageId,pass_kind:kind,pass_number:1,source_evidence_sha256:evidenceHashValue,
    source_sha256:sourceHash,run_sha256:runHash,inventory_sha256:inventoryHash,image_sha256:imageHash,
    raw_sha256:null,model:'gpt-5.6-sol',reasoning_effort:'high',output_json,output_sha256:evidenceHash(output_json)};
}
const routeUnits=units.filter(unit=>unit.kind==='route_row');
const routeRecords=records.filter(record=>record.kind==='sport_route');
const placeRecords=records.filter(record=>unitKind(record.sourceUnitKey)==='place_heading');
function unitKind(key:string){return units.find(unit=>unit.key===key)?.kind;}
const extraction=pass('extraction',{observations:[...routeRecords,...placeRecords].map(record=>({sourceUnitKey:record.sourceUnitKey,
  kind:record.kind,fields:record.fields})),imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
const census=pass('source_census',{rows:routeUnits.map((unit,ordinal)=>({ordinal,
  fields:{...routeRecords[ordinal]!.fields,routeKind:'sport_route'}})),
  headings:units.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText),
  notes:[],
  imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
const input={units,records,pages:[page],passes:[extraction,census],sourceEvidenceSha256:evidenceHashValue,
  sourceSha256:sourceHash,runSha256:runHash,inventorySha256:inventoryHash,imageSha256ByPage:{[pageId]:imageHash}};

test('independent passes preserve repeated printed rows and assess the page image',()=>{
  const result=compareTopoPasses(input);
  assert.deepEqual(result.issues,[]);
  assert.equal(result.records.filter(record=>record.kind==='sport_route').length,2);
  assert.equal(result.assessments[0]?.decision,'no_route_labels');
});

test('a pass from another image cannot verify the current source',()=>{
  const changed={...extraction,image_sha256:'e'.repeat(64)};
  const result=compareTopoPasses({...input,passes:[changed,census]});
  assert.ok(result.issues.some(issue=>issue.code==='stale_model_pass'));
});

test('a bare diagram number cannot become a route and unresolved imagery blocks',()=>{
  const changed=pass('extraction',{observations:[...(extraction.output_json as any).result.observations,
    {sourceUnitKey:'e'.repeat(64),kind:'sport_route',fields:{name:'invented'}}],imageRegions:[]});
  const unresolved=pass('source_census',{...(census.output_json as any).result,
    imageRegions:[{regionKey:'page',decision:'unresolved',labels:[]}]});
  const result=compareTopoPasses({...input,passes:[changed,unresolved]});
  assert.ok(result.issues.some(issue=>issue.code==='unsupported_model_unit'));
  assert.ok(result.issues.some(issue=>issue.code==='image_unresolved'));
});

test('source census checks every printed table cell',()=>{
  const changed=pass('source_census',{...(census.output_json as any).result,
    rows:[{ordinal:0,fields:{sourceColumns:[{columnIndex:0,header:'#',rawValue:'8'}]}},
      (census.output_json as any).result.rows[1]]});
  const result=compareTopoPasses({...input,passes:[extraction,changed]});
  assert.ok(result.issues.some(issue=>issue.code==='source_census_columns'));
});

test('source census compares printed cells without requiring parser DOM paths',()=>{
  const withLocator=units.map(unit=>unit.kind==='route_row'?{...unit,
    columns:unit.columns!.map(column=>({...column,domPath:'body > table > td'}))}:unit);
  const result=compareTopoPasses({...input,units:withLocator});
  assert.ok(!result.issues.some(issue=>issue.code==='source_census_columns'));
});

test('PDF census compares printed fields without parser state metadata',()=>{
  const printed={name:'Same',grade:'6a',label:'7',sectorName:'Sector One',description:'',
    firstAscent:'',sitStart:false,classification:'',safetyWarnings:[]};
  const changedUnits=units.map(unit=>{
    if(unit.key!==routeUnits[0]!.key)return unit;
    const {columns:_columns,...rest}=unit;
    return {...rest,fieldHints:{...printed,nameState:'printed',gradeState:'printed'}};
  });
  const rows=(census.output_json as any).result.rows.map((row:any,index:number)=>index===0?
    {...row,fields:{...row.fields,...printed}}:row);
  const changed=pass('source_census',{...(census.output_json as any).result,rows});
  const result=compareTopoPasses({...input,units:changedUnits,passes:[extraction,changed]});
  assert.ok(!result.issues.some(issue=>issue.code==='source_census_field'));
});

test('source census cannot skip a row by jumping over its ordinal',()=>{
  const rows=(census.output_json as any).result.rows;
  const changed=pass('source_census',{...(census.output_json as any).result,
    rows:[rows[0],{...rows[1],ordinal:2}]});
  const result=compareTopoPasses({...input,passes:[extraction,changed]});
  assert.ok(result.issues.some(issue=>issue.code==='source_census_missing_row'));
  assert.ok(result.issues.some(issue=>issue.code==='source_census_extra_row'));
});

test('an unassessed image region has a source-bound key for human review',()=>{
  const changed=pass('source_census',{...(census.output_json as any).result,imageRegions:[]});
  const result=compareTopoPasses({...input,passes:[extraction,changed]});
  assert.ok(result.issues.some(issue=>issue.code==='image_region_unassessed'&&
    issue.pageId===pageId&&issue.field==='page'));
});
