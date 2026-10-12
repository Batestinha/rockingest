import { evidenceHash } from './evidenceReviewStore.js';

type Json = Record<string, unknown>;
const obj = (value: unknown): Json => value && typeof value === 'object' && !Array.isArray(value) ? value as Json : {};
const arr = (value: unknown): unknown[] => Array.isArray(value) ? value : [];
const str = (value: unknown): string => typeof value === 'string' ? value : '';
const norm = (value: unknown): string => str(value).normalize('NFD').replace(/[\u0300-\u036f]/gu, '').toLowerCase().replace(/\s+/gu, ' ').trim();

export interface TopoPage { id: string; pageNumber: number; sourceUrl?: string | null; sourceTitle?:string|null; text?: string | null; artifact: unknown;
  imageStoragePath?: string | null; rawStoragePath?: string | null; rawSha256?: string | null; sourceMember?: string | null;
  rawHtmlBytes?:Buffer }
export interface SourceUnit {
  key: string; pageId: string; pageNumber: number; kind: 'route_row' | 'place_heading' | 'text_region' | 'image_region' | 'image_label';
  rawText: string; locator: Json; columns?: { columnIndex: number; header: string; rawValue: string; domPath?: string }[];
  fieldHints?: Json;
}
export interface TopoRecord {
  key: string; kind: 'area' | 'sector' | 'sport_route' | 'boulder_problem' | 'multipitch_route' | 'access_note' | 'safety_note' | 'image_label';
  sourceUnitKey: string; fields: Json; citations: Record<string, { sourceUnitKey: string; pageId: string; sourceText: string; locator: Json }>;
  extraction: 'deterministic' | 'codex' | 'human';
}
export interface TopoIssue { code: string; pageId?: string; sourceUnitKey?: string; recordKey?: string; field?: string; message: string }
/** Human decisions remain explicit; technical verification cannot be waived. */
export function automaticTopoIssues(receipt:{issues:readonly TopoIssue[]}):TopoIssue[]{
  return receipt.issues.filter(issue=>!['no_route_rows','page_needs_correction'].includes(issue.code));
}
export interface TopoReceipt { schemaVersion: 1; inventorySha256: string; recordsSha256: string; checkedAt: string; counts: { units: number; routeRows: number; records: number; verifiedRoutes: number }; issues: TopoIssue[]; ready: boolean }

export function pageRecordsSha256(units: readonly SourceUnit[],records: readonly TopoRecord[],pageId:string):string {
  const keys=new Set(units.filter(unit=>unit.pageId===pageId).map(unit=>unit.key));
  return evidenceHash(records.filter(record=>keys.has(record.sourceUnitKey)));
}

/** A bound, discrepancy-free native two-pass receipt is a machine image check,
 * never a human approval. Edits invalidate the proof for the affected page. */
export function independentlyVerifiedPageHashes(units:readonly SourceUnit[],records:readonly TopoRecord[],
  receipt:unknown,referenceRecords:readonly TopoRecord[]=records):Record<string,string> {
  const proof=obj(receipt);
  if(!Array.isArray(proof.issues)||proof.issues.length||arr(proof.resolvedIssueHashes).length||
    proof.inventorySha256!==evidenceHash(units)||proof.recordsSha256!==evidenceHash(referenceRecords))return {};
  return Object.fromEntries([...new Set(units.map(unit=>unit.pageId))].flatMap(pageId=>{
    const hash=pageRecordsSha256(units,records,pageId);
    return hash===pageRecordsSha256(units,referenceRecords,pageId)?[[pageId,hash]]:[];
  }));
}

function key(pageId: string, kind: string, locator: Json): string { return evidenceHash({pageId,kind,locator}); }
function citation(unit: SourceUnit) { return {sourceUnitKey:unit.key,pageId:unit.pageId,sourceText:unit.rawText,locator:unit.locator}; }

/** Map annotations retain their exact source citation; they do not identify a
 * climbing route. Require the original region binding, not a model's assertion. */
export function isMapAnnotation(unit:SourceUnit,page:TopoPage|undefined):boolean {
  if(unit.kind!=='image_label'||!page||unit.pageId!==page.id||
    obj(page.artifact).ocrAdjudicationsComplete!==true||
    !/^[a-f0-9]{64}$/u.test(str(unit.locator.cropSha256)))return false;
  const regions=arr(obj(obj(page.artifact).ocrRegionSet).regions).map(obj).filter(region=>
    region.regionId===unit.locator.regionId);
  return regions.length===1&&regions[0]!.role==='map_label'&&
    /^[a-f0-9-]{36}$/u.test(str(obj(regions[0]!.adjudication).runtimeReviewId))&&
    !['suppress','uncertain'].includes(str(obj(regions[0]!.adjudication).action))&&
    regions[0]!.cropSha256===unit.locator.cropSha256&&
    str(regions[0]!.admittedText)===unit.rawText&&
    evidenceHash(regions[0]!.boundingBox??null)===evidenceHash(unit.locator.boundingBox??null);
}
function routeKind(type: string, style: string, url: string): TopoRecord['kind'] {
  if (/\b(?:boulder|bloco)\b/iu.test(`${type} ${style}`) || /\/boulder(?:\/|$)/u.test(url)) return 'boulder_problem';
  if (/\bmultipitch\b/iu.test(type)) return 'multipitch_route';
  return 'sport_route';
}
const routeTypeHeaders=['type','tipo','route type','single/multipitch','single multipitch',
  'single/multipitch/boulder'];
