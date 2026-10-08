import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import { TopoExportArtifactSchema } from '@topomare/rockingest-core';
import {enumerateTopoUnits,extractTopoRecords,independentlyVerifiedPageHashes,pageRecordsSha256,topoPdfLayout,verifyTopoRecords,type TopoPage} from './topoRecords.js';
import {evidenceHash} from './evidenceReviewStore.js';

test('native independent verification supplies machine page checks without human decisions',()=>{
  const page:TopoPage={id:'pdf',pageNumber:1,artifact:{mediaType:'application/pdf',
    nativeLayoutText:'SECTOR 1: Rock\n1  Moonlit Arete  6a'}};
  const units=enumerateTopoUnits([page]),records=extractTopoRecords(units,[page]);
  const proof={issues:[],inventorySha256:evidenceHash(units),recordsSha256:evidenceHash(records)};
  assert.deepEqual(independentlyVerifiedPageHashes(units,records,proof),{pdf:pageRecordsSha256(units,records,'pdf')});
  assert.deepEqual(independentlyVerifiedPageHashes(units,records,{...proof,issues:[{code:'source_census_field'}]}),{});
  assert.deepEqual(independentlyVerifiedPageHashes(units,records,{...proof,recordsSha256:'0'.repeat(64)}),{});
  const changed=structuredClone(records);changed[0]!.fields.grade='6b';
  assert.deepEqual(independentlyVerifiedPageHashes(units,changed,proof,records),{});
  assert.deepEqual(independentlyVerifiedPageHashes(units,records,{...proof,resolvedIssueHashes:['a'.repeat(64)]}),{},
    'human correction of a discrepancy does not manufacture a machine check');
});

test('adjudicated scan layout replaces stale OCR and keeps crop-bound citations',()=>{
  const heading={regionId:'heading',cropSha256:'a'.repeat(64),role:'text',ordinaryProse:true,
    admittedText:'SECTOR 2: SCAN CRAG',boundingBox:{x:.1,y:.05,width:.6,height:.03},
    adjudication:{action:'retain',runtimeReviewId:'review'}};
  const route={regionId:'routes',cropSha256:'b'.repeat(64),role:'text',ordinaryProse:true,
    admittedText:'1  Moonlit Arete  6a\n2  Sunlit Slab  6b',boundingBox:{x:.1,y:.15,width:.6,height:.1},
    adjudication:{action:'ai_transcription',runtimeReviewId:'review'}};
  const artifact={mediaType:'application/pdf',nativeLayoutText:'1  M00n  6c',ocrAdjudicationsComplete:true,
    ocrRegionSet:{regions:[route,heading,{...heading,regionId:'duplicate',boundingBox:{...heading.boundingBox,y:.0501}}]}};
  const page:TopoPage={id:'scan',pageNumber:2,artifact};
  const units=enumerateTopoUnits([page]);
  const rows=units.filter(unit=>unit.kind==='route_row');
  assert.deepEqual(rows.map(unit=>[unit.fieldHints?.name,unit.fieldHints?.grade]),[['Moonlit Arete','6a'],['Sunlit Slab','6b']]);
  assert.equal(units.filter(unit=>unit.kind==='place_heading').length,1);
  for(const row of rows){
    assert.equal(row.locator.source,'adjudicated_pdf_layout');assert.equal(row.locator.regionId,'routes');
    assert.equal(row.locator.cropSha256,route.cropSha256);assert.deepEqual(row.locator.boundingBox,route.boundingBox);
  }
  assert.equal(artifact.nativeLayoutText,'1  M00n  6c');
  assert.equal(topoPdfLayout({...page,artifact:{...artifact,ocrAdjudicationsComplete:false}}).text,artifact.nativeLayoutText);
  const suppressed={...route,ordinaryProse:false,admittedText:'',adjudication:{action:'suppress',runtimeReviewId:'review'}};
  assert.equal(enumerateTopoUnits([{...page,artifact:{...artifact,ocrRegionSet:{regions:[heading,suppressed]}}}])
    .filter(unit=>unit.kind==='route_row').length,0,'suppressed OCR must not reappear from the old native layout');
});

