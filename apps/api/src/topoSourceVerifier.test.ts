import assert from 'node:assert/strict';
import test from 'node:test';
import {createHash} from 'node:crypto';
import {evidenceHash} from './evidenceReviewStore.js';
import {automaticTopoIssues,enumerateTopoUnits,extractTopoRecords,independentlyVerifiedPageHashes,
  verifyTopoRecords,type TopoPage} from './topoRecords.js';
import {citedPrintedRouteLabelLinked,compareTopoPasses,planTopoDiscrepancyRetry,type TopoModelPass} from './topoSourceVerifier.js';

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

function checkedPdf(page:TopoPage,headings:string[]){
  const units=enumerateTopoUnits([page]),records=extractTopoRecords(units,[page]),inventorySha256=evidenceHash(units);
  const imageRegions=[{regionKey:'page',decision:'no_route_labels',labels:[]}];
  const outputs={extraction:{observations:records.map(record=>({sourceUnitKey:record.sourceUnitKey,
    kind:record.kind,fields:record.fields})),imageRegions},source_census:{rows:[],headings,notes:[],imageRegions}};
  const passes=(['extraction','source_census'] as const).map(kind=>{
    const output_json={...(pass(kind,{}).output_json as Record<string,unknown>),inventorySha256,result:outputs[kind]};
    return {...pass(kind,{}),inventory_sha256:inventorySha256,output_json,output_sha256:evidenceHash(output_json)};
  });
  const result=compareTopoPasses({...input,units,records,pages:[page],passes,inventorySha256});
  const independentReceipt={issues:result.issues,inventorySha256,recordsSha256:evidenceHash(result.records)};
  const receipt=verifyTopoRecords(units,result.records,{expectedPageCount:1,actualPageCount:1,
    captureComplete:true,sourceReadable:true,pages:[page],independentSourceCheckPassed:!result.issues.length,
    externalIssues:result.issues,assessedPageImages:result.assessments.filter(a=>a.decision!=='unresolved').map(a=>a.pageId),
    verifiedPageRecordHashes:independentlyVerifiedPageHashes(units,result.records,independentReceipt)});
  return {result,receipt,units,records};
}

test('independent PDF census retains a source-exact cover title without inventing a place',()=>{
  const cover:TopoPage={id:pageId,pageNumber:1,artifact:{mediaType:'application/pdf',
    textBlocks:[{text:'CLIMBING GUIDE\nTHE HEADLAND',regionId:'cover-title'}]}};
  const valid=checkedPdf(cover,['CLIMBING GUIDE THE HEADLAND']);
  assert.deepEqual(valid.result.issues,[]);
  assert.equal(valid.records.length,0);
  assert.deepEqual(automaticTopoIssues(valid.receipt),[]);
  for(const headings of [['Invented Headland'],['CLIMBING GUIDE THE HEADLAND','CLIMBING GUIDE THE HEADLAND'],['THE HEADLAND']])
    assert.ok(checkedPdf(cover,headings).result.issues.some(issue=>issue.code==='source_census_headings'));
  const sector:TopoPage={...cover,artifact:{...(cover.artifact as object),nativeLayoutText:'SECTOR 1: HEADLAND'}};
  assert.ok(checkedPdf(sector,['CLIMBING GUIDE THE HEADLAND']).result.issues.some(issue=>issue.code==='source_census_headings'));
});