function sectionNoteKind(heading: unknown): 'access_note'|'safety_note'|null {
  const value=norm(heading).normalize('NFD').replace(/\p{M}/gu,'');
  if(/\b(?:how to get there|approach|aproximacao|access|acesso|como chegar|transport|transportation|transporte)\b/iu.test(value))return 'access_note';
  if(/\b(?:restrictions?|restricoes?|restricao|hazards?|danger|safety|seguranca|warnings?|avisos?|bolt conditions|anchor conditions|anchor points|pontos de ancoragem|condicoes das ancoragens|condicoes de ancoragem|estado das chapas|estado da equipagem|contactos? de emergencia|contatos? de emergencia|emergency contacts|melhor estacao|melhor epoca|best season)\b/iu.test(value))return 'safety_note';
  return null;
}
function tableColumns(table: Json, row: Json): NonNullable<SourceUnit['columns']> {
  const headers = arr(table.headers).map(v => str(obj(v).text || v));
  return arr(row.cells).map(obj).filter(c => Number.isSafeInteger(c.columnIndex)).map(c => ({columnIndex:Number(c.columnIndex),header:headers[Number(c.columnIndex)] ?? '',rawValue:str(c.text).trim(),...(str(c.domPath)?{domPath:str(c.domPath)}:{})})).sort((a,b)=>a.columnIndex-b.columnIndex);
}
function column(columns: NonNullable<SourceUnit['columns']>, names: string[]): string {
  return columns.find(c=>names.includes(norm(c.header)))?.rawValue ?? '';
}
type PdfLayout = {text:string; lines?:Json[]};

/** Keep the original PDF layout immutable. A complete, source-bound OCR
 * adjudication can supply missing layout or explicit visual corrections. Its
 * region identities and crop hashes travel with every resulting citation. */
export function topoPdfLayout(page:TopoPage):PdfLayout {
  const artifact=obj(page.artifact), native={text:str(artifact.nativeLayoutText)};
  if(artifact.ocrAdjudicationsComplete!==true)return native;
  const allRegions=arr(obj(artifact.ocrRegionSet).regions).map(obj);
  const corrected=allRegions.some(region=>['ai_transcription','select_hypothesis','suppress','uncertain'].includes(str(obj(region.adjudication).action)));
  const regions=allRegions.filter(region=>
    region.ordinaryProse===true&&['text','table'].includes(str(region.role))&&str(region.admittedText)&&
    str(region.regionId)&&str(region.cropSha256)&&str(obj(region.adjudication).runtimeReviewId));
  if(!regions.length)return corrected?{text:'',lines:[]}:native;
  if(!corrected&&pdfRows(page,native).length)return native;
  regions.sort((a,b)=>Number(obj(a.boundingBox).y)-Number(obj(b.boundingBox).y)||Number(obj(a.boundingBox).x)-Number(obj(b.boundingBox).x));
  const texts:string[]=[],lines:Json[]=[],seen:Json[]=[];
  for(const region of regions) {
    const box=obj(region.boundingBox), text=str(region.admittedText);
    // Layout engines can report the same heading twice with slightly different
    // crops. Only co-located, identical text is a duplicate; repeated words
    // elsewhere on the page remain independent evidence.
    if(seen.some(prior=>{
      if(norm(prior.admittedText)!==norm(text))return false;
      const other=obj(prior.boundingBox);
      const overlap=Math.max(0,Math.min(Number(box.x)+Number(box.width),Number(other.x)+Number(other.width))-Math.max(Number(box.x),Number(other.x)))*
        Math.max(0,Math.min(Number(box.y)+Number(box.height),Number(other.y)+Number(other.height))-Math.max(Number(box.y),Number(other.y)));
      return overlap>=.8*Math.min(Number(box.width)*Number(box.height),Number(other.width)*Number(other.height));
    }))continue;
    seen.push(region);
    for(const line of text.split(/\r?\n/u)) {
      texts.push(line);lines.push({regionId:region.regionId,cropSha256:region.cropSha256,boundingBox:region.boundingBox,
        runtimeReviewId:obj(region.adjudication).runtimeReviewId});
    }
  }
  const admitted={text:texts.join('\n'),lines};
  return corrected||pdfRows(page,admitted).length?admitted:native;
}