test('repeated printed rows keep separate source identities and citations',()=>{
  const page:TopoPage={id:'page-a',pageNumber:1,sourceUrl:'https://example.test/sectores/one',sourceMember:'archive/sector-a.pdf',artifact:{source:{kind:'web_snapshot'},
    sections:[{heading:'Sector One',headingLevel:1,sectionKey:'heading-1'}],tables:[{tableKey:'table-1',
      headers:['#','Route Name','Grade','Style','Type'],rows:[0,1].map(rowIndex=>({rowIndex,text:'1 | Same | 6a | Sport | Single',
        cells:['1','Same','6a','Sport','Single'].map((text,columnIndex)=>({columnIndex,text}))}))}]}};
  const units=enumerateTopoUnits([page]);
  const routes=units.filter(u=>u.kind==='route_row');
  assert.equal(routes.length,2);
  assert.notEqual(routes[0]!.key,routes[1]!.key);
  assert.equal(routes[0]!.locator.sourceMember,'archive/sector-a.pdf');
  const records=extractTopoRecords(units,[page]);
  const receipt=verifyTopoRecords(units,records,{pages:[page],actualPageCount:1,expectedPageCount:1,captureComplete:true,
    sourceReadable:true,independentSourceCheckPassed:true});
  assert.equal(receipt.counts.routeRows,2);
  assert.equal(receipt.issues.length,0);
  assert.equal(records.filter(r=>r.kind==='sport_route').length,2);
  assert.deepEqual(records.filter(r=>r.kind==='sport_route').map(r=>r.citations.grade?.locator.rowIndex),[0,1]);
});

test('Portuguese home-page access and safety sections retain their source text',()=>{
  const page:TopoPage={id:'page-home',pageNumber:1,sourceUrl:'https://example.test/',
    artifact:{source:{kind:'web_snapshot'},sections:[
      {heading:'Transporte',headingLevel:2,sectionKey:'transport',bodyText:'Acessível por transporte público.'},
      {heading:'Melhor Estação',headingLevel:2,sectionKey:'season',bodyText:'Todo o ano, com restrições.'},
      {heading:'Contactos de Emergência',headingLevel:2,sectionKey:'emergency',bodyText:'Ligue para 112.'},
      {heading:'! AVISO !',headingLevel:2,sectionKey:'warning',bodyText:'A escalada pode ser perigosa.'}]}};
  const units=enumerateTopoUnits([page]);
  const records=extractTopoRecords(units,[page]);
  assert.deepEqual(records.map(record=>[record.kind,record.fields.heading,record.fields.text]),[
    ['access_note','Transporte','Acessível por transporte público.'],
    ['safety_note','Melhor Estação','Todo o ano, com restrições.'],
    ['safety_note','Contactos de Emergência','Ligue para 112.'],
    ['safety_note','! AVISO !','A escalada pode ser perigosa.']]);
  for(const record of records)assert.equal(record.citations.text?.sourceText,record.fields.text);
});

test('English Transport section is an access note with an exact source citation',()=>{
  const page:TopoPage={id:'page-transport',pageNumber:1,sourceUrl:'https://example.test/',
    artifact:{source:{kind:'web_snapshot'},sections:[
      {heading:'Transport',headingLevel:2,sectionKey:'transport',bodyText:'Accessible by public transport.'}]}};
  const records=extractTopoRecords(enumerateTopoUnits([page]),[page]);
  assert.equal(records.length,1);
  assert.equal(records[0]?.kind,'access_note');
  assert.equal(records[0]?.fields.text,'Accessible by public transport.');
  assert.equal(records[0]?.citations.text?.sourceText,'Accessible by public transport.');
});