test('adjudicated map names remain cited annotations after independent image checks',()=>{
  const region={regionId:'map-place',cropSha256:'f'.repeat(64),role:'map_label',admittedText:'TOWN BY THE SEA',
    boundingBox:{x:.1,y:.1,width:.2,height:.1},adjudication:{action:'ai_transcription',runtimeReviewId:pageId}};
  const map:TopoPage={id:pageId,pageNumber:1,artifact:{mediaType:'application/pdf',ocrAdjudicationsComplete:true,
    textBlocks:[{text:'ACCESS MAP'}],ocrRegionSet:{regions:[region]}}};
  const valid=checkedPdf(map,[]);
  assert.deepEqual(valid.result.issues,[]);
  assert.deepEqual(automaticTopoIssues(valid.receipt),[]);
  assert.equal(valid.records[0]!.fields.labelText,'TOWN BY THE SEA');
  assert.equal(valid.records[0]!.fields.routeRecordKey,null);
  const unchecked=verifyTopoRecords(valid.units,valid.records,{actualPageCount:1,captureComplete:true,
    sourceReadable:true,pages:[map],independentSourceCheckPassed:false,assessedPageImages:[pageId]});
  assert.ok(automaticTopoIssues(unchecked).some(issue=>issue.code==='unlinked_image_label'));
  for(const change of [{role:'topo_label'},{adjudication:{}},{adjudication:{action:'uncertain',runtimeReviewId:pageId}}]){
    const uncertain:TopoPage={...map,artifact:{...(map.artifact as object),ocrRegionSet:{regions:[{...region,...change}]}}};
    assert.ok(automaticTopoIssues(checkedPdf(uncertain,[]).receipt).some(issue=>issue.code==='unlinked_image_label'));
  }
});

test('one retry cycle directs both independent passes when the same page needs both',()=>{
  const secondPage='00000000-0000-4000-8000-000000000002';
  const plan=planTopoDiscrepancyRetry([
    {code:'source_census_notes',pageId,message:'Printed note differs'},
    {code:'model_field_mismatch',pageId:secondPage,field:'description',message:'Printed field differs'},
    {code:'source_census_headings',pageId:secondPage,message:'Printed heading differs'}],units);
  assert.deepEqual(plan.map(item=>({pageId:item.pageId,kind:item.kind,issueCodes:item.issues.map(issue=>issue.code)})),[
    {pageId,kind:'source_census',issueCodes:['source_census_notes']},
    {pageId:secondPage,kind:'extraction',issueCodes:['model_field_mismatch']},
    {pageId:secondPage,kind:'source_census',issueCodes:['source_census_headings']}]);
});

test('independent passes preserve repeated printed rows and assess the page image',()=>{
  const result=compareTopoPasses(input);
  assert.deepEqual(result.issues,[]);
  assert.equal(result.records.filter(record=>record.kind==='sport_route').length,2);
  assert.equal(result.assessments[0]?.decision,'no_route_labels');
});

test('two agreeing passes retain unlinked web labels against the exact captured asset',()=>{
  const assetSha='e'.repeat(64);
  const webPage:TopoPage={...page,artifact:{...(page.artifact as Record<string,unknown>),imageRegions:[{
    boundingBox:{x:0,y:0,width:1,height:1},sha256:assetSha,
    archiveStoragePath:`blobs/sha256/${assetSha.slice(0,2)}/${assetSha}`}]}};
  const webUnits=enumerateTopoUnits([webPage]),webRecords=extractTopoRecords(webUnits,[webPage]);
  const webInventoryHash=evidenceHash(webUnits);
  const modelPass=(kind:'extraction'|'source_census',result:unknown):TopoModelPass=>{
    const output_json={schemaVersion:1,pageId,sourceEvidenceSha256:evidenceHashValue,
      sourceSha256:sourceHash,runSha256:runHash,inventorySha256:webInventoryHash,imageSha256:imageHash,result};
    return {...pass(kind,result),inventory_sha256:webInventoryHash,output_json,output_sha256:evidenceHash(output_json)};
  };
  const observations=webRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,
    kind:record.kind,fields:record.fields}));
  const rows=webUnits.filter(unit=>unit.kind==='route_row').map((unit,ordinal)=>({ordinal,
    fields:{...webRecords.find(record=>record.sourceUnitKey===unit.key)!.fields,routeKind:'sport_route'}}));
  const imageRegions=[{regionKey:'0',decision:'unlinked_labels' as const,labels:['3','7C']}];
  const passes=[modelPass('extraction',{observations,imageRegions}),modelPass('source_census',{rows,
    headings:webUnits.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText),notes:[],imageRegions})];
  const result=compareTopoPasses({...input,units:webUnits,records:webRecords,pages:[webPage],passes,
    inventorySha256:webInventoryHash});
  assert.deepEqual(result.issues,[]);
  assert.deepEqual(result.assessments[0],{pageId,imageSha256:imageHash,regionKey:'0',
    decision:'unlinked_labels',labels:['3','7C'],sourcePassId:'00000000-0000-4000-8000-000000000012',
    sourceAssetSha256:assetSha});
  const unbound:TopoPage={...webPage,artifact:{...(webPage.artifact as Record<string,unknown>),imageRegions:[{
    ...(webPage.artifact as any).imageRegions[0],archiveStoragePath:'blobs/incorrect'}]}};
  const rejected=compareTopoPasses({...input,units:webUnits,records:webRecords,pages:[unbound],passes,
    inventorySha256:webInventoryHash});
  assert.ok(rejected.issues.some(issue=>issue.code==='image_assessment_contradiction'));
  assert.equal(rejected.assessments[0]?.sourceAssetSha256,undefined);
});

