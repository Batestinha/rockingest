import assert from 'node:assert/strict';
import test from 'node:test';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {locateCitation,presentWorkspace,validBox,citationLocations} from './factPresentation.js';

test('current HTML print captures resolve exact text to retained layout boxes, including wrapped table rows',()=>{
  const hash='a'.repeat(64),html='b'.repeat(64);
  const segments=[{domPath:'body:nth-of-type(1) > h1:nth-of-type(1)',text:'Bikini',boundingBox:{x:.03,y:.02,width:.2,height:.01}},
    {domPath:'body:nth-of-type(1) > table:nth-of-type(1) > tbody:nth-of-type(1) > tr:nth-of-type(2)',text:'Trikini',boundingBox:{x:.1,y:.2,width:.15,height:.01}},
    {domPath:'body:nth-of-type(1) > table:nth-of-type(1) > tbody:nth-of-type(1) > tr:nth-of-type(2)',text:'6c+/7a',boundingBox:{x:.3,y:.2,width:.1,height:.01}}];
  const locations={version:'captured-html-print-locations-v1',imageSha256:hash,normalizedHtmlSha256:html,width:1200,height:3400,segments};
  const page={id:'page',page_number:1,width:1200,height:3400,visual_locations:locations,
    artifact:{webSnapshot:{normalizedHtml:{sha256:html},visualEvidence:{renderer:'captured-html-print-v1',sha256:hash}}}};
  assert.deepEqual(locateCitation({sourceText:'Trikini | 6c+/7a',locator:{domPath:'old-capture-path'}},page).boxes,segments.slice(1).map(s=>s.boundingBox));
  assert.deepEqual(locateCitation({sourceText:'Trikini | 6c+/7a'},{...page,visual_locations:{...locations,imageSha256:'c'.repeat(64)}}).boxes,[]);
  assert.deepEqual(locateCitation({sourceText:'Trikini | 6c+/7a'},{...page,visual_locations:{...locations,segments:[...segments,...segments]}}).boxes,[],'ambiguous text is never assigned a guessed rectangle');
});
test('HTML table cells split across printed sheets keep their source column order',()=>{
  const path='body:nth-of-type(1) > main:nth-of-type(1) > table:nth-of-type(1) > tbody:nth-of-type(1) > tr:nth-of-type(1)';
  const segment=(cell:number,text:string,y:number)=>({domPath:`${path} > td:nth-of-type(${cell})`,text,boundingBox:{x:.1*cell,y,width:.1,height:.01}});
  const segments=[segment(1,'Paulo Roxo,',.48),segment(2,'6c',.48),segment(1,'Yolanda Safont',.51)];
  const page={id:'p',page_number:1,width:1200,height:3400,artifact:{webSnapshot:{normalizedHtml:{sha256:'b'},
    visualEvidence:{renderer:'captured-html-print-v1',sha256:'a',locations:{version:'captured-html-print-locations-v1',imageSha256:'a',normalizedHtmlSha256:'b',width:1200,height:3400,segments}}},
    tables:[{tableKey:'t',rows:[{rowIndex:0,domPath:path,cells:[1,2].map((n)=>({columnIndex:n-1,domPath:`${path} > td:nth-of-type(${n})`}))}]}]}};
  assert.equal(locateCitation({sourceText:'Paulo Roxo, Yolanda Safont | 6c',locator:{tableKey:'t',rowIndex:0,domPath:path}},page).boxes.length,3);
});
import {resolveFeedback} from './factFeedback.js';
import {exactRepairCoverage} from './factFeedbackRepair.js';

