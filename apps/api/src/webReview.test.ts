import test from 'node:test';
import assert from 'node:assert/strict';
import {evidenceHash} from './evidenceReviewStore.js';
import {buildWebSourceContext,capturedContentLinks,WEB_REVIEW_RECIPE} from './webSourceContext.js';
import {enumerateTopoUnits,verifyTopoRecords,type TopoPage} from './topoRecords.js';
import {webReviewRecords} from './webReviewRecords.js';
import {verifyWebSemantics,webTextUnits} from './webSemantics.js';
import {projectWebFacts} from './webFactProjection.js';
import {compareTopoPasses,type TopoModelPass} from './topoSourceVerifier.js';
import {deliveryCitations} from './approvedDelivery.js';

const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`;
const origin='https://www.cabodaroca.pt';
const routePage=(n:number,lang:string,continuation=false):TopoPage=>{
  const base=`${origin}${lang==='en'?'/en':''}/sectores/cinzentos`,sourceUrl=base+(continuation?'?comp-m5wmiij0_page=2':'');
  const values=continuation?['7','Bloco do Abano 7','?','Boulder Abano','Boulder']:['1','Via da crista','III','Cinzentos','Single'];
  return {id:id(n),pageNumber:n,sourceTitle:'Guincho',sourceUrl,artifact:{source:{kind:'web_snapshot'},
    webSnapshot:{hreflang:[{url:`${origin}/sectores/cinzentos`,language:'pt-pt'},{url:`${origin}/en/sectores/cinzentos`,language:'en-gb'}],nextLinks:continuation?[]:[`${base}?comp-m5wmiij0_page=2`]},
    sections:[{sectionKey:'heading',heading:'Guincho',headingLevel:1,bodyText:''}],
    tables:[{tableKey:'routes',headers:['#','Route Name','Grade','Sub Sector','Type'],rows:[{rowIndex:0,text:values.join(' | '),cells:values.map((text,columnIndex)=>({text,columnIndex}))}]}]}};
};
const overview=(n:number,lang:string):TopoPage=>({id:id(n),pageNumber:n,sourceTitle:'Guincho',sourceUrl:`${origin}${lang==='en'?'/en':''}/norte-zonas/cinzentos`,
  artifact:{source:{kind:'web_snapshot'},webSnapshot:{hreflang:[{url:`${origin}/norte-zonas/cinzentos`,language:'pt-pt'},{url:`${origin}/en/norte-zonas/cinzentos`,language:'en-gb'}]},
    sections:[{sectionKey:'h1',heading:'Guincho',headingLevel:1},{sectionKey:'h2',heading:'SECTORS',headingLevel:2}]}});
const pages=[overview(2,'en'),routePage(10,'en'),overview(42,'pt'),routePage(50,'pt'),routePage(82,'en',true),routePage(92,'pt',true)];
const links=Object.fromEntries([2,42].map(n=>[id(n),capturedContentLinks(`<main><a href="${origin}${n===2?'/en':''}/sectores/cinzentos">Cinzentos</a></main>`,origin)]));
const context=buildWebSourceContext(pages,links),units=enumerateTopoUnits(pages),records=webReviewRecords(units,pages,context);
const databasePages=pages.map(p=>({id:p.id,page_number:p.pageNumber,source_url:p.sourceUrl,source_title:p.sourceTitle,artifact:p.artifact}));

test('retained place links group exact overview/detail/continuation pages with Portuguese first',()=>{
  assert.equal(context.groups.length,1);assert.equal(context.groups[0]!.title,'Guincho');
  assert.deepEqual(context.groups[0]!.pageIds.map(s=>Number(s.slice(-3))),[42,50,92,2,10,82]);
  assert.deepEqual(context.pages.map(p=>p.role),['overview','details','continuation','overview','details','continuation']);
  assert.deepEqual(context.issues,[]);
  assert.deepEqual(buildWebSourceContext([...pages].reverse(),links).groups,context.groups);
});

test('Guincho routes retain row-specific sectors and parent overview evidence',()=>{
  const crista=records.find(r=>r.fields.name==='Via da crista'&&r.citations.name?.pageId===id(50))!;
  const abano=records.find(r=>r.fields.name==='Bloco do Abano 7'&&r.citations.name?.pageId===id(92))!;
  assert.equal(crista.fields.sectorName,'Cinzentos');assert.equal(abano.fields.sectorName,'Boulder Abano');
  assert.equal(abano.kind,'boulder_problem');assert.equal(abano.fields.grade,'?');
  assert.equal(crista.citations.parentAreaRecordKey?.pageId,id(42));
  assert.notEqual(crista.fields.parentSectorRecordKey,abano.fields.parentSectorRecordKey);
});

test('continuations follow retained next links even when captured out of order',()=>{
  const first=routePage(50,'pt'),second=routePage(99,'pt',true),third=routePage(4,'pt',true);
  third.sourceUrl=`${origin}/sectores/cinzentos?comp-m5wmiij0_page=3`;
  (second.artifact as any).webSnapshot.nextLinks=[third.sourceUrl];
  assert.deepEqual(buildWebSourceContext([third,second,first]).groups[0]!.pageIds,[first.id,second.id,third.id]);
});

test('translated route identities combine both citations, preserve conflicts, and await proof',()=>{
  const changed=structuredClone(databasePages);(changed.find(p=>p.id===id(10))!.artifact as any).tables[0].rows[0].cells[2].text='IV';
  const projection=projectWebFacts({pages:changed,context,passes:[]});
  const routes=projection.subjects.filter(s=>['sport_route','boulder_problem'].includes(s.kind));
  assert.equal(routes.length,2);const route=routes.find(s=>s.fields.name==='Via da crista')!;
  assert.equal(route.page.id,id(50));assert.equal(route.fields.grade,'III');assert.equal(route.alternatives?.grade?.[0]?.value,'IV');
  assert.deepEqual(new Set(route.allCitations?.name.map((c:any)=>c.pageId)),new Set([id(10),id(50)]));
  assert.equal(route.ready,false);
});

test('same-language duplicate route identity remains ambiguous instead of collapsing by name or label',()=>{
  const repeated=structuredClone(databasePages);const rows=(repeated.find(p=>p.id===id(50))!.artifact as any).tables[0].rows;
  rows.push({...structuredClone(rows[0]),rowIndex:1});
  const routes=projectWebFacts({pages:repeated,context,passes:[]}).subjects.filter(s=>s.fields.name==='Via da crista');
  assert.equal(routes.length,3);assert.ok(routes.every(s=>s.uncertain));
});

test('semantic verification separates historical/context prose and extracts genuine mixed-section warnings',()=>{
  const page:TopoPage={id:id(200),pageNumber:1,sourceUrl:`${origin}/history`,artifact:{source:{kind:'web_snapshot'},sections:[
    {sectionKey:'history',headingLevel:6,heading:'History',bodyText:'Fishermen formed these beautiful trails over generations.'},
    {sectionKey:'comments',headingLevel:6,heading:'Comments',bodyText:'An impressive view. Bring slings at least 3 metres long.'}]}};
  const sourceUnits=enumerateTopoUnits([page]);const prose=webTextUnits(sourceUnits);
  const semantic=prose.map(u=>({sourceUnitKey:u.key,contextKind:u.fieldHints?.sectionHeading==='History'?'history':'description',
    notes:u.fieldHints?.sectionHeading==='Comments'?[{kind:'safety_note',text:'Bring slings at least 3 metres long.',placeName:'',temporalScope:'operational',rationale:'Concrete equipment instruction'}]:[]}));
  const checked=verifyWebSemantics(page,sourceUnits,semantic,semantic);
  assert.deepEqual(checked.issues,[]);assert.equal(checked.context.length,2);assert.equal(checked.records.length,1);
  assert.equal(checked.records[0]!.kind,'safety_note');assert.equal(checked.records[0]!.fields.text,'Bring slings at least 3 metres long.');
  const receipt=verifyTopoRecords(sourceUnits,checked.records,{pages:[page],actualPageCount:1,captureComplete:true,sourceReadable:true,
    semanticWebPageIds:[page.id],independentSourceCheckPassed:true});
  assert.deepEqual(receipt.issues.map(i=>i.code),['no_route_rows']);
  const different=structuredClone(semantic);different[0]!.contextKind='description';
  assert.ok(verifyWebSemantics(page,sourceUnits,semantic,different).issues.some(i=>i.code==='source_census_semantics'));
  assert.ok(verifyWebSemantics(page,sourceUnits,semantic,[]).issues.length>0);
});

test('semantic agreement compares exact classified coverage despite sentence grouping',()=>{
  const first='Park at the fort. Follow the northern trail.',second='Use the alternative parking only in summer.';
  const page:TopoPage={id:id(201),pageNumber:1,artifact:{source:{kind:'web_snapshot'},sections:[
    {sectionKey:'access',headingLevel:4,heading:'Approach',bodyText:`${first}\n\n${second}`}]}};
  const sourceUnits=enumerateTopoUnits([page]),unit=webTextUnits(sourceUnits)[0]!;
  const note=(text:string)=>({kind:'access_note',text,placeName:'',temporalScope:'operational',rationale:'Printed access instruction'});
  const split=[{sourceUnitKey:unit.key,contextKind:'none',notes:[note(first),note(second)]}];
  const joined=[{sourceUnitKey:unit.key,contextKind:'none',notes:[note(`${first} ${second}`)]}];
  const checked=verifyWebSemantics(page,sourceUnits,split,joined);
  assert.deepEqual(checked.issues,[]);
  assert.equal(checked.records.length,1);
  assert.equal(checked.records[0]!.fields.text,`${first} ${second}`);
  assert.deepEqual(verifyWebSemantics(page,sourceUnits,joined,split).records,checked.records);
  for(const notes of [[note(first)],[note(first),note(first),note(second)],
    [note(first),{...note(second),temporalScope:'historical'}],
    [{...note(`${first} ${second}`),kind:'safety_note'}]]){
    const different=[{...joined[0]!,notes}];
    assert.ok(verifyWebSemantics(page,sourceUnits,split,different).issues.some(i=>i.code==='source_census_semantics'));
  }
});

test('new recipe refuses legacy passes and requires explicit independent sector assignment',()=>{
  const selected=pages.find(p=>p.id===id(50))!,local=units.filter(u=>u.pageId===selected.id),base=webReviewRecords(local,[selected],context);
  const hash='a'.repeat(64),inventory=evidenceHash(local),imageRegions=[{regionKey:'page',decision:'no_route_labels',labels:[]}];
  const results={extraction:{observations:base.filter(r=>r.kind!=='sector').map(r=>({sourceUnitKey:r.sourceUnitKey,kind:r.kind,fields:r.fields})),semantics:[],imageRegions},
    source_census:{rows:base.filter(r=>r.kind==='sport_route').map((r,ordinal)=>({ordinal,fields:{...r.fields,routeKind:r.kind}})),headings:['Guincho'],notes:[],semantics:[],imageRegions}};
  const passes:TopoModelPass[]=Object.entries(results).map(([kind,result],index)=>{
    const output_json={schemaVersion:2,recipe:WEB_REVIEW_RECIPE,contextSha256:context.sha256,pageId:selected.id,sourceEvidenceSha256:hash,
      sourceSha256:hash,runSha256:hash,inventorySha256:inventory,imageSha256:hash,result};
    return {id:id(300+index),source_page_id:selected.id,pass_kind:kind,pass_number:1,source_evidence_sha256:hash,source_sha256:hash,run_sha256:hash,
      inventory_sha256:inventory,image_sha256:hash,raw_sha256:null,model:'configured-native-model',reasoning_effort:'high',output_json,output_sha256:evidenceHash(output_json)};
  });
  const input={units:local,records:base,pages:[selected],passes,sourceEvidenceSha256:hash,inventorySha256:inventory,sourceSha256:hash,runSha256:hash,imageSha256ByPage:{[selected.id]:hash},webContext:context};
  assert.deepEqual(compareTopoPasses(input).issues,[]);
  const missing=structuredClone(passes);delete (missing[1]!.output_json as any).result.rows[0].fields.sectorName;missing[1]!.output_sha256=evidenceHash(missing[1]!.output_json);
  assert.ok(compareTopoPasses({...input,passes:missing}).issues.some(i=>i.field==='sectorName'));
  const stale=structuredClone(passes);(stale[0]!.output_json as any).schemaVersion=1;stale[0]!.output_sha256=evidenceHash(stale[0]!.output_json);
  assert.ok(compareTopoPasses({...input,passes:stale}).issues.some(i=>i.code==='stale_model_pass'));
});

test('delivery validates every supporting citation and rejects evidence from another source',()=>{
  const citation={sourceDocumentId:id(400),pageId:id(50),pageNumber:50,sourceText:'Via da crista',locator:{},evidenceSha256:'a'.repeat(64),imageUrl:null};
  const fact={citation:{...citation,locator:{supportingCitations:[{...citation,pageId:id(10),pageNumber:10}]}}};
  assert.equal(deliveryCitations([fact as any]).length,2);
  fact.citation.locator.supportingCitations[0]!.sourceDocumentId=id(401);
  assert.throws(()=>deliveryCitations([fact as any]),/same captured source/u);
});

test('index rows require a unique linked route and preserve ambiguous multi-place scope',()=>{
  const index:TopoPage={id:id(500),pageNumber:500,sourceTitle:'Sport',sourceUrl:`${origin}/sport`,artifact:{source:{kind:'web_snapshot'},
    sections:[{sectionKey:'multi',heading:'Guincho / Other place',headingLevel:2,domPath:'main > section:nth-child(1) > h2'}],
    tables:[{tableKey:'index',domPath:'main > section:nth-child(1) > table',headers:['#','Route Name','Grade','Type'],
      rows:[{rowIndex:0,domPath:'main > section:nth-child(1) > table > tr:nth-child(1)',text:'1 | Via da crista | III | Single',cells:['1','Via da crista','III','Single'].map((text,columnIndex)=>({text,columnIndex}))},
        {rowIndex:1,domPath:'main > section:nth-child(1) > table > tr:nth-child(2)',text:'2 | Unmatched route | V | Single',cells:['2','Unmatched route','V','Single'].map((text,columnIndex)=>({text,columnIndex}))}]}]}};
  const all=[...pages,index],linked={...links,[index.id]:[{url:`${origin}/sectores/cinzentos`,label:'Explore sector',scopeHeading:'Guincho / Other place'}]};
  const graph=buildWebSourceContext(all,linked),sourceUnits=enumerateTopoUnits(all),sourceRecords=webReviewRecords(sourceUnits,all,graph);
  const matched=sourceRecords.find(r=>r.fields.name==='Via da crista'&&r.citations.name?.pageId===index.id)!;
  const unmatched=sourceRecords.find(r=>r.fields.name==='Unmatched route')!;
  assert.equal(matched.fields.sectorName,'Cinzentos');assert.equal(matched.citations.sectorName?.pageId,id(50));
  assert.equal(unmatched.fields.sectorName,'');assert.equal(unmatched.fields.sourceScope,'Guincho / Other place');
  const projection=projectWebFacts({pages:all.map(p=>({id:p.id,page_number:p.pageNumber,source_url:p.sourceUrl,source_title:p.sourceTitle,artifact:p.artifact})),context:graph,passes:[]});
  const route=projection.subjects.filter(s=>s.fields.name==='Via da crista');assert.equal(route.length,1);
  assert.deepEqual(new Set(route[0]!.allCitations?.name.map((c:any)=>c.pageId)),new Set([id(10),id(50),index.id]));
  assert.equal(route[0]!.groupKey,context.groups[0]!.key);
  const unrelated=buildWebSourceContext(all,{...links,[index.id]:[{...linked[index.id]![0]!,scopeHeading:'Unrelated heading'}]});
  assert.equal(webReviewRecords(sourceUnits,all,unrelated).find(r=>r.key===matched.key)!.fields.sectorName,'');
});

test('a completed place group becomes reviewable independently and stale passes cannot grant readiness',()=>{
  const other:TopoPage={id:id(600),pageNumber:600,sourceTitle:'Elsewhere',sourceUrl:`${origin}/sectores/elsewhere`,artifact:{source:{kind:'web_snapshot'},
    sections:[{sectionKey:'h1',heading:'Elsewhere',headingLevel:1}]}};
  const all=[...pages,other],graph=buildWebSourceContext(all,links),sourceUnits=enumerateTopoUnits(all),sourceRecords=webReviewRecords(sourceUnits,all,graph);
  const hash='a'.repeat(64),inventory=evidenceHash(sourceUnits);
  const passes:TopoModelPass[]=pages.flatMap((page,index)=>{
    const ownUnits=sourceUnits.filter(u=>u.pageId===page.id),ownRecords=sourceRecords.filter(r=>ownUnits.some(u=>u.key===r.sourceUnitKey));
    const imageRegions=[{regionKey:'page',decision:'no_route_labels',labels:[]}];
    const results={extraction:{observations:ownRecords.filter(r=>r.kind!=='sector'||ownUnits.find(u=>u.key===r.sourceUnitKey)?.kind==='place_heading')
      .map(r=>({sourceUnitKey:r.sourceUnitKey,kind:r.kind,fields:r.fields})),semantics:[],imageRegions},
      source_census:{rows:ownUnits.filter(u=>u.kind==='route_row').map((u,ordinal)=>({ordinal,fields:{...ownRecords.find(r=>r.sourceUnitKey===u.key&&r.kind!=='sector')!.fields,
        routeKind:ownRecords.find(r=>r.sourceUnitKey===u.key&&r.kind!=='sector')!.kind}})),headings:ownUnits.filter(u=>u.kind==='place_heading').map(u=>u.rawText),notes:[],semantics:[],imageRegions}};
    return Object.entries(results).map(([kind,result],at)=>{
      const output_json={schemaVersion:2,recipe:WEB_REVIEW_RECIPE,contextSha256:graph.sha256,pageId:page.id,sourceEvidenceSha256:hash,sourceSha256:hash,
        runSha256:hash,inventorySha256:inventory,imageSha256:hash,result};
      return {id:id(700+index*2+at),source_page_id:page.id,pass_kind:kind,pass_number:1,source_evidence_sha256:hash,source_sha256:hash,run_sha256:hash,
        inventory_sha256:inventory,image_sha256:hash,raw_sha256:null,model:'configured-native-model',reasoning_effort:'high',output_json,output_sha256:evidenceHash(output_json)};
    });
  });
  const input={pages:all.map(p=>({id:p.id,page_number:p.pageNumber,source_url:p.sourceUrl,source_title:p.sourceTitle,artifact:p.artifact})),context:graph,passes,
    job:{source_sha256:hash,source_evidence_sha256:hash,run_sha256:hash,inventory_sha256:inventory,input_json:{recipe:WEB_REVIEW_RECIPE,contextSha256:graph.sha256,pages:all.map(p=>({id:p.id,imageSha256:hash}))}}};
  const projection=projectWebFacts(input);assert.deepEqual(projection.issues,[]);assert.deepEqual(projection.verifiedGroupKeys,[context.groups[0]!.key]);
  assert.ok(projection.subjects.filter(s=>s.fields.areaName==='Guincho').every(s=>s.ready));
  assert.equal(projection.subjects.find(s=>s.fields.name==='Elsewhere')!.ready,false);
  const stale=structuredClone(input);stale.passes[0]!.source_sha256='b'.repeat(64);
  assert.equal(projectWebFacts(stale).verifiedGroupKeys.length,0);
});