test('a census no-label decision cannot hide an extraction image-label finding',()=>{
  const changed=pass('extraction',{...(extraction.output_json as any).result,
    imageRegions:[{regionKey:'page',decision:'cited_labels',labels:['1']}]});
  const result=compareTopoPasses({...input,passes:[changed,census]});
  assert.ok(result.issues.some(issue=>issue.code==='image_pass_disagreement'&&
    issue.pageId===pageId&&issue.field==='page'));
  assert.equal(result.assessments[0]?.decision,'no_route_labels');
  const missing=pass('extraction',{...(extraction.output_json as any).result,imageRegions:[]});
  const missingResult=compareTopoPasses({...input,passes:[missing,census]});
  assert.ok(missingResult.issues.some(issue=>issue.code==='model_image_region_mismatch'&&
    issue.field==='page'));
  assert.deepEqual(planTopoDiscrepancyRetry(missingResult.issues,units).map(item=>item.kind),['extraction']);
});

test('raw ordered web cells support named fields only after exact source comparison',()=>{
  const compact=routeRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,kind:record.kind,
    fields:{sourceColumns:(record.fields.sourceColumns as any[]).map(column=>({
      header:column.header,value:column.rawValue}))}}));
  const extracted=pass('extraction',{observations:[...compact,...placeRecords.map(record=>({
    sourceUnitKey:record.sourceUnitKey,kind:record.kind,fields:record.fields}))],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const counted=pass('source_census',{rows:routeRecords.map((record,ordinal)=>({ordinal,
    fields:{sourceColumns:record.fields.sourceColumns,routeKind:record.kind}})),
    headings:units.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText),notes:[],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  assert.deepEqual(compareTopoPasses({...input,passes:[extracted,counted]}).issues,[]);
  const rawValues=pass('extraction',{...(extracted.output_json as any).result,
    observations:[...compact.map(observation=>({...observation,fields:{sourceColumns:
      observation.fields.sourceColumns.map(column=>({header:column.header,rawValue:column.value}))}})),
      ...placeRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,
        kind:record.kind,fields:record.fields}))]});
  assert.deepEqual(compareTopoPasses({...input,passes:[rawValues,counted]}).issues,[]);
  const changed=pass('extraction',{...(extracted.output_json as any).result,
    observations:[{...compact[0],fields:{sourceColumns:compact[0]!.fields.sourceColumns.map(
      (column,index)=>index===1?{...column,value:'Invented'}:column)}},
      compact[1],...placeRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,
        kind:record.kind,fields:record.fields}))]});
  assert.ok(compareTopoPasses({...input,passes:[changed,counted]}).issues.some(issue=>
    issue.code==='model_source_columns'));
  const contradiction=pass('extraction',{...(extracted.output_json as any).result,
    observations:[{...compact[0],fields:{...compact[0]!.fields,grade:'Invented'}},
      compact[1],...placeRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,
        kind:record.kind,fields:record.fields}))]});
  assert.ok(compareTopoPasses({...input,passes:[contradiction,counted]}).issues.some(issue=>
    issue.code==='model_field_mismatch'&&issue.field==='grade'));
});