function pdfRows(page: TopoPage, layout: PdfLayout): SourceUnit[] {
  const text=layout.text;
  const lines = text.split(/\r?\n/u);
  const units: SourceUnit[] = [];
  const tableRegion=arr(obj(page.artifact).regions).map(obj).find(region=>region.layoutLabel==='table');
  let sector = '';
  let inTable = false;
  let lastLabel = '';
  for (let index=0;index<lines.length;index++) {
    const line=lines[index]!.trimEnd();
    const heading=/^\s*SECTOR\s+\d+\s*:\s*(.+?)\s*$/iu.exec(line);
    if (heading) { sector=heading[1]!.trim(); inTable=true; lastLabel=''; continue; }
    if (!inTable) continue;
    if(/^\s*\d{1,2}\s*$/u.test(line)) {
      const next=(lines[index+1]??'').trim();
      if(/\s{2,}(?:CS\s{2,})?(?:[3-9][abc]|Proj\.|[IVX]+)/iu.test(next) && units.length) {
        lastLabel=line.trim();
        units[units.length-1]!.fieldHints!.label=lastLabel;
      }
      continue;
    }
    const parts=line.trim().split(/\s{2,}/u).map(v=>v.trim()).filter(Boolean);
    const number=/^\d{1,2}$/u.test(parts[0]??'')?parts.shift()!:'';
    let gradeAt=parts.findIndex(v=>/^(?:Proj\.|(?:[3-9][abc][+]?(?:\/[3-9]?[abc][+]?)?)|(?:[IVX]+[+]?)|(?:[3-9][abc]\/[abc][+]?))$/iu.test(v));
    if(gradeAt<0 && number && parts[0]==='?')gradeAt=parts.length;
    // Stop at the illustrated map: it contains numbers, but no route grade column.
    if (gradeAt<0 || !sector) continue;
    const prefix=parts.slice(0,gradeAt);
    const sitStart=prefix.some(v=>v.toUpperCase()==='CS');
    const name=prefix.filter(v=>v.toUpperCase()!=='CS').join(' ').trim();
    if (!number && !name) continue;
    const label=number || lastLabel;
    if(number) lastLabel=number;
    const after=parts.slice(gradeAt+1);
    const stars=/^[∗*★]+$/u.test(after[0]??'')?after.shift()!:'';
    const description=after.shift()??'';
    const firstAscent=after.join(' ').trim();
    const locator={lineIndex:index,source:layout.lines?'adjudicated_pdf_layout':'native_pdf_layout',
      ...(layout.lines?.[index]??{}),sector,routeOrdinal:units.length,
      tableBoundingBox:tableRegion?.boundingBox??null,sourceMember:page.sourceMember??null};
    units.push({key:key(page.id,'route_row',locator),pageId:page.id,pageNumber:page.pageNumber,kind:'route_row',
      rawText:line,locator,fieldHints:{name,nameState:name?name==='?'?'source_placeholder':'printed':'printed_blank',grade:parts[gradeAt]??'',label,
        gradeState:parts[gradeAt]?'printed':'printed_blank',
        firstAscentState:firstAscent?'printed':'absent',descriptionState:description?'printed':'absent',
        labelState:label?'printed':'absent',sitStart,classification:stars,description,firstAscent,sectorName:sector,
        safetyWarnings:/\bEXPO!/iu.test(description)?['EXPO']:[]}});
    const continuation=lines[index+1]??'';
    if(/^\s{30,}\p{Ll}/u.test(continuation)) {
      const unit=units[units.length-1]!;
      const words=continuation.trim();
      unit.rawText+=`\n${continuation.trimEnd()}`;
      unit.fieldHints!.description=`${description} ${words}`.trim();
      unit.fieldHints!.descriptionState='printed';
      unit.fieldHints!.safetyWarnings=/\bEXPO!/iu.test(str(unit.fieldHints!.description))?['EXPO']:[];
      index++;
    }
  }
  return units;
}