test('Portuguese restriction and anchor headings retain safety notes',()=>{
  const page:TopoPage={id:'page-safety',pageNumber:42,artifact:{source:{kind:'web_snapshot'},sections:[
    {heading:'Restrições',headingLevel:2,sectionKey:'restriction',bodyText:'Atenção, rocha instável.'},
    {heading:'Condições das Ancoragens',headingLevel:2,sectionKey:'anchors',bodyText:'Quase sem equipamento fixo.'},
    {heading:'Contatos de emergência',headingLevel:2,sectionKey:'emergency',bodyText:'Ligue para 112.'},
    {heading:'Pontos de ancoragem fixos',headingLevel:2,sectionKey:'fixed-anchors',bodyText:'Verifique o material.'}]}};
  const units=enumerateTopoUnits([page]);
  const records=extractTopoRecords(units,[page]);
  assert.deepEqual(records.filter(record=>record.kind==='safety_note').map(record=>
    [record.fields.heading,record.fields.text]),[
    ['Restrições','Atenção, rocha instável.'],
    ['Condições das Ancoragens','Quase sem equipamento fixo.'],
    ['Contatos de emergência','Ligue para 112.'],
    ['Pontos de ancoragem fixos','Verifique o material.']]);
});

test('a level-four anchor image caption stays cited source prose, not a safety note',()=>{
  const caption='Imagens de pontos de ancoragem seguros e perigosos.';
  const page:TopoPage={id:'page-anchor-caption',pageNumber:77,
    artifact:{source:{kind:'web_snapshot'},sections:[
      {heading:'Pontos de ancoragem fixos',headingLevel:1,sectionKey:'anchors',
        bodyText:'Ancoragens de aço inoxidável 304 podem falhar.'},
      {heading:caption,headingLevel:4,sectionKey:'image-caption',bodyText:''}]}};
  const units=enumerateTopoUnits([page]);
  assert.ok(units.some(unit=>unit.kind==='text_region'&&unit.rawText===caption));
  assert.deepEqual(extractTopoRecords(units,[page]).filter(record=>record.kind==='safety_note')
    .map(record=>[record.fields.heading,record.fields.text]),[
      ['Pontos de ancoragem fixos','Ancoragens de aço inoxidável 304 podem falhar.']]);
  const records=extractTopoRecords(units,[page]);
  const verify=(selected:typeof records)=>verifyTopoRecords(units,selected,{pages:[page],
    expectedPageCount:1,actualPageCount:1,captureComplete:true,sourceReadable:true,
    independentSourceCheckPassed:true});
  assert.deepEqual(verify(records).issues.filter(issue=>issue.code==='missing_note'),[]);
  assert.equal(verify([]).issues.filter(issue=>issue.code==='missing_note').length,1);
});

test('Transportation and APROXIMAÇÃO are exact access notes',()=>{
  const page:TopoPage={id:'page-access',pageNumber:30,artifact:{source:{kind:'web_snapshot'},sections:[
    {heading:'Transportation',headingLevel:2,sectionKey:'transport',bodyText:'Local buses.'},
    {heading:'APROXIMAÇÃO',headingLevel:2,sectionKey:'approach',bodyText:'Siga a trilha.'}]}};
  const records=extractTopoRecords(enumerateTopoUnits([page]),[page]);
  assert.deepEqual(records.map(record=>[record.kind,record.fields.heading,record.fields.text]),[
    ['access_note','Transportation','Local buses.'],
    ['access_note','APROXIMAÇÃO','Siga a trilha.']]);
});

test('partial capture and unsupported record block readiness',()=>{
  const page:TopoPage={id:'page-b',pageNumber:1,artifact:{source:{kind:'web_snapshot'},tables:[]}};
  const units=enumerateTopoUnits([page]);
  const receipt=verifyTopoRecords(units,[{key:'false-route',kind:'sport_route',sourceUnitKey:'diagram-number',fields:{name:'1'},citations:{},extraction:'codex'}],
    {pages:[page],actualPageCount:1,expectedPageCount:2,captureComplete:false,sourceReadable:true});
  assert.equal(receipt.ready,false);
  assert.deepEqual(new Set(receipt.issues.map(i=>i.code)),new Set(['independent_source_check_required','partial_capture',
    'page_count_mismatch','no_route_rows','empty_web_page','unsupported_record','invalid_field_citation']));
});