test('web cell display whitespace is compared while retained fields stay source-exact',()=>{
  const spacedColumns=(record:typeof routeRecords[number])=>(record.fields.sourceColumns as any[])
    .map(column=>({...column,header:` ${column.header}\n`,rawValue:` ${column.rawValue}  `}));
  const extracted=pass('extraction',{observations:[...routeRecords.map(record=>({
    sourceUnitKey:record.sourceUnitKey,kind:record.kind,
    fields:{...record.fields,name:' Same ',sourceColumns:spacedColumns(record)}})),
    ...placeRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,kind:record.kind,fields:record.fields}))],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const counted=pass('source_census',{rows:routeRecords.map((record,ordinal)=>({ordinal,
    fields:{...record.fields,name:' Same ',sourceColumns:spacedColumns(record),routeKind:record.kind}})),
    headings:units.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText),notes:[],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const result=compareTopoPasses({...input,records:structuredClone(records),passes:[extracted,counted]});
  assert.deepEqual(result.issues,[]);
  const retained=result.records.find(record=>record.kind==='sport_route')!;
  assert.equal(retained.fields.name,'Same');
  assert.deepEqual(retained.fields.sourceColumns,routeRecords[0]!.fields.sourceColumns);
  const changed=pass('source_census',{...(counted.output_json as any).result,
    rows:routeRecords.map((record,ordinal)=>({ordinal,fields:{...record.fields,
      sourceColumns:spacedColumns(record).map((column,index)=>index===1?{
        ...column,rawValue:'Same!'}:column),routeKind:record.kind}}))});
  assert.ok(compareTopoPasses({...input,passes:[extracted,changed]}).issues.some(issue=>
    issue.code==='source_census_columns'));
  const conflicting=pass('extraction',{...(extracted.output_json as any).result,
    observations:(extracted.output_json as any).result.observations.map((observation:any)=>
      observation.kind==='sport_route'?{...observation,fields:{...observation.fields,name:'Same!'}}:observation)});
  assert.ok(compareTopoPasses({...input,passes:[conflicting,counted]}).issues.some(issue=>
    issue.code==='model_field_mismatch'&&issue.field==='name'));
});