test('native PDF cells locate the source row, not the whole table or a fabricated ordinal band',()=>{
  const cells=[['3',.0656,.133744,.00749,.01065],['Trikini',.09805,.134008,.04103,.01057],
    ['CS',.27401,.134008,.01718,.01057],['6c+/7a',.31573,.134008,.03760,.01057],
    ['∗∗∗∗',.38608,.131489,.03034,.01309],['CS em baixo na fenda e seguir para a direita com invertida e réglets.',.44434,.134011,.32123,.00915],
    ['Ricardo Alves, Jun 2002',.80861,.134011,.11612,.00915]] as const;
  const blocks=cells.map(([text,x,y,width,height])=>({text,boundingBox:{x,y,width,height}}));
  const citation={sourceText:cells.map(cell=>cell[0]).join('  '),locator:{routeOrdinal:2,lineIndex:6,
    tableBoundingBox:{x:.0489,y:.0554,width:.9033,height:.3833}}};
  const page={id:'p2',page_number:2,artifact:{nativeTextBlocks:blocks,textBlocks:blocks}};
  const found=locateCitation(citation,page);
  assert.equal(found.boxes.length,1);const box=found.boxes[0]!;
  assert.equal(box.x,.0489);assert.equal(box.width,.9033);
  assert.ok(box.y>.13&&box.y<.14);assert.ok(box.height<.02);
  assert.equal(locateCitation({sourceText:'Unknown text',locator:citation.locator},page).boxes.length,0);
  assert.equal(validBox({x:.99,y:0,width:.2,height:.1}),null);
  assert.equal(validBox({x:0,y:0,width:NaN,height:.1}),null);
  assert.equal(locateCitation({sourceText:'Repeated'}, {id:'p',page_number:1,artifact:{nativeTextBlocks:[
    {text:'Repeated',boundingBox:{x:0,y:.1,width:.4,height:.02}},
    {text:'Repeated',boundingBox:{x:0,y:.6,width:.4,height:.02}}]}}).boxes.length,0);
});
test('captured website text resolves to rectangles on its immutable evidence sheet',()=>{
  const quote='Esses trilhos acabam por morrer em verticais precipícios de granito cor de fogo, os quais, por sua vez, detêm uma outra espécie de caminhos, mais difíceis e de traçado invisível.';
  const page={id:'web-page',page_number:1,width:1600,height:2403,source_url:'https://www.cabodaroca.pt/',
    source_title:'Intro | Cabo da Roca Climb',text_content:`Opening source words. ${quote} Closing source words.`,artifact:{
      webSnapshot:{rawHtml:{sha256:'9'.repeat(64)},visualEvidence:{renderMethod:'offline-source-evidence-sheet-v1'}},
      textBlocks:[{tag:'h3',text:'Aventura para todos os gostos e estilos',blockKey:'heading'},
        {tag:'p',text:quote,blockKey:'quoted-block'}],tables:[]}};
  const found=locateCitation({sourceText:quote,locator:{blockKey:'quoted-block',textStartCharacter:0}},page);
  assert.equal(found.boxes.length,2);
  assert.ok(found.boxes.every(box=>box.x>0&&box.y>0&&box.width>0&&box.height>0));
  assert.ok(found.boxes[0]!.y<found.boxes[1]!.y);
  assert.ok(found.boxes[0]!.y>.08&&found.boxes[0]!.y<.12);
  assert.equal(locateCitation({sourceText:quote,locator:{blockKey:'quoted-block'}},
    {...page,artifact:{...page.artifact,webSnapshot:{...page.artifact.webSnapshot,
      visualEvidence:{renderMethod:'unknown'}}}}).boxes.length,0);
});
test('presentation sorts source positions and keeps exact fact/approval bindings unchanged',()=>{
  const make=(key:string,page:number,y:number)=>({key,name:key,facts:[{key:`${key}/grade`,field:'grade',value:'6b',factSha256:key,
    citation:{pageId:`p${page}`,evidenceSha256:`e-${key}`},sourceLocations:[{pageId:`p${page}`,pageNumber:page,boxes:[],order:[y,0]}]}]});
  const source={runId:'run',pages:[{id:'p1'},{id:'p2'}],subjects:[make('later',2,.2),make('bottom',1,.8),make('top',1,.1)]} as unknown as FactWorkspace;
  const bindings=new Map(source.subjects.map(row=>[row.key,JSON.stringify(row.facts)]));
  const data=presentWorkspace(source);
  assert.deepEqual(data.subjects.map(row=>[row.name,row.rowNumber]),[['top',1],['bottom',2],['later',3]]);
  for(const row of data.subjects)assert.equal(JSON.stringify(row.facts),bindings.get(row.key));
  assert.deepEqual(data.columns,[{letter:'a',field:'$subject'},{letter:'b',field:'grade'}]);
  const input={requestId:'request',runId:'run',feedback:{prompt:'Compare @1b and @3a',reviewRevision:data.reviewRevision!,mentions:['@1b','@3a']},
    decisions:[{subjectKey:'bottom',field:'grade',factSha256:'bottom',evidenceSha256:'e-bottom',decision:'rejected' as const,note:''}]};
  const batch=resolveFeedback(data,input);
  assert.deepEqual(batch.targets.map(target=>target.subjectKey),['bottom']);
  assert.deepEqual(batch.mentions.map(mention=>mention.subjectKey),['top','later']);
  assert.equal(batch.mentions[1]!.facts.length,0);
  assert.equal(resolveFeedback(data,{...input,feedback:{...input.feedback,prompt:'',mentions:[]}}).prompt,'');
  assert.throws(()=>resolveFeedback(data,{...input,feedback:{...input.feedback,reviewRevision:'stale'}}),{code:'stale_fact_references'});
  assert.throws(()=>resolveFeedback(data,{...input,feedback:{...input.feedback,prompt:'@99',mentions:['@99']}}),{code:'invalid_fact_mention'});
  assert.throws(()=>resolveFeedback(data,{...input,feedback:{...input.feedback,mentions:[]}}),{code:'invalid_fact_mentions'});
  assert.equal(batch.mentions[0]!.facts[0]!.value,'6b');data.subjects[0]!.rowNumber=100;
  assert.equal(batch.mentions[0]!.facts[0]!.rowNumber,1);
});
test('multi-page citations retain every source position and repair results cannot expand the targets',()=>{
  const pages=new Map([['p1',{id:'p1',page_number:1}],['p2',{id:'p2',page_number:2}]]);
  assert.deepEqual(citationLocations([{pageId:'p2'},{pageId:'p1'}],{},pages).map(item=>item.pageNumber),[1,2]);
  assert.doesNotThrow(()=>exactRepairCoverage(['a','b'],[{key:'b'},{key:'a'}]));
  assert.throws(()=>exactRepairCoverage(['a','b'],[{key:'a'},{key:'a'}]));
  assert.throws(()=>exactRepairCoverage(['a'],[{key:'a'},{key:'mentioned'}]));
});
test('a text-only opening page does not move Name behind incidental columns',()=>{
  const data=presentWorkspace({runId:'r',pages:[],subjects:[
    {key:'intro',facts:[{key:'intro/text',field:'text',citation:{evidenceSha256:'e'},factSha256:'intro'}]},
    {key:'route',facts:[{key:'route/grade',field:'grade',citation:{evidenceSha256:'e'},factSha256:'grade'},
      {key:'route/name',field:'name',citation:{evidenceSha256:'e'},factSha256:'name'}]}
  ]} as unknown as FactWorkspace);
  assert.deepEqual(data.columns,[{letter:'a',field:'$subject'},{letter:'b',field:'name'},{letter:'c',field:'grade'},{letter:'d',field:'text'}]);
});