test('a reviewer correction remains a blocker across rebuilt revisions',()=>{
  const page:TopoPage={id:'page-c',pageNumber:1,sourceUrl:'https://example.test/sectores/one',artifact:{source:{kind:'web_snapshot'},
    sections:[{heading:'Sector One',headingLevel:1,sectionKey:'heading-1'}],tables:[{tableKey:'table-1',
      headers:['Route Name','Grade'],rows:[{rowIndex:0,text:'A | 6a',cells:[{columnIndex:0,text:'A'},
        {columnIndex:1,text:'6a'}]}]}]}};
  const units=enumerateTopoUnits([page]);
  const records=extractTopoRecords(units,[page]);
  const receipt=verifyTopoRecords(units,records,{pages:[page],actualPageCount:1,expectedPageCount:1,
    captureComplete:true,sourceReadable:true,pagesNeedingCorrection:[page.id]});
  assert.equal(receipt.ready,false);
  assert.ok(receipt.issues.some(issue=>issue.code==='page_needs_correction'&&issue.pageId===page.id));
});

test('unreadable image evidence blocks a route export',()=>{
  const page:TopoPage={id:'page-image',pageNumber:1,imageStoragePath:'missing.png',
    artifact:{mediaType:'image/png',imageRegions:[{boundingBox:{x:0,y:0,width:1,height:1}}],
      tables:[{tableKey:'routes',headers:['Route Name','Grade'],rows:[{rowIndex:0,text:'A | 6a',
        cells:[{columnIndex:0,text:'A'},{columnIndex:1,text:'6a'}]}]}]}};
  const units=enumerateTopoUnits([page]);
  const receipt=verifyTopoRecords(units,extractTopoRecords(units,[page]),{pages:[page],actualPageCount:1,
    expectedPageCount:1,captureComplete:true,sourceReadable:false});
  assert.equal(receipt.ready,false);
  assert.ok(receipt.issues.some(issue=>issue.code==='source_unreadable'));
  assert.ok(receipt.issues.some(issue=>issue.code==='image_labels_unexamined'));
});