/** Inventory reads immutable page evidence, never parser candidates or agent pass recommendations. */
export function enumerateTopoUnits(pages: readonly TopoPage[]): SourceUnit[] {
  const units: SourceUnit[]=[];
  for(const page of pages) {
    const artifact=obj(page.artifact);
    const source=obj(artifact.source);
    const isWeb=source.kind==='web_snapshot';
    for(const tableValue of arr(artifact.tables)) {
      const table=obj(tableValue), tableKey=str(table.tableKey || table.renderedTableKey);
      for(const rowValue of arr(table.rows)) {
        const row=obj(rowValue), rowIndex=Number(row.rowIndex);
        if(!tableKey||!Number.isSafeInteger(rowIndex)||rowIndex<0||arr(row.cells).some(v=>obj(v).header===true))continue;
        const columns=tableColumns(table,row);
        const isRoute=columns.some(c=>['route name','nome da via','via','name','nome'].includes(norm(c.header))) &&
          columns.some(c=>['grade','grau','difficulty','dificuldade','cotacao'].includes(norm(c.header)));
        const locator={tableKey,rowIndex,domPath:str(row.domPath),sourceUrl:page.sourceUrl??null,sourceMember:page.sourceMember??null};
        units.push({key:key(page.id,isRoute?'route_row':'text_region',locator),pageId:page.id,pageNumber:page.pageNumber,
          kind:isRoute?'route_row':'text_region',rawText:str(row.text)||columns.map(c=>c.rawValue).join(' | '),locator,columns});
      }
    }
    for(const [index,value] of arr(artifact.sections).entries()) {
      const section=obj(value), heading=str(section.heading).trim();
      if(!heading)continue;
      const locator={sectionKey:str(section.sectionKey),domPath:str(section.domPath),sectionIndex:index,sourceUrl:page.sourceUrl??null,sourceMember:page.sourceMember??null};
      if(Number(section.headingLevel)>3) {
        units.push({key:key(page.id,'text_region',locator),pageId:page.id,pageNumber:page.pageNumber,
          kind:'text_region',rawText:[heading,str(section.bodyText).trim()].filter(Boolean).join('\n'),locator,
          fieldHints:{sectionHeading:heading,sectionKey:str(section.sectionKey)}});
        continue;
      }
      const pathname=(()=>{try{return new URL(page.sourceUrl??'').pathname;}catch{return '';}})();
      // The route projection already uses the page's H1 as its area context.
      // Inventory that same heading on generic URLs too; independent model
      // agreement is still required before it becomes reviewable evidence.
      const hasRouteTable=units.some(unit=>unit.pageId===page.id&&unit.kind==='route_row');
      const placeKind=section.headingLevel===1 && (hasRouteTable||/\/(?:en\/)?(?:sectores|norte-zonas)\//u.test(pathname))?'area':undefined;
      units.push({key:key(page.id,'place_heading',locator),pageId:page.id,pageNumber:page.pageNumber,
        kind:'place_heading',rawText:heading,locator,fieldHints:{headingLevel:section.headingLevel,bodyText:str(section.bodyText),...(placeKind?{placeKind,name:heading}:{})}});
      const body=str(section.bodyText).trim();
      if(body) {
        const bodyLocator={sectionKey:str(section.sectionKey),domPath:str(section.domPath),sectionIndex:index,role:'body',sourceUrl:page.sourceUrl??null,sourceMember:page.sourceMember??null};
        units.push({key:key(page.id,'text_region',bodyLocator),pageId:page.id,pageNumber:page.pageNumber,
          kind:'text_region',rawText:body,locator:bodyLocator,fieldHints:{sectionHeading:heading,
            sectionKey:str(section.sectionKey)}});
      }
    }
    const pdfLayout=!isWeb?topoPdfLayout(page):{text:''};
    if(!isWeb && pdfLayout.text) {
      const layout=pdfLayout.text;
      const layoutLines=layout.split(/\r?\n/u);
      units.push(...pdfRows(page,pdfLayout));
      for(const [index,line] of layoutLines.entries()) {
        const overviewTitle=/^\s*(BLOCOS DA\s+.+?)\s*$/iu.exec(line);
        if(overviewTitle) {
          const name=overviewTitle[1]!.trim();
          const locator={lineIndex:index,source:'native_pdf_overview',sourceMember:page.sourceMember??null};
          units.push({key:key(page.id,'place_heading',locator),pageId:page.id,pageNumber:page.pageNumber,
            kind:'place_heading',rawText:name,locator,fieldHints:{name,placeKind:'area'}});
        }
        const overviewSectors=/^\s*SECTOR:\s{2,}(.+?)\s*$/iu.exec(line);
        if(overviewSectors) {
          const names=overviewSectors[1]!.split(/\s{2,}/u).map(value=>value.trim()).filter(Boolean);
          const numberLine=layoutLines[index-1]??'';
          const numbers=/^\s*\d{1,2}(?:\s{2,}\d{1,2})+\s*$/u.test(numberLine)?
            numberLine.trim().split(/\s{2,}/u):[];
          for(const [columnIndex,name] of names.entries()) {
            const sectorNumber=numbers.length===names.length?numbers[columnIndex]:undefined;
            const locator={lineIndex:index,...(sectorNumber?{numberLineIndex:index-1}:{}),columnIndex,
              source:'native_pdf_overview',sourceMember:page.sourceMember??null};
            units.push({key:key(page.id,'place_heading',locator),pageId:page.id,pageNumber:page.pageNumber,
              kind:'place_heading',rawText:sectorNumber?`${sectorNumber} ${name}`:name,locator,
              fieldHints:{name,placeKind:'sector',...(sectorNumber?{sectorNumber}:{})}});
          }
        }
        const heading=/^\s*SECTOR\s+(\d+)\s*:\s*(.+?)\s*$/iu.exec(line);
        if(!heading)continue;
        const locator={lineIndex:index,source:pdfLayout.lines?'adjudicated_pdf_layout':'native_pdf_layout',
          ...(pdfLayout.lines?.[index]??{}),sourceMember:page.sourceMember??null};
        units.push({key:key(page.id,'place_heading',locator),pageId:page.id,pageNumber:page.pageNumber,
          kind:'place_heading',rawText:line.trim(),locator,
          fieldHints:{name:heading[2]!.trim(),placeKind:'sector',sectorNumber:heading[1]}});
      }
      for(let index=0;index<layoutLines.length;index++) {
        const first=/^\s*ACESSO:\s*(.*)$/iu.exec(layoutLines[index]??'');
        if(!first)continue;
        const words=[`ACESSO: ${first[1]!.trim()}`];let end=index;
        while(end+1<layoutLines.length&&layoutLines[end+1]!.trim())words.push(layoutLines[++end]!.trim());
        const locator={lineStart:index,lineEnd:end,source:'native_pdf_layout',heading:'ACESSO:',sourceMember:page.sourceMember??null};
        units.push({key:key(page.id,'text_region',locator),pageId:page.id,pageNumber:page.pageNumber,
          kind:'text_region',rawText:words.filter(Boolean).join('\n'),locator,
          fieldHints:{noteKind:'access_note',sectionHeading:'ACESSO:'}});
      }
    }
    for(const [index,value] of arr(artifact.textBlocks).entries()) {
      const block=obj(value), rawText=str(block.text).trim();
      if(!rawText)continue;
      const locator={textBlockIndex:index,regionId:str(block.regionId),boundingBox:block.boundingBox??null,
        sourceMember:page.sourceMember??str(artifact.sourceMember || artifact.archiveEntryPath)};
      units.push({key:key(page.id,'text_region',locator),pageId:page.id,pageNumber:page.pageNumber,
        kind:'text_region',rawText,locator});
    }
    for(const [index,value] of arr(artifact.imageRegions).entries()) {
      const region=obj(value), locator={imageRegionIndex:index,boundingBox:region.boundingBox??null,sourceMember:page.sourceMember??null};
      units.push({key:key(page.id,'image_region',locator),pageId:page.id,pageNumber:page.pageNumber,
        kind:'image_region',rawText:str(region.text || region.sourceWording),locator});
    }
    for(const value of arr(obj(artifact.ocrRegionSet).regions)) {
      const region=obj(value), role=str(region.role);
      if(!['topo_label','map_label'].includes(role))continue;
      const locator={regionId:str(region.regionId),cropSha256:str(region.cropSha256),boundingBox:region.boundingBox??null,sourceMember:page.sourceMember??null};
      units.push({key:key(page.id,'image_label',locator),pageId:page.id,pageNumber:page.pageNumber,
        kind:'image_label',rawText:str(region.admittedText),locator});
    }
  }
  return units;
}

/** Only columns and lines that already spell out the value are interpreted automatically. */
export function extractTopoRecords(units: readonly SourceUnit[], pages: readonly TopoPage[]): TopoRecord[] {
  const pageById=new Map(pages.map(p=>[p.id,p]));
  const records:TopoRecord[]=[];
  for(const unit of units) {
    if(unit.kind==='route_row') {
      const page=pageById.get(unit.pageId);
      const columns=unit.columns;
      const hints=unit.fieldHints??{};
      const fields:Json=columns?{
        name:column(columns,['route name','nome da via','via','name','nome']),
        grade:column(columns,['grade','grau','difficulty','dificuldade','cotacao']),
        label:column(columns,['#','number','número','numero']),
        sectorName:''
      }: {...hints};
      if(columns) {
        const heading=arr(obj(page?.artifact).sections).map(obj).find(s=>s.headingLevel===1 && str(s.heading));
        fields.areaName=str(heading?.heading);
        fields.subsectorName=column(columns,['sub sector','subsector','sub setor','subsetor']);
        fields.sectorName=fields.subsectorName;
        fields.style=column(columns,['style','estilo','climbing style']);
        fields.type=column(columns,routeTypeHeaders);
        fields.firstAscent=column(columns,['opened by','first ascent','1ª ascensão','primeira ascensão']);
        fields.description=column(columns,['description','descricao','descrição','comments','comentarios','comentários']);
        fields.quality=column(columns,['quality','qualidade']);
        fields.rockType=column(columns,['rock type','tipo de rocha']);
        fields.openedDate=column(columns,['opened','date','data']);
        fields.boltConditions=column(columns,['bolt conditions','estado das chapas','estado da equipagem']);
        fields.rebolted=column(columns,['rebolted','reequipada','reequipado']);
        fields.sourceColumns=columns;
        fields.gradeState=fields.grade?'printed':'printed_blank';
        fields.nameState=fields.name==='?'?'source_placeholder':'printed';
        fields.firstAscentState=fields.firstAscent?'printed':'printed_blank';
        fields.descriptionState=fields.description?'printed':'printed_blank';
        fields.labelState=fields.label?'printed':'printed_blank';
      }
      const kind=columns?routeKind(str(fields.type),str(fields.style),page?.sourceUrl??''):'boulder_problem';
      const cited:TopoRecord['citations']={};
      for(const [field,value] of Object.entries(fields))if(columns || (value!==undefined&&value!==null&&value!==''&&(!Array.isArray(value)||value.length)))cited[field]=citation(unit);
      const sectorUnit=units.find(other=>other.pageId===unit.pageId&&other.kind==='place_heading'&&
        str(other.fieldHints?.name)===str(columns?fields.areaName:fields.sectorName));
      if(sectorUnit&&columns&&str(fields.areaName))cited.areaName=citation(sectorUnit);
      if(sectorUnit&&!columns&&str(fields.sectorName))cited.sectorName=citation(sectorUnit);
      records.push({key:evidenceHash({unit:unit.key,kind}),kind,sourceUnitKey:unit.key,fields,citations:cited,extraction:'deterministic'});
    }
    if(unit.kind==='place_heading' && ['sector','area'].includes(str(unit.fieldHints?.placeKind))) {
      const kind=unit.fieldHints!.placeKind as 'sector'|'area';
      const bodyUnit=units.find(other=>other.pageId===unit.pageId&&other.kind==='text_region'&&
        str(other.fieldHints?.sectionKey)===str(unit.locator.sectionKey)&&str(other.fieldHints?.sectionHeading)===unit.rawText);
      const fields:Json={name:str(unit.fieldHints!.name)};
      const citations:TopoRecord['citations']={name:citation(unit)};
      if(str(unit.fieldHints?.sectorNumber)) {
        fields.sectorNumber=str(unit.fieldHints?.sectorNumber);
        citations.sectorNumber=citation(unit);
      }
      if(bodyUnit) {fields.description=bodyUnit.rawText;citations.description=citation(bodyUnit);}
      records.push({key:evidenceHash({unit:unit.key,kind}),kind,sourceUnitKey:unit.key,fields,
        citations,extraction:'deterministic'});
    }
    if(unit.kind==='text_region'&&str(unit.fieldHints?.noteKind)==='access_note') {
      records.push({key:evidenceHash({unit:unit.key,kind:'access_note'}),kind:'access_note',sourceUnitKey:unit.key,
        fields:{text:unit.rawText,heading:str(unit.fieldHints?.sectionHeading)},
        citations:{text:citation(unit),heading:citation(unit)},extraction:'deterministic'});
    } else if(unit.kind==='text_region'&&str(unit.fieldHints?.sectionHeading)) {
      const sectionIndex=Number(unit.locator.sectionIndex);
      const sourceSection=Number.isSafeInteger(sectionIndex)?
        obj(arr(obj(pageById.get(unit.pageId)?.artifact).sections)[sectionIndex]):{};
      // Captured h4+ captions remain source text. Only h1–h3 sections can
      // introduce access or safety notes in the independent web census.
      if(Number(sourceSection.headingLevel)>3)continue;
      const kind=sectionNoteKind(unit.fieldHints?.sectionHeading);
      const headingUnit=units.find(other=>other.pageId===unit.pageId&&other.kind==='place_heading'&&
        str(other.locator.sectionKey)===str(unit.fieldHints?.sectionKey));
      if(kind)records.push({key:evidenceHash({unit:unit.key,kind}),kind,sourceUnitKey:unit.key,
        fields:{text:unit.rawText,heading:str(unit.fieldHints?.sectionHeading)},
        citations:{text:citation(unit),heading:citation(headingUnit??unit)},extraction:'deterministic'});
    }
    if(unit.kind==='image_label'&&unit.rawText.trim()) {
      const matching=isMapAnnotation(unit,pageById.get(unit.pageId))?[]:records.filter(record=>record.kind.endsWith('_route')||record.kind==='boulder_problem')
        .filter(record=>norm(record.fields.label)===norm(unit.rawText)&&
          units.find(source=>source.key===record.sourceUnitKey)?.pageId===unit.pageId);
      const fields:Json={labelText:unit.rawText,routeRecordKey:matching.length===1?matching[0]!.key:null};
      records.push({key:evidenceHash({unit:unit.key,kind:'image_label'}),kind:'image_label',sourceUnitKey:unit.key,
        fields,citations:{labelText:citation(unit)},extraction:'deterministic'});
    }
  }
  const byUnit=new Map(units.map(unit=>[unit.key,unit]));
  for(const route of records.filter(record=>['sport_route','multipitch_route','boulder_problem'].includes(record.kind))) {
    const unit=byUnit.get(route.sourceUnitKey)!;
    const area=records.find(record=>record.kind==='area'&&byUnit.get(record.sourceUnitKey)?.pageId===unit.pageId&&
      str(record.fields.name)===str(route.fields.areaName));
    if(area) {route.fields.parentAreaRecordKey=area.key;route.citations.parentAreaRecordKey=route.citations.areaName!;}
    const namedSector=records.find(record=>record.kind==='sector'&&byUnit.get(record.sourceUnitKey)?.pageId===unit.pageId&&
      str(record.fields.name)===str(route.fields.sectorName));
    if(namedSector) {route.fields.parentSectorRecordKey=namedSector.key;route.citations.parentSectorRecordKey=route.citations.sectorName!;}
  }
  const webSectors=new Map<string,TopoRecord>();
  for(const route of records.filter(record=>['sport_route','multipitch_route','boulder_problem'].includes(record.kind))) {
    const unit=byUnit.get(route.sourceUnitKey);
    if(!unit?.columns||!str(route.fields.sectorName))continue;
    const mapKey=`${unit.pageId}:${str(route.fields.sectorName)}`;
    let sector=webSectors.get(mapKey);
    if(!sector) {
      const area=records.find(record=>record.kind==='area'&&byUnit.get(record.sourceUnitKey)?.pageId===unit.pageId&&
        str(record.fields.name)===str(route.fields.areaName));
      const fields:Json={name:route.fields.sectorName,areaName:route.fields.areaName,
        parentAreaRecordKey:area?.key??null};
      const citations:TopoRecord['citations']={name:citation(unit),areaName:route.citations.areaName??citation(unit)};
      if(area)citations.parentAreaRecordKey=route.citations.areaName??citation(unit);
      sector={key:evidenceHash({pageId:unit.pageId,kind:'sector',name:route.fields.sectorName}),kind:'sector',
        sourceUnitKey:unit.key,fields,citations,extraction:'deterministic'};
      webSectors.set(mapKey,sector);
      records.push(sector);
    }
    route.fields.parentSectorRecordKey=sector.key;
    route.citations.parentSectorRecordKey=route.citations.sectorName??citation(unit);
  }
  return records;
}

export function verifyTopoRecords(units: readonly SourceUnit[], records: readonly TopoRecord[], input: {
  expectedPageCount?: number | null; actualPageCount: number; captureComplete: boolean; sourceReadable: boolean;
  pages: readonly TopoPage[]; checkedAt?: string; verifiedPageRecordHashes?: Readonly<Record<string,string>>;
  pagesNeedingCorrection?: readonly string[]; independentSourceCheckPassed?: boolean;
  externalIssues?: readonly TopoIssue[]; assessedPageImages?: readonly string[];
  confirmedEmptyPageIds?: readonly string[]; semanticWebPageIds?:readonly string[]
}): TopoReceipt {
  const issues:TopoIssue[]=[...(input.externalIssues??[])];
  if(!input.independentSourceCheckPassed)
    issues.push({code:'independent_source_check_required',message:'An independent census against the original source is required'});
  if(!input.sourceReadable)issues.push({code:'source_unreadable',message:'Original source bytes or page images are unavailable'});
  if(!input.captureComplete)issues.push({code:'partial_capture',message:'The source capture or ingestion run is incomplete'});
  if(input.expectedPageCount!=null && input.expectedPageCount!==input.actualPageCount)
    issues.push({code:'page_count_mismatch',message:`Captured ${input.actualPageCount} of ${input.expectedPageCount} expected pages`});
  if(!input.actualPageCount)issues.push({code:'empty_inventory',message:'No source pages were captured'});
  if(!units.some(unit=>unit.kind==='route_row'))issues.push({code:'no_route_rows',message:'No explicit route rows were inventoried; inspect the source before an empty export'});
  for(const pageId of input.pagesNeedingCorrection??[])
    issues.push({code:'page_needs_correction',pageId,message:'A reviewer found a page discrepancy that has not been resolved'});
  for(const page of input.pages) {
    const artifact=obj(page.artifact);
    if(((arr(artifact.imageRegions).length>0&&!units.some(unit=>unit.pageId===page.id&&unit.kind==='image_label'))||
      (str(artifact.mediaType).startsWith('image/')&&!units.some(unit=>unit.pageId===page.id&&unit.kind==='image_label')))&&
      !input.assessedPageImages?.includes(page.id))
      issues.push({code:'image_labels_unexamined',pageId:page.id,
        message:`Page ${page.pageNumber} has source imagery without a verified route-label inventory`});
    if(((str(artifact.nativeLayoutText)&&artifact.mediaType==='application/pdf'&&units.some(unit=>unit.pageId===page.id&&unit.kind==='route_row'))||
      units.some(unit=>unit.pageId===page.id&&unit.kind==='image_label'))&&
      input.verifiedPageRecordHashes?.[page.id]!==pageRecordsSha256(units,records,page.id))
      issues.push({code:'visual_verification_required',pageId:page.id,message:`Page ${page.pageNumber} route rows or image labels need a source-image check`});
    if(arr(artifact.warnings).some(value=>/truncat|incomplete|partial|limit/iu.test(str(value))))
      issues.push({code:'truncated_evidence',message:`Page ${page.pageNumber} reports truncated or incomplete evidence`});
    if(!str(artifact.nativeLayoutText)&&!arr(artifact.tables).length&&!arr(artifact.sections).length&&
      !arr(artifact.textBlocks).length&&page.imageStoragePath)
      issues.push({code:'unreadable_page',message:`Page ${page.pageNumber} needs a visual extraction pass`});
    if(obj(artifact.source).kind==='web_snapshot'&&!arr(artifact.tables).length&&!arr(artifact.sections).length&&
      !arr(artifact.textBlocks).length&&!input.confirmedEmptyPageIds?.includes(page.id))
      issues.push({code:'empty_web_page',pageId:page.id,message:`Captured web page ${page.pageNumber} contains no readable text or rows`});
  }
  const byKey=new Map(units.map(u=>[u.key,u]));
  const recordsByKey=new Map(records.map(record=>[record.key,record]));
  for(const unit of units.filter(u=>u.kind==='route_row')) {
    const matching=records.filter(r=>r.sourceUnitKey===unit.key && ['sport_route','boulder_problem','multipitch_route'].includes(r.kind));
    if(matching.length!==1) {issues.push({code:matching.length?'duplicate_route_row':'missing_route_row',sourceUnitKey:unit.key,
      message:`Source route row has ${matching.length} records`});continue;}
    const record=matching[0]!;
    const expected=unit.fieldHints??{};
    for(const [field,value] of Object.entries(expected)) {
      if(value===null||value===undefined||value===''||(Array.isArray(value)&&!value.length))continue;
      if(evidenceHash(record.fields[field])!==evidenceHash(value))issues.push({code:'field_mismatch',sourceUnitKey:unit.key,recordKey:record.key,field,message:`${field} differs from printed source`});
    }
    if(unit.columns) {
      if(evidenceHash(record.fields.sourceColumns)!==evidenceHash(unit.columns))issues.push({code:'source_columns_mismatch',sourceUnitKey:unit.key,recordKey:record.key,message:'Printed table columns were changed or omitted'});
      if(!str(record.fields.name))issues.push({code:'missing_route_field',sourceUnitKey:unit.key,recordKey:record.key,message:'Route name is absent'});
      for(const [field,names] of [
        ['name',['route name','nome da via','via','name','nome']],
        ['grade',['grade','grau','difficulty','dificuldade','cotacao']],
        ['label',['#','number','número','numero']],
        ['style',['style','estilo','climbing style']],
        ['type',routeTypeHeaders],
        ['firstAscent',['opened by','first ascent','1ª ascensão','primeira ascensão']],
        ['description',['description','descricao','descrição','comments','comentarios','comentários']],
        ['quality',['quality','qualidade']],
        ['rockType',['rock type','tipo de rocha']],
        ['openedDate',['opened','date','data']],
        ['boltConditions',['bolt conditions','estado das chapas','estado da equipagem']],
        ['rebolted',['rebolted','reequipada','reequipado']]
      ] as const)if(str(record.fields[field])!==column(unit.columns,[...names]))
        issues.push({code:'field_mismatch',sourceUnitKey:unit.key,recordKey:record.key,field,message:`Printed ${field} differs from source`});
      const page=input.pages.find(page=>page.id===unit.pageId);
      const expectedKind=routeKind(column(unit.columns,routeTypeHeaders),
        column(unit.columns,['style','estilo','climbing style']),page?.sourceUrl??'');
      if(record.kind!==expectedKind)issues.push({code:'wrong_route_kind',sourceUnitKey:unit.key,recordKey:record.key,message:'Route type differs from printed style and type'});
      const sectorName=column(unit.columns,['sub sector','subsector','sub setor','subsetor']);
      if(sectorName) {
        const sector=recordsByKey.get(str(record.fields.parentSectorRecordKey));
        if(str(record.fields.sectorName)!==sectorName||sector?.kind!=='sector'||str(sector.fields.name)!==sectorName)
          issues.push({code:'wrong_route_parent',sourceUnitKey:unit.key,recordKey:record.key,message:'Route is not linked to its printed sector'});
      }
      if(str(record.fields.areaName)) {
        const area=recordsByKey.get(str(record.fields.parentAreaRecordKey));
        if(area?.kind!=='area'||str(area.fields.name)!==str(record.fields.areaName))
          issues.push({code:'wrong_route_parent',sourceUnitKey:unit.key,recordKey:record.key,message:'Route is not linked to its printed page area'});
      }
    } else if(str(record.fields.sectorName)) {
      const sector=recordsByKey.get(str(record.fields.parentSectorRecordKey));
      if(sector?.kind!=='sector'||str(sector.fields.name)!==str(record.fields.sectorName))
        issues.push({code:'wrong_route_parent',sourceUnitKey:unit.key,recordKey:record.key,message:'PDF route is not linked to its sector heading'});
    }
  }
  for(const unit of units.filter(u=>u.kind==='place_heading'&&['sector','area'].includes(str(u.fieldHints?.placeKind))))
    if(records.filter(r=>r.sourceUnitKey===unit.key&&r.kind===unit.fieldHints?.placeKind).length!==1)
      issues.push({code:'missing_place_heading',sourceUnitKey:unit.key,message:'Place heading has no unique record'});
  for(const unit of units.filter(u=>u.kind==='text_region')) {
    if(input.semanticWebPageIds?.includes(unit.pageId))continue;
    if(str(unit.fieldHints?.noteKind)!=='access_note') {
      const sectionIndex=Number(unit.locator.sectionIndex);
      const sourceSection=Number.isSafeInteger(sectionIndex)?
        obj(arr(obj(input.pages.find(page=>page.id===unit.pageId)?.artifact).sections)[sectionIndex]):{};
      if(Number(sourceSection.headingLevel)>3)continue;
    }
    const kind=str(unit.fieldHints?.noteKind)==='access_note'?'access_note':sectionNoteKind(unit.fieldHints?.sectionHeading);
    if(kind&&records.filter(record=>record.sourceUnitKey===unit.key&&record.kind===kind).length!==1)
      issues.push({code:'missing_note',pageId:unit.pageId,sourceUnitKey:unit.key,message:'Printed access or safety text has no unique typed record'});
  }
  for(const unit of units.filter(u=>u.kind==='image_label')) {
    const matches=records.filter(record=>record.sourceUnitKey===unit.key&&record.kind==='image_label');
    const checkedMapAnnotation=isMapAnnotation(unit,input.pages.find(page=>page.id===unit.pageId))&&
      input.verifiedPageRecordHashes?.[unit.pageId]===pageRecordsSha256(units,records,unit.pageId);
    if(matches.length!==1||!str(matches[0]?.fields.routeRecordKey)&&!checkedMapAnnotation)
      issues.push({code:'unlinked_image_label',pageId:unit.pageId,sourceUnitKey:unit.key,
        message:'An image label is unreadable, unmatched, or ambiguous against route rows'});
  }
  for(const record of records) {
    const unit=byKey.get(record.sourceUnitKey);
    const compatible=unit&&(
      (['sport_route','multipitch_route','boulder_problem'].includes(record.kind)&&unit.kind==='route_row')||
      (record.kind==='area'&&unit.kind==='place_heading')||
      (record.kind==='sector'&&(unit.kind==='place_heading'||unit.kind==='route_row'))||
      (['access_note','safety_note'].includes(record.kind)&&unit.kind==='text_region')||
      (record.kind==='image_label'&&unit.kind==='image_label'));
    if(!compatible)
      issues.push({code:'unsupported_record',recordKey:record.key,message:'Record does not map to a matching source unit'});
    for(const [field,value] of Object.entries(record.fields)) {
      if(value===null||value===undefined||value===''||(Array.isArray(value)&&!value.length))continue;
      const cite=record.citations[field],citedUnit=cite?byKey.get(cite.sourceUnitKey):undefined;
      const semanticSpan=Boolean(citedUnit&&cite&&input.semanticWebPageIds?.includes(citedUnit.pageId)&&
        ['access_note','safety_note'].includes(record.kind)&&cite.locator.semanticRecipe==='web-semantic-review-v1'&&
        Number.isSafeInteger(cite.locator.normalizedTextStart)&&Number.isSafeInteger(cite.locator.normalizedTextEnd)&&
        str(citedUnit.rawText).normalize('NFC').replace(/[\s\u200b]+/gu,' ').trim().slice(Number(cite.locator.normalizedTextStart),Number(cite.locator.normalizedTextEnd))===cite.sourceText&&
        evidenceHash(Object.fromEntries(Object.entries(cite.locator).filter(([key])=>!['normalizedTextStart','normalizedTextEnd','semanticRecipe'].includes(key))))===evidenceHash(citedUnit.locator));
      if(!unit||!cite||!citedUnit||cite.pageId!==citedUnit.pageId||!semanticSpan&&(cite.sourceText!==citedUnit.rawText||evidenceHash(cite.locator)!==evidenceHash(citedUnit.locator)))
        issues.push({code:'invalid_field_citation',recordKey:record.key,field,message:'Field citation does not bind the exact source unit'});
      else if(['name','grade','firstAscent','sectorName','areaName','subsectorName','sectorNumber','heading','labelText'].includes(field)&&
        !(field==='name'&&record.fields.nameState==='source_placeholder'&&citedUnit.kind==='route_row'&&!citedUnit.columns)&&
        !norm(citedUnit.rawText).includes(norm(value)))
        issues.push({code:'unsupported_field_value',recordKey:record.key,field,message:'Field wording is absent from its cited source unit'});
      else if(['description','text'].includes(field)&&['area','sector','access_note','safety_note'].includes(record.kind)&&str(value)!==(semanticSpan?cite.sourceText:citedUnit.rawText))
        issues.push({code:'field_mismatch',recordKey:record.key,field,message:'Text field differs from cited source wording'});
    }
  }
  const pageIds=new Set(input.pages.map(p=>p.id));
  for(const unit of units)if(!pageIds.has(unit.pageId))issues.push({code:'orphan_source_unit',sourceUnitKey:unit.key,message:'Unit page is absent'});
  const failedRouteKeys=new Set(issues.filter(i=>i.sourceUnitKey).map(i=>i.sourceUnitKey));
  const visuallyUnchecked=new Set(issues.filter(i=>['visual_verification_required','image_labels_unexamined'].includes(i.code)).map(i=>i.pageId));
  return {schemaVersion:1,inventorySha256:evidenceHash(units),recordsSha256:evidenceHash(records),checkedAt:input.checkedAt??new Date().toISOString(),
    counts:{units:units.length,routeRows:units.filter(u=>u.kind==='route_row').length,records:records.length,
      verifiedRoutes:input.independentSourceCheckPassed?units.filter(u=>u.kind==='route_row'&&!failedRouteKeys.has(u.key)&&!visuallyUnchecked.has(u.pageId)).length:0},
    issues,ready:issues.length===0};
}