test('a standalone captured Location map label can be omitted from an area model observation',()=>{
  const locationPage:TopoPage={...page,artifact:{...(page.artifact as object),sections:[
    {heading:'Sector One',headingLevel:1,sectionKey:'h1',bodyText:'Area prose\nLocation',
      bodyBlockKeys:['body','map']}],textBlocks:[{blockKey:'body',text:'Area prose'},
      {blockKey:'map',text:'Location'}]}};
  const locationUnits=enumerateTopoUnits([locationPage]);
  const locationRecords=extractTopoRecords(locationUnits,[locationPage]);
  const locationInventoryHash=evidenceHash(locationUnits);
  const makePass=(kind:'extraction'|'source_census',result:unknown):TopoModelPass=>{
    const original=pass(kind,result);
    const output_json={...(original.output_json as object),inventorySha256:locationInventoryHash};
    return {...original,inventory_sha256:locationInventoryHash,output_json,
      output_sha256:evidenceHash(output_json)};
  };
  const observed=locationRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,kind:record.kind,
    fields:record.kind==='area'?{...record.fields,description:'Area prose'}:record.fields}));
  const extracted=makePass('extraction',{observations:observed,
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const counted=makePass('source_census',{rows:locationRecords.filter(record=>record.kind==='sport_route')
    .map((record,ordinal)=>({ordinal,fields:{...record.fields,routeKind:record.kind}})),
    headings:['Sector One'],notes:[],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const changed={...input,units:locationUnits,records:locationRecords,pages:[locationPage],
    inventorySha256:locationInventoryHash,passes:[extracted,counted]};
  const checked=compareTopoPasses(changed);
  assert.ok(!checked.issues.some(issue=>issue.code==='model_field_mismatch'));
  assert.equal(checked.records.find(record=>record.kind==='area')?.fields.description,
    'Area prose\nLocation','the deterministic record retains the complete cited source text');
  const withoutBlock:TopoPage={...locationPage,artifact:{...(locationPage.artifact as object),textBlocks:[]}};
  assert.ok(compareTopoPasses({...changed,pages:[withoutBlock]}).issues.some(issue=>
    issue.code==='model_field_mismatch'&&issue.field==='description'));
  const shortened=makePass('extraction',{observations:observed.map(item=>item.kind==='area'?{
    ...item,fields:{...item.fields,description:'Area'}}:item),
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  assert.ok(compareTopoPasses({...changed,passes:[shortened,counted]}).issues.some(issue=>
    issue.code==='model_field_mismatch'&&issue.field==='description'));
});

test('original HTML inline boundaries verify a complete note without accepting missing content',()=>{
  const rawHtmlBytes=Buffer.from('<p>There may be <b>error</b>s<span>.</span></p><p>Keep the full warning.</p>');
  const notePage:TopoPage={...page,rawHtmlBytes,
    rawSha256:createHash('sha256').update(rawHtmlBytes).digest('hex'),
    artifact:{...(page.artifact as object),textBlocks:[
      {blockKey:'first',tag:'p',text:'There may be error s .'},
      {blockKey:'last',tag:'p',text:'Keep the full warning.'}],sections:[
      {heading:'Sector One',headingLevel:1,sectionKey:'h1'},
      {heading:'Restrictions',headingLevel:2,sectionKey:'restriction',
        bodyText:'There may be error s .\nKeep the full warning.',bodyBlockKeys:['first','last']}]}};
  const noteUnits=enumerateTopoUnits([notePage]),noteRecords=extractTopoRecords(noteUnits,[notePage]);
  const makePass=(kind:'extraction'|'source_census',result:unknown):TopoModelPass=>{
    const original=pass(kind,result),inventory=evidenceHash(noteUnits);
    const output_json={...(original.output_json as object),inventorySha256:inventory};
    return {...original,inventory_sha256:inventory,raw_sha256:notePage.rawSha256!,output_json,
      output_sha256:evidenceHash(output_json)};
  };
  const extracted=makePass('extraction',{observations:noteRecords.map(record=>({
    sourceUnitKey:record.sourceUnitKey,kind:record.kind,fields:record.fields})),
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const base=(census.output_json as {result:{rows:unknown[]}}).result;
  const counted=makePass('source_census',{rows:base.rows,headings:['Sector One','Restrictions'],
    notes:[{heading:'Restrictions',text:'There may be errors. Keep the full warning.'}],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const changed={...input,units:noteUnits,records:noteRecords,pages:[notePage],
    inventorySha256:evidenceHash(noteUnits),passes:[extracted,counted]};
  const checked=compareTopoPasses(changed);
  assert.deepEqual(checked.issues,[]);
  assert.equal(checked.records.find(record=>record.fields.heading==='Restrictions')?.fields.text,
    'There may be error s .\nKeep the full warning.');
  const omitted=makePass('source_census',{...(counted.output_json as any).result,
    notes:[{heading:'Restrictions',text:'There may be errors.'}]});
  assert.ok(compareTopoPasses({...changed,passes:[extracted,omitted]}).issues.some(issue=>
    issue.code==='source_census_notes'));
  const withoutBytes={...notePage};delete withoutBytes.rawHtmlBytes;
  assert.ok(compareTopoPasses({...changed,pages:[withoutBytes]}).issues.some(issue=>
    issue.code==='source_census_notes'));
});

test('web census ignores display whitespace but retains every word in headings and safety notes',()=>{
  const notePage:TopoPage={...page,artifact:{...(page.artifact as object),sections:[
    {heading:'Sector One',headingLevel:1,sectionKey:'h1'},
    {heading:'Restrictions',headingLevel:2,sectionKey:'restriction',
      bodyText:'No restrictions.\u200b No more than 12 climbers.'}]}};
  const noteUnits=enumerateTopoUnits([notePage]);
  const noteRecords=extractTopoRecords(noteUnits,[notePage]);
  const observed=pass('extraction',{observations:noteRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,
    kind:record.kind,fields:record.fields})),imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const base=(census.output_json as {result:{rows:unknown[]}}).result;
  const checked=pass('source_census',{rows:base.rows,headings:['Sector\nOne','Restrictions'],
    notes:[{heading:'Restrictions',text:'No restrictions.\nNo more than 12 climbers.'}],
    imageRegions:[{regionKey:'page',decision:'no_route_labels',labels:[]}]});
  const changed={...input,units:noteUnits,records:noteRecords,pages:[notePage],passes:[observed,checked]};
  assert.ok(!compareTopoPasses(changed).issues.some(issue=>
    ['source_census_headings','source_census_notes'].includes(issue.code)));
  const incorrect=pass('source_census',{...(checked.output_json as any).result,
    notes:[{heading:'Restrictions',text:'Climbing is forbidden.'}]});
  assert.ok(compareTopoPasses({...changed,passes:[observed,incorrect]}).issues.some(issue=>
    issue.code==='source_census_notes'));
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
  assert.ok(!result.issues.some(issue=>issue.code==='census_record_difference'),
    'missing normalized fields must not cascade from an ordered-cell mismatch');
  const explicit=pass('source_census',{...(census.output_json as any).result,
    rows:[{ordinal:0,fields:{sourceColumns:[{columnIndex:0,header:'#',rawValue:'8'}],
      grade:'Invented'}},(census.output_json as any).result.rows[1]]});
  assert.ok(compareTopoPasses({...input,passes:[extraction,explicit]}).issues.some(issue=>
    issue.code==='census_record_difference'&&issue.field==='grade'));
});

test('a missing census route kind remains a blocking source discrepancy',()=>{
  const changed=pass('source_census',{...(census.output_json as any).result,
    rows:(census.output_json as any).result.rows.map((row:any,index:number)=>{
      if(index!==0)return row;
      const {routeKind:_routeKind,...fields}=row.fields;
      return {...row,fields};
    })});
  const result=compareTopoPasses({...input,passes:[extraction,changed]});
  assert.ok(result.issues.some(issue=>issue.code==='source_census_route_kind'&&
    issue.sourceUnitKey===routeUnits[0]!.key));
});

test('one source-only census retry supersedes its erroneous first census',()=>{
  const rows=(census.output_json as any).result.rows;
  const wrong=pass('source_census',{...(census.output_json as any).result,
    rows:[{...rows[0],fields:{...rows[0].fields,name:'Changed'}},rows[1]]});
  assert.ok(compareTopoPasses({...input,passes:[extraction,wrong]}).issues
    .some(issue=>issue.code==='census_record_difference'));
  const retry={...pass('source_census',(census.output_json as any).result),
    id:'00000000-0000-4000-8000-000000000013',pass_kind:'discrepancy_retry'};
  assert.deepEqual(compareTopoPasses({...input,passes:[extraction,wrong,retry]}).issues,[]);
});

test('later targeted recovery selects current evidence without rewriting earlier passes',()=>{
  const result=(census.output_json as any).result;
  const wrong=pass('source_census',{...result,headings:['Incorrect heading']});
  const earlier={...wrong,pass_kind:'discrepancy_retry',pass_number:2};
  const recovered={...census,pass_kind:'discrepancy_retry',pass_number:4};
  const retained=structuredClone(earlier);
  assert.deepEqual(compareTopoPasses({...input,passes:[extraction,wrong,recovered,earlier]}).issues,[]);
  assert.deepEqual(earlier,retained);
});

test('one retry cycle can replace extraction and census independently on the same page',()=>{
  const originalExtraction=(extraction.output_json as any).result;
  const originalCensus=(census.output_json as any).result;
  const wrongExtraction=pass('extraction',{...originalExtraction,observations:
    originalExtraction.observations.map((item:any,index:number)=>index===0?{
      ...item,fields:{...item.fields,grade:'Invented'}}:item)});
  const wrongCensus=pass('source_census',{...originalCensus,headings:['Invented heading']});
  const issues=compareTopoPasses({...input,passes:[wrongExtraction,wrongCensus]}).issues;
  assert.ok(issues.some(issue=>issue.code==='model_field_mismatch'));
  assert.ok(issues.some(issue=>issue.code==='source_census_headings'));
  const extractionRetry={...pass('extraction',originalExtraction),
    id:'00000000-0000-4000-8000-000000000014',pass_kind:'discrepancy_retry'};
  const censusRetry={...pass('source_census',originalCensus),
    id:'00000000-0000-4000-8000-000000000015',pass_kind:'discrepancy_retry',pass_number:2};
  assert.deepEqual(compareTopoPasses({...input,passes:[wrongExtraction,wrongCensus,
    extractionRetry,censusRetry]}).issues,[]);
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

test('PDF paragraph line wrapping preserves words, accents, punctuation and source values',()=>{
  const description='CS com a m.e. na pinça e m.d. no áplat à esq do bloco, seguir em travessia para a direita. EXPO!';
  const firstAscent='Ricardo Alves, Jul 2002';
  const printed={name:'Same',grade:'6a',label:'7',sectorName:'Sector One',description,
    firstAscent,sitStart:false,classification:'∗∗∗∗',safetyWarnings:['EXPO']};
  const pdfUnits=units.map(unit=>{
    if(unit.key!==routeUnits[0]!.key)return unit;
    const {columns:_columns,...rest}=unit;
    return {...rest,fieldHints:printed};
  });
  const pdfRecords=records.map(record=>record.sourceUnitKey===routeUnits[0]!.key?
    {...record,fields:{...record.fields,...printed}}:record);
  const extracted=pass('extraction',{...(extraction.output_json as any).result,
    observations:pdfRecords.map(record=>({sourceUnitKey:record.sourceUnitKey,
      kind:record.kind,fields:record.fields}))});
  const count=(changes:Record<string,unknown>)=>pass('source_census',{
    ...(census.output_json as any).result,
    rows:(census.output_json as any).result.rows.map((row:any,index:number)=>index===0?
      {...row,fields:{...row.fields,...printed,...changes}}:row)});
  const check=(changes:Record<string,unknown>)=>compareTopoPasses({...input,
    units:pdfUnits,records:structuredClone(pdfRecords),passes:[extracted,count(changes)]});
  const wrapped=check({description:description.replace('em travessia','em\ntravessia'),
    firstAscent:'Ricardo Alves,\nJul 2002'});
  assert.deepEqual(wrapped.issues,[]);
  assert.equal(wrapped.records[0]!.fields.description,description);
  assert.equal(wrapped.records[0]!.fields.firstAscent,firstAscent);
  for(const changes of [
    {description:description.replace('à esq','a esq')},
    {description:description.replace('esq do','esq. do')},
    {description:description.replace(' EXPO!','')},
    {firstAscent:'Ricardo Alves, Jul 2003'},
    {name:'Sa\nme'}, {grade:'6 a'},
  ]) {
    const result=check(changes);
    assert.ok(result.issues.some(issue=>issue.code==='source_census_field'));
    assert.ok(result.issues.some(issue=>issue.code==='census_record_difference'));
  }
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

test('a human diagram label requires one cited printed route on the checked page',()=>{
  assert.equal(citedPrintedRouteLabelLinked(units,records,pageId,'7'),false,
    'the repeated printed number is ambiguous');
  assert.equal(citedPrintedRouteLabelLinked([routeUnits[0]!],[routeRecords[0]!],pageId,'7'),false,
    'a web table number cannot identify a reused gallery image');
  const {columns:_columns,...pdfUnit}=routeUnits[0]!;
  const pdfRecord={...routeRecords[0]!,citations:{...routeRecords[0]!.citations,
    label:{...routeRecords[0]!.citations.label!,sourceText:pdfUnit.rawText,locator:pdfUnit.locator}}};
  assert.equal(citedPrintedRouteLabelLinked([pdfUnit],[pdfRecord],pageId,'7'),true);
  assert.equal(citedPrintedRouteLabelLinked([routeUnits[0]!],[routeRecords[0]!],
    '00000000-0000-4000-8000-000000000002','7'),false);
  const {label:_label,...citations}=pdfRecord.citations;
  const uncited={...pdfRecord,citations};
  assert.equal(citedPrintedRouteLabelLinked([pdfUnit],[uncited],pageId,'7'),false);
});

test('a visually checked PDF diagram label may cite adjacent rows sharing one printed number',()=>{
  const sharedUnits=routeUnits.map(({columns:_columns,...unit},index)=>({...unit,
    locator:{routeOrdinal:index,source:'native_pdf_layout'},
    fieldHints:{label:'7',labelState:'printed',sectorName:'Sector One'}}));
  const sharedRecords=routeRecords.map((record,index)=>({...record,
    citations:{...record.citations,label:{sourceUnitKey:sharedUnits[index]!.key,pageId,
      sourceText:sharedUnits[index]!.rawText,locator:sharedUnits[index]!.locator}}}));
  assert.equal(citedPrintedRouteLabelLinked(sharedUnits,sharedRecords,pageId,'7'),true);
  const separate=[sharedUnits[0]!,{...sharedUnits[1]!,locator:{routeOrdinal:3,source:'native_pdf_layout'}}];
  const separateRecords=[sharedRecords[0]!,{...sharedRecords[1]!,citations:{...sharedRecords[1]!.citations,
    label:{...sharedRecords[1]!.citations.label!,locator:separate[1]!.locator}}}];
  assert.equal(citedPrintedRouteLabelLinked(separate,separateRecords,pageId,'7'),false);
});

test('two matching image passes can link a native PDF number to its exact cited row',()=>{
  const printed={name:'Same',grade:'6a',label:'7',sectorName:'SECTOR ONE',description:'',
    firstAscent:'',sitStart:false,classification:'',safetyWarnings:[]};
  const {columns:_columns,...originalUnit}=routeUnits[0]!;
  const pdfUnit={...originalUnit,locator:{source:'native_pdf_layout',routeOrdinal:0},fieldHints:printed};
  const pdfRecord={...routeRecords[0]!,fields:printed,citations:{...routeRecords[0]!.citations,
    label:{sourceUnitKey:pdfUnit.key,pageId,sourceText:pdfUnit.rawText,locator:pdfUnit.locator}}};
  const make=(kind:'extraction'|'source_census',labels=['7'])=>pass(kind,kind==='extraction'?{
    observations:[{sourceUnitKey:pdfUnit.key,kind:pdfRecord.kind,fields:printed}],
    imageRegions:[{regionKey:'page',decision:'cited_labels',labels}]}:{
    rows:[{ordinal:0,fields:{...printed,routeKind:pdfRecord.kind}}],headings:[],notes:[],
    imageRegions:[{regionKey:'page',decision:'cited_labels',labels}]});
  const pdfInput={...input,units:[pdfUnit],records:[pdfRecord],passes:[make('extraction'),make('source_census')]};
  assert.deepEqual(compareTopoPasses(pdfInput).issues,[]);
  const unagreed=compareTopoPasses({...pdfInput,passes:[make('extraction',['8']),make('source_census')]});
  assert.ok(unagreed.issues.some(issue=>issue.code==='uncited_image_label'));
  assert.ok(unagreed.issues.some(issue=>issue.code==='image_pass_disagreement'));
  const missingCitation={...pdfRecord,citations:{}};
  assert.ok(compareTopoPasses({...pdfInput,records:[missingCitation]}).issues.some(issue=>
    issue.code==='uncited_image_label'));
  assert.ok(compareTopoPasses({...pdfInput,units:[{...pdfUnit,columns:routeUnits[0]!.columns!}]}).issues.some(issue=>
    issue.code==='uncited_image_label'),'a web gallery cannot use this PDF linkage');
  assert.ok(compareTopoPasses({...pdfInput,units:[{...pdfUnit,locator:{...pdfUnit.locator,source:'rendered_html'}}]}).issues.some(issue=>
    issue.code==='uncited_image_label'),'only native PDF layout establishes the shared-page binding');
  const bareNumber=compareTopoPasses({...pdfInput,passes:[make('extraction',['8']),make('source_census',['8'])]});
  assert.ok(bareNumber.issues.some(issue=>issue.code==='uncited_image_label'));
});