const goldPath=process.env.TOPO_GOLD_EXPORT;
test('lower HTML heading levels remain source prose',()=>{
  const page:TopoPage={id:'00000000-0000-4000-8000-000000000099',pageNumber:1,
    artifact:{source:{kind:'web_snapshot'},sections:[
      {sectionKey:'place',heading:'Place',headingLevel:2},
      {sectionKey:'prose',heading:'A long descriptive passage',headingLevel:6}]}};
  const units=enumerateTopoUnits([page]);
  assert.deepEqual(units.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText),['Place']);
  assert.ok(units.some(unit=>unit.kind==='text_region'&&unit.rawText==='A long descriptive passage'));
});
test('PDF overview keeps printed place headings and the exact access label',()=>{
  const page:TopoPage={id:'00000000-0000-4000-8000-000000000100',pageNumber:1,artifact:{
    nativeLayoutText:'  BLOCOS DA BAÍA DO MEXILHOEIRO\n              1         2             3               4\n  SECTOR:    Bikini    Endomorfismo    Porco Voador    Preto e Branco\n  ACESSO: A partir de Cascais'}};
  const units=enumerateTopoUnits([page]);
  assert.deepEqual(units.filter(unit=>unit.kind==='place_heading').map(unit=>unit.rawText),
    ['BLOCOS DA BAÍA DO MEXILHOEIRO','1 Bikini','2 Endomorfismo','3 Porco Voador','4 Preto e Branco']);
  const records=extractTopoRecords(units,[page]);
  assert.deepEqual(records.filter(record=>record.kind==='area'||record.kind==='sector').map(record=>record.fields.name),
    ['BLOCOS DA BAÍA DO MEXILHOEIRO','Bikini','Endomorfismo','Porco Voador','Preto e Branco']);
  assert.deepEqual(records.filter(record=>record.kind==='sector').map(record=>record.fields.sectorNumber),
    ['1','2','3','4']);
  assert.equal(records.find(record=>record.kind==='access_note')?.fields.heading,'ACESSO:');
  assert.equal(units.filter(unit=>unit.kind==='route_row').length,0);
});
test('frozen Baía and Cabo source census', {skip:!goldPath},()=>{
  const gold=JSON.parse(readFileSync(goldPath!,'utf8')) as Record<string,{pages:TopoPage[];sourceSha256?:string}>;
  for(const [name,expected] of [['pdf',76],['site',862]] as const) {
    const pages=gold[name]!.pages;
    const units=enumerateTopoUnits(pages);
    const records=extractTopoRecords(units,pages);
    const receipt=verifyTopoRecords(units,records,{pages,actualPageCount:pages.length,expectedPageCount:pages.length,
      captureComplete:true,sourceReadable:true});
    assert.equal(receipt.counts.routeRows,expected,`${name} source route rows`);
    assert.ok(receipt.counts.verifiedRoutes<=expected,`${name} verified route rows cannot exceed source rows`);
    assert.equal(TopoExportArtifactSchema.safeParse({schemaVersion:'rockingest.topo-export.v1',
      revisionId:'00000000-0000-4000-8000-000000000004',
      source:{documentId:'00000000-0000-4000-8000-000000000001',sha256:'a'.repeat(64),
        evidenceSha256:'b'.repeat(64)},run:{id:'00000000-0000-4000-8000-000000000003',sha256:'c'.repeat(64)},
      inventory:{sha256:receipt.inventorySha256,units},records,recordsSha256:receipt.recordsSha256,
      verification:receipt,review:{status:'pending',reviewSetSha256:'d'.repeat(64)}}).success,true,
    `${name} records conform to the versioned export contract`);
      assert.equal(receipt.issues.filter(issue=>!['visual_verification_required','image_labels_unexamined',
        'independent_source_check_required','empty_web_page'].includes(issue.code)).length,0,
      `${name} textual discrepancies: ${JSON.stringify(receipt.issues.slice(0,8))}`);
  }
  const baiaPath=process.env.TOPO_GOLD_BAIA_INVENTORY;
  if(baiaPath) {
    const goldBaia=JSON.parse(readFileSync(baiaPath,'utf8')) as {pdfSha256:string;routes:Record<string,any>[]};
    assert.equal(gold.pdf!.sourceSha256,goldBaia.pdfSha256);
    assert.deepEqual(enumerateTopoUnits([gold.pdf!.pages[0]!]).filter(unit=>unit.kind==='place_heading')
      .map(unit=>unit.rawText),['BLOCOS DA BAÍA DO MEXILHOEIRO','1 Bikini','2 Endomorfismo',
        '3 Porco Voador','4 Preto e Branco']);
    const rows=extractTopoRecords(enumerateTopoUnits(gold.pdf!.pages),gold.pdf!.pages).filter(r=>r.kind==='boulder_problem');
    assert.equal(rows.length,goldBaia.routes.length);
    assert.equal(rows[28]!.fields.name,'', 'PDF page 3 route 8 has a visibly blank name cell');
    assert.equal(rows[30]!.fields.name,'', 'PDF page 3 route 10 has a visibly blank name cell');
    assert.equal(rows[13]!.fields.name,'?', 'PDF page 2 route 14 prints a question mark');
    assert.equal(rows[16]!.fields.gradeState,'printed_blank',
      'PDF page 2 route 17 has a blank grade cell, not an illegible grade');
    rows.forEach((record,index)=>{
      const expected=goldBaia.routes[index]!;
      for(const field of ['name','label','grade','description','firstAscent'])
        assert.equal(record.fields[field]||null,expected[field]||null,`Baía route ${index+1} ${field}`);
      assert.equal((record.fields.safetyWarnings as string[]).includes('EXPO'),expected.expo,`Baía route ${index+1} EXPO`);
    });
  }
  const siteUnits=enumerateTopoUnits(gold.site!.pages);
  const siteRecords=extractTopoRecords(siteUnits,gold.site!.pages);
  assert.equal(siteRecords.filter(record=>record.kind==='multipitch_route').length,150,
    'All printed multipitch rows, including the combined type column, keep their type');
  const boulderPage=gold.site!.pages.find(page=>page.sourceUrl==='https://www.cabodaroca.pt/en/boulder');
  assert.ok(boulderPage);
  assert.ok(siteRecords.filter(record=>siteUnits.find(unit=>unit.key===record.sourceUnitKey)?.pageId===boulderPage.id&&
    record.kind==='boulder_problem').length>0,'Boulder table rows keep their route type');
  const cinzentosPage=gold.site!.pages.find(page=>page.sourceUrl==='https://www.cabodaroca.pt/en/sectores/cinzentos');
  assert.ok(cinzentosPage);
  const cinzentos=siteRecords.find(record=>record.kind==='sport_route'&&record.fields.name==='Via da crista'&&
    siteUnits.find(unit=>unit.key===record.sourceUnitKey)?.pageId===cinzentosPage.id);
  assert.ok(cinzentos);
  assert.equal(cinzentos.fields.firstAscent,'Paulo Alves, Zé Lino e Manuel Morgado');
  assert.equal(cinzentos.fields.sectorName,'Cinzentos');
  assert.ok(cinzentos.fields.parentSectorRecordKey);
  const sitePath=process.env.TOPO_GOLD_SITE_INVENTORY;
  if(sitePath) {
    const goldSite=JSON.parse(readFileSync(sitePath,'utf8')) as {pages:{url:string;sha256:string;
      headings:string[];tables:{headers:string[];rows:{rowIndex:number;fields:Record<string,string>}[]}[]}[]};
    assert.equal(goldSite.pages.length,gold.site!.pages.length);
    const normalizedUrl=(url:string)=>url.replace(/\/$/u,'');
    const pageByUrl=new Map(gold.site!.pages.map(page=>[normalizedUrl(page.sourceUrl??''),page]));
    for(const page of goldSite.pages) {
      const captured=pageByUrl.get(normalizedUrl(page.url));
      assert.ok(captured,`Captured page ${page.url}`);
      assert.equal((captured!.artifact as any).source.rawHtmlSha256,page.sha256,`Captured page hash ${page.url}`);
      assert.equal(enumerateTopoUnits([captured!]).filter(u=>u.kind==='route_row').length,
        page.tables.reduce((count,table)=>count+table.rows.length,0),`Printed route rows ${page.url}`);
      const artifact=captured!.artifact as {sections:{heading:string}[];tables:{headers:string[];
        rows:{rowIndex:number;cells:{header?:boolean;columnIndex:number;text:string}[]}[]}[]};
      const displaySpace=(value:string)=>value.replace(/\s+/gu,' ').trim();
      assert.deepEqual(artifact.sections.map(section=>displaySpace(section.heading)),page.headings.map(displaySpace),
        `Printed headings ${page.url}`);
      assert.equal(artifact.tables.length,page.tables.length,`Printed table count ${page.url}`);
      artifact.tables.forEach((table,index)=>{
        const expectedTable=page.tables[index]!;
        assert.deepEqual(table.headers,expectedTable.headers,`Printed table headers ${page.url} table ${index}`);
        const rows=table.rows.filter(row=>!row.cells.some(cell=>cell.header));
        assert.equal(rows.length,expectedTable.rows.length,`Printed table length ${page.url} table ${index}`);
        rows.forEach((row,rowIndex)=>{
          const fields=Object.fromEntries(row.cells.map(cell=>[table.headers[cell.columnIndex],cell.text.trim()])) as Record<string,string>;
          assert.deepEqual(Object.fromEntries(Object.entries(fields).map(([name,value])=>[name,displaySpace(value)])),
            Object.fromEntries(Object.entries(expectedTable.rows[rowIndex]!.fields).map(([name,value])=>[name,displaySpace(value)])),
            `Printed cells ${page.url} table ${index} row ${rowIndex}`);
        });
      });
    }
  }
});