test('sideways source pages use reading order without changing facts or manual viewing preferences',()=>{
  const make=(key:string,y:number)=>({key,name:key,facts:[{key:`${key}/name`,field:'name',value:key,factSha256:key,
    citation:{pageId:'p1',evidenceSha256:key},sourceLocations:[{pageId:'p1',pageNumber:1,boxes:[{x:.7,y,width:.02,height:.1}],order:[y,.7]}]}]});
  const workspace={runId:'r',pages:[{id:'p1'}],subjects:[make('right',.1),make('left',.7)]} as unknown as FactWorkspace;
  presentWorkspace(workspace);const previousRevision=workspace.reviewRevision;
  const facts=new Map(workspace.subjects.map(s=>[s.key,JSON.stringify(s.facts)]));
  workspace.pages[0]!.presentation={version:'review-page-presentation-v1',rotation:90,textHeight:10,regions:[]};
  presentWorkspace(workspace);
  assert.deepEqual(workspace.subjects.map(s=>[s.key,s.rowNumber]),[['left',1],['right',2]]);
  for(const subject of workspace.subjects)assert.equal(JSON.stringify(subject.facts),facts.get(subject.key));
  assert.notEqual(workspace.reviewRevision,previousRevision,'a reordered reference map invalidates an open draft until it is explicitly refreshed');
});
