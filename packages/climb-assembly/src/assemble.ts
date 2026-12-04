import {hasEstimatedSection} from '@batestinha/rockexplorer/climbing/access-presentation';
import {completePhysicalHierarchy} from '@batestinha/rockexplorer/climbing/automatic-hierarchy';
import {z} from 'zod';
import {RawFactSchema} from './raw-facts.js';
import {createHash} from 'node:crypto';
import {sourceSubjectPlace,type SourceSubjectFact} from '@batestinha/rockexplorer/source-subject';
import {isClimb} from '@batestinha/rockexplorer/climbing/roped-model';
import {RecordFieldsSchema,ClimbingRecordSchema,assertClimbingGraph,PARENT_KINDS,type RecordFields,type ClimbingRecord} from '@batestinha/rockexplorer/climbing/model';
import {sourceContextReference,isClimbSourceContribution,protectedClimbContext,missingClimbElements,hasClimbLocation,validateCurrentClimbDelivery,RockSuiteClimbDeliverySchema,RockSuiteClimbReceiptSchema} from '@batestinha/rockexplorer/climbing/climb-delivery';
import {canonicalValue,newHumanRecord,replaceRecordReferences,newSourceRecord,contribute,withCompletionHold,RecordStateSchema,type RecordState} from '@batestinha/rockexplorer/climbing/record-state';
import {sourceRecordContribution,sourceRecordKind,sourceScalarFacts,type CurrentSourceFact} from './source-record.js';
import {estimatedEntry,guideSection,type GuideSectionBasis} from '@batestinha/rockexplorer/climbing/guide-access';
import {parkingNameKey as placeNameKey} from './source-access.js';
import {emptySourceFields} from './source-record.js';
import {sourceAccessContributions,sectorEntry} from './source-access.js';

import {SourcePitchSequenceSchema,VariantOfClaimSchema,VARIANT_OF_FIELD} from '@batestinha/rockexplorer/climbing/source-claims';
import {resolveSourceParents} from './source-integrity.js';
import {sourceClimbName,sourceLocationHint} from './source-location.js';
import {approachLength,approachMetres,joinApproachCoordinates,type ApproachCoordinate} from '@batestinha/rockexplorer/climbing/approach-network';
import {approachSectorArrival,pointReachesSector} from '@batestinha/rockexplorer/map/approach-clip';
import {assertImportedBoundaries} from '@batestinha/rockexplorer/climbing/imported-boundaries';
import {sourceStatesMultipitch} from '@batestinha/rockexplorer/climbing/record-information';

const sha=(v:unknown)=>createHash('sha256').update(canonicalValue(v)).digest('hex');
const identity=(v:string)=>{const h=sha(v);return `${h.slice(0,8)}-${h.slice(8,12)}-5${h.slice(13,16)}-a${h.slice(17,20)}-${h.slice(20,32)}`;};
type Snapshot=z.infer<typeof SnapshotSchema>;
export type AssemblyInput=z.input<typeof AssemblyInputSchema>;
type RockLabelFinding={code:'rock_printed_label_conflict'|'rock_printed_label_invalid';recordId:string;name:string;labels:string[]};
export type Candidate={subjectId:string;id:string;records:{id:string;referenceRevision?:number|undefined;fields:RecordFields;aliases:string[];evidenceIds:string[];replaces:{key:string;revision:number}[]}[];
  retireLegacyContext:{id:string;key:string;revision:number}[];
  access?:ReturnType<typeof accessPreparation>;
  dependencies:string[];missing:ReturnType<typeof missingClimbElements>;errors:string[];findings?:RockLabelFinding[];dependencySha256:string;
  /** Dependencies that contribute only evidence the verified guide outline assigned to a place (guide-outline-v1). */
  outlineSubjects?:string[];
  /** Drawn approach legs no parking reaches: held and listed, never delivered alone (leg-network). */
  heldApproaches?:{name:string;evidenceIds:string[];reason:string}[]};

const SnapshotSchema=z.object({sourceId:z.string().uuid(),aliases:z.array(z.tuple([z.string(),z.string()])).max(250000),
  boundaryRecords:z.array(ClimbingRecordSchema).max(50000),
  records:z.array(z.object({independent:z.boolean()}).passthrough().transform(({independent,...state})=>({...RecordStateSchema.parse(state),independent}))).max(50000),
  heads:z.array(z.object({climb_id:z.string(),revision:z.coerce.number().int().positive(),revision_id:z.string().uuid(),operation:z.enum(['UPSERT','WITHDRAW']),context_ids:z.array(z.string()).max(256)}).strict()).max(50000),
  imports:z.array(z.object({id:z.string(),complete:z.boolean()}).strict()).max(50000),
}).strict();
const AssemblyInputSchema=z.object({sourceId:z.string().uuid(),rows:z.array(z.object({sequence:z.number().int().positive(),receivedAt:z.string().datetime({offset:true}),fact:RawFactSchema}).strict()).max(100000),
  snapshot:SnapshotSchema,settledSubjectIds:z.array(z.string().uuid()).max(50000),pendingMediaSubjects:z.array(z.string().uuid()).max(50000),
  photos:z.array(z.object({subjectId:z.string().uuid(),media:RecordFieldsSchema.shape.media.element,drawing:RecordFieldsSchema.shape.climb.unwrap().shape.drawings.element.nullable()}).strict()).max(100000),
  sourceLabel:z.object({title:z.string(),url:z.string().nullable(),kind:z.string(),edition:z.string().nullable(),guide:z.string().nullable()}).strict().optional(),
  /** Container placement from the source's independently verified guide outline (guide-outline-v1). */
  parentOverrides:z.record(z.string().uuid(),z.string().uuid()).optional(),
  /** An earlier reading the verified outline identified as one of its places: reading subject -> place subject.
   * The reading contributes its reviewed evidence to that place; the outline alone states its name and parent. */
  outlineEvidence:z.record(z.string().uuid(),z.string().uuid()).optional(),
  /** A current withdrawn head, bound by the producer to a same-edition delivered UPSERT. */
  archivedContext:z.object({climbId:z.string(),withdrawRevisionId:z.string().uuid(),contextIds:z.array(z.string()).max(256)}).strict().optional(),
  /** Access a reading states about a rock or sector, by the outline sector holding it: reading subject -> sector subject. */
  outlineAccess:z.record(z.string().uuid(),z.string().uuid()).optional(),
  /** The positioned rocks of each sector, by sector subject (its outline node and every reading the outline assigns to it):
   * where written directions arrive when the sector has neither border nor point (train 20, E′). The same list for every
   * climb of the sector, so they all state one approach. */
  sectorRocks:z.record(z.string().uuid(),z.array(z.tuple([z.number().min(-180).max(180),z.number().min(-90).max(90)])).max(2000)).optional(),
  /** Live containers the OTHER parts of this source's declared book hold (source_guide_parts), as the owner shows them. */
  bookRecords:z.array(z.object({id:z.string(),kind:z.string(),name:z.string().nullable(),parentId:z.string().nullable(),
    stage:z.string().nullable()}).strict()).max(5000).optional(),
}).strict();
/** Facts the verified outline owns for its places. */
const OUTLINE_STRUCTURE=new Set(['name','source_name','subject_relation']);
const ACCESS_FIELDS=new Set(['served_by_parking','approach_route']);

/** Producer-owned measurements and access completeness. No invented connector
 * turns an incomplete source approach into a complete one. */
function accessPreparation(records:Candidate['records'],sectorId:string){
  const byId=new Map(records.map(r=>[r.id,r.fields])),sector=byId.get(sectorId)!;
  const parkings=records.filter(r=>r.fields.kind==='PARKING'&&r.fields.spatial.point).map(r=>r.id).sort();
  const approaches=records.filter(r=>r.fields.kind==='APPROACH').sort((a,b)=>a.id.localeCompare(b.id));
  const distances:Record<string,{metres:number|null;basis:'GEOMETRY'|'ESTIMATED_GEOMETRY'|'SOURCE_STATED'|'UNKNOWN'}>={};
  const routing:Record<string,[number,number]>={};
  let connected=false,reaches=false;
  for(const {id,fields:r} of approaches){
    const parts=r.segmentIds.map(s=>byId.get(s)?.line?.coordinates);
    const line=parts.length&&parts.every(Boolean)?joinApproachCoordinates(parts as [number,number][][]):null;
    const metres=line?approachLength(line):r.sourceAccess?.metres??null;
    const estimated=r.segmentIds.some(id=>hasEstimatedSection(byId.get(id)?.pathSections));
    distances[id]={metres,basis:line?(estimated?'ESTIMATED_GEOMETRY':'GEOMETRY'):metres?'SOURCE_STATED':'UNKNOWN'};
    const parking=r.parkingId?byId.get(r.parkingId)?.spatial.point:null;
    const starts=Boolean(parking&&line&&JSON.stringify(line[0])===JSON.stringify(parking.coordinates));
    connected||=starts;
    const arrival=line&&sector.spatial.footprint?approachSectorArrival(sector.spatial.footprint,line):undefined;
    reaches||=Boolean(starts&&line&&arrival&&approachMetres(arrival.coordinate,line.at(-1)!)<=.02);
    if(starts&&line&&sector.spatial.footprint&&!arrival&&!pointReachesSector(sector.spatial.footprint,line[0]!))
      routing[id]=line.at(-1)!;
  }
  const missing=[...(!parkings.length?['parking' as const]:[]),...(!approaches.length?['approach' as const]:[]),
    ...(!connected?['parking_connection' as const]:[]),...(!reaches?['sector_border' as const]:[])];
  return {sectorId,distances,routing,complete:!missing.length,parkingIds:parkings,approachIds:approaches.map(r=>r.id),missing};
}

/** The connectors a guide approach still needs once its own stretches are compared: parking to its line,
 * between two of its stretches whose compared ends no longer meet exactly, and from its line's end to the
 * sector border (for written directions only, parking to the sector). Each is a straight estimated connector
 * here; the producer routes every one over Valhalla before any delivery (rules 5). */
export function finishGuideAccess(raw:unknown){
  const {records,sectorId,sectorRocks}=z.object({records:z.array(z.object({id:z.string(),fields:RecordFieldsSchema}).passthrough()),
    sectorId:z.string(),sectorRocks:z.array(z.tuple([z.number(),z.number()])).max(2000).optional()}).parse(raw);
  const byId=new Map(records.map(r=>[r.id,r])),outline=byId.get(sectorId)?.fields.spatial.footprint;
  // Without a border: the sector's own point (never a sketch-placed one), else its nearest positioned rock (train 20, E′).
  const spatial=byId.get(sectorId)?.fields.spatial;
  const sectorPoint=!outline&&spatial?.point&&(spatial.precision==='PRECISE'||spatial.precision==='APPROXIMATE')?spatial.point.coordinates as [number,number]:null;
  const added:Candidate['records']=[],updated=new Map<string,string[]>();
  const line=(id:string)=>byId.get(id)?.fields.line?.coordinates;
  const connector=(a:(typeof records)[number],key:string,coords:[number,number][],basis:GuideSectionBasis)=>{
    const id=identity('estimated-access:'+a.id+':'+key);
    const fields={...emptySourceFields('PATH_SEGMENT',a.fields.name),generated:true,sources:a.fields.sources,stage:a.fields.stage,
      line:{type:'LineString' as const,coordinates:coords},pathSections:[guideSection(coords,id,basis,true)]};
    added.push({id,fields,aliases:[],evidenceIds:[basis.evidenceId],replaces:[]});
    return id;
  };
  for(const a of records){
    const r=a.fields,basis=r.sourceAccess?.guideEvidence;
    if(r.kind!=='APPROACH'||r.sectorId!==sectorId||!basis)continue;
    const ids:string[]=[];
    for(const [i,id] of r.segmentIds.entries()){
      const end=i?line(r.segmentIds[i-1]!)?.at(-1):undefined,start=line(id)?.[0];
      if(end&&start&&canonicalValue(end)!==canonicalValue(start))ids.push(connector(a,'join:'+id,[end,start],basis));
      ids.push(id);
    }
    const parking=r.parkingId?byId.get(r.parkingId)?.fields.spatial.point?.coordinates:undefined;
    const first=r.segmentIds.length?line(r.segmentIds[0]!)?.[0]:undefined;
    const coords=!parking?undefined:first?(approachMetres(parking,first)>.01?[parking,first]:undefined):
      r.description.trim()&&(outline||sectorPoint||sectorRocks?.length)?sectorEntry(parking,{footprint:outline??null,point:sectorPoint,rocks:sectorRocks??[]}):undefined;
    if(coords)ids.unshift(connector(a,first?'parking':'entry',coords,basis));
    if(canonicalValue(ids)!==canonicalValue(r.segmentIds)){r.segmentIds=ids;updated.set(a.id,ids);}
  }
  const all=()=>[...records,...added].map(r=>({id:r.id,fields:r.fields,aliases:[],evidenceIds:[],replaces:[]}));
  // A line that stops short of the sector border gets one more connector, from its end to the border.
  for(const [approachId,end] of Object.entries(accessPreparation(all(),sectorId).routing).sort(([a],[b])=>a.localeCompare(b))){
    const a=byId.get(approachId),basis=a?.fields.sourceAccess?.guideEvidence,coords=outline?estimatedEntry(end,outline):undefined;
    if(!a||!basis||!coords)continue;
    a.fields.segmentIds=[...a.fields.segmentIds,connector(a,'border',coords,basis)];updated.set(approachId,a.fields.segmentIds);
  }
  return {added,updated:[...updated].map(([id,segmentIds])=>({id,segmentIds})),access:accessPreparation(all(),sectorId)};
}

/** Access measurements again, after the producer routed or withheld approach geometry. */
export function recomputeAccess(raw:unknown){
  const {records,sectorId}=z.object({records:z.array(z.object({id:z.string(),fields:RecordFieldsSchema}).passthrough()),
    sectorId:z.string()}).parse(raw);
  return accessPreparation(records.map(r=>({id:r.id,fields:r.fields,aliases:[],evidenceIds:[],replaces:[]})),sectorId);
}

/** All source interpretation happens here, before the outbox exists. No receiver
 * repair, invented containers, proximity parenting or parent-only candidate. */
export function assemble(raw:AssemblyInput, onlySubjectId?:string):Candidate[]{
  const input=AssemblyInputSchema.parse(raw);
  if(input.snapshot.sourceId!==input.sourceId)throw Error('assembly_source_binding');
  const aliases=new Map(input.snapshot.aliases),settled=new Set(input.settledSubjectIds);
  const owned=(subject:string)=>aliases.get('climbing_ingest:'+input.sourceId+':'+subject)??aliases.get(input.sourceId+':'+subject);
  // The verified guide outline owns its places' identity, names and parents. An earlier reading of one of
  // its places contributes the rest of its reviewed evidence to that place, and access stated on a rock
  // belongs to the sector that holds it. Such evidence never claims the reading's identity (no alias).
  const outline=new Map(Object.entries(input.outlineEvidence??{})),outlineAccess=new Map(Object.entries(input.outlineAccess??{}));
  // A place the owner already holds under an earlier reading stays that record when an outline adopts the reading
  // (Serra da Freita, 2026-11-21: an outline written after delivery gave its sector, area and region new ids, and
  // only a colliding parking alias kept a second set of containers from the owner). Only a record of the outline
  // place's own kind, and only when every reading of the place names the same one; the place's own aliases join it.
  // Otherwise the place keeps its new identity and the producer holds the climb (context_identity_unresolved).
  const heldKind=new Map(input.snapshot.records.map(s=>[s.record.id,s.record.kind] as [string,string]));
  const archived=new Set(input.snapshot.records.filter(s=>s.record.stage==='ARCHIVED').map(s=>s.record.id));
  const placeKind=new Map<string,string>();
  for(const r of input.rows)if(!placeKind.has(r.fact.sourceSubjectId)){
    try{placeKind.set(r.fact.sourceSubjectId,sourceRecordKind(r.fact.subjectKind));}catch{/* not a climbing place */}
  }
  // An archived twin never contests a live record of the place (Peninha, 2026-11-21: Kalash's readings name the live
  // 45af1c95 and the archived "Unnamed sector" cc504485): the place takes the one live record, or the one archived
  // record when no live one holds it; two live records, or two archived ones and no live, adopt none.
  const heldBy=new Map<string,Set<string>>();
  for(const [reading,place] of outline){
    const held=owned(reading);
    if(owned(place)||!held||heldKind.get(held)!==placeKind.get(place))continue;
    heldBy.set(place,(heldBy.get(place)??new Set()).add(held));
  }
  const history=input.archivedContext;
  const historical=new Set(onlySubjectId&&history&&owned(onlySubjectId)===history.climbId
    &&input.snapshot.heads.some(h=>h.climb_id===history.climbId&&h.operation==='WITHDRAW'
      &&h.revision_id===history.withdrawRevisionId&&h.context_ids.length===0)?history.contextIds:[]);
  const adopted=new Map<string,string|null>();
  for(const [place,held] of heldBy){
    const live=[...held].filter(id=>!archived.has(id));
    const retained=[...held].filter(id=>historical.has(id));
    adopted.set(place,live.length===1?live[0]!:live.length?null:
      held.size===1?[...held][0]!:retained.length===1?retained[0]!:null);
  }
  // A container with no record of its own and no adopted reading is the owner's record this source already holds under the
  // same kind, name and parent: the owner's own duplicate predicate (duplicate_container_same_source), which refuses a second
  // one (Baía do Mexilhoeiro, 2026-11-21: the outline's "Porco Voador" and "Preto e Branco" minted new sectors beside the
  // ones the source's earlier pipeline delivered, so every boulder showed context_parent_changed). Exactly one live record,
  // or none. A place whose name differs (Pedra Amarela's "Boulder Caos") keeps its own identity and its name proposal.
  const placeName=new Map<string,string>(),placeParent=new Map<string,string>();
  for(const r of [...input.rows].sort((a,b)=>a.sequence-b.sequence)){
    const f=r.fact;if(f.operation!=='upsert')continue;
    if(f.field==='name'&&typeof f.value==='string')placeName.set(f.sourceSubjectId,f.value);
    const v=f.value as {relation?:string;targetSourceSubjectId?:string}|null;
    if(f.field==='subject_relation'&&v?.relation==='parent'&&v.targetSourceSubjectId)placeParent.set(f.sourceSubjectId,v.targetSourceSubjectId);
  }
  for(const [subject,parent] of Object.entries(input.parentOverrides??{}))placeParent.set(subject,parent);
  const holdsThisSource=(s:RecordState)=>s.record.sources.some(x=>x.sourceId===input.sourceId)||
    s.contributions.some(c=>!c.withdrawn&&isClimbSourceContribution(c.key,input.sourceId,c.fields));
  // A part of a declared book (one guide split over several files) shares the book's places: its region or area named
  // like one another part already delivered is that record (Pedra do Urso, 2026-11-21: sectubaraog and sectdesertos each
  // read their own "Serra da Estrela" › "Pedra do Urso" beside pdurso's live f5a4f7b1 › 233739f0). Same kind, name and
  // parent as for this source's own records; exactly one live match, or none.
  const held=new Map<string,{id:string;kind:string;name:string|null;parentId:string|null;stage:string|null}>();
  for(const s of input.snapshot.records)if(holdsThisSource(s))held.set(s.record.id,{id:s.record.id,kind:s.record.kind,
    name:s.record.name??null,parentId:s.record.parentId??null,stage:s.record.stage??null});
  for(const r of input.bookRecords??[])if(!held.has(r.id))held.set(r.id,r);
  // The places this source holds (its own readings and the owner's records of it and of its book): a place's name with a
  // distance is a map's direction label, not a description paragraph (source-record placeDistanceLabel).
  const PLACE_KINDS=['REGION','AREA','SECTOR','CLIFF','BOULDER','PARKING'];
  const placeNames=new Set([...[...placeKind].filter(([,kind])=>PLACE_KINDS.includes(kind)).map(([subject])=>placeName.get(subject)??''),
    ...[...held.values()].filter(r=>PLACE_KINDS.includes(r.kind)).map(r=>r.name??'')].map(name=>placeNameKey(name)).filter(Boolean));
  const isPlaceName=(name:string)=>placeNames.has(placeNameKey(name));
  const sameNamed=new Map<string,string>();
  const containerOf=(subject:string):string|null=>owned(subject)??adopted.get(subject)??sameNamed.get(subject)??null;
  for(let pass=0;pass<4;pass++){
    for(const [subject,kind] of placeKind){
      if(!['REGION','AREA','SECTOR'].includes(kind)||owned(subject)||adopted.get(subject)||sameNamed.has(subject))continue;
      const key=placeNameKey(placeName.get(subject)??'');if(!key)continue;
      const parentSubject=placeParent.get(subject);
      const parent=parentSubject?containerOf(parentSubject):null;
      if(parentSubject&&!parent)continue;  // its parent is not yet an owner record: a later pass, or none
      const found=[...held.values()].filter(r=>r.kind===kind&&r.stage!=='ARCHIVED'&&placeNameKey(r.name??'')===key&&
        (r.parentId??null)===parent);
      if(found.length===1)sameNamed.set(subject,found[0]!.id);
    }
  }
  const canonical=(subject:string)=>owned(subject)??adopted.get(subject)??sameNamed.get(subject)??
    identity('climbing-source:climbing_ingest:'+input.sourceId+':'+subject);
  // An outline place, not one of its earlier readings, represents a record they share.
  const representative=new Map<string,string>();
  for(const id of [...new Set(input.rows.map(r=>r.fact.sourceSubjectId))].sort((a,b)=>Number(outline.has(a))-Number(outline.has(b))||(a<b?-1:a>b?1:0)))
    if(!representative.has(canonical(id)))representative.set(canonical(id),id);
  const subjectFor=(id:string)=>representative.get(canonical(id))??id;
  const ownKind=new Map<string,string>();
  for(const row of input.rows)if(!outline.has(row.fact.sourceSubjectId))ownKind.set(subjectFor(row.fact.sourceSubjectId),row.fact.subjectKind);
  const groups=new Map<string,CurrentSourceFact[]>(),identityRows=new Set<string>(),placeEvidence=new Set<string>(),accessRows=new Set<string>();
  for(const original of input.rows){
    const subject=original.fact.sourceSubjectId,place=outline.get(subject),sector=outlineAccess.get(subject);
    let id:string,row=original;
    if(sector&&ACCESS_FIELDS.has(row.fact.field)&&sector!==place){id=subjectFor(sector);accessRows.add(row.fact.revisionId);}
    else if(place){if(OUTLINE_STRUCTURE.has(row.fact.field))continue;id=subjectFor(place);placeEvidence.add(row.fact.revisionId);}
    else{id=subjectFor(subject);identityRows.add(subject);}
    const kind=ownKind.get(id);
    if(id!==subjectFor(subject)&&kind&&kind!==row.fact.subjectKind)row={...row,fact:{...row.fact,subjectKind:kind}};
    const group=groups.get(id)??[];group.push(row);groups.set(id,group);
  }
  const outlineSourced=(subject:string)=>!identityRows.has(subject)&&(outline.has(subject)||outlineAccess.has(subject));
  for(const group of groups.values())group.sort((a,b)=>a.sequence-b.sequence);
  // A guide outline owns a rock's identity. Its own printed label wins; an older
  // reading mapped to that rock supplies a label only when every labelled
  // reading agrees. Never choose the last of two conflicting photo labels.
  const originalRows=new Map<string,CurrentSourceFact[]>();
  for(const row of input.rows){const id=row.fact.sourceSubjectId,rows=originalRows.get(id)??[];rows.push(row);originalRows.set(id,rows);}
  const mappedReadings=new Map<string,string[]>();
  for(const [reading,place] of outline){const id=subjectFor(place),readings=mappedReadings.get(id)??[];readings.push(reading);mappedReadings.set(id,readings);}
  const sourceLabels=new Map<string,string|null>();
  const readingLabel=(subject:string)=>{
    if(sourceLabels.has(subject))return sourceLabels.get(subject)!;
    const rows=originalRows.get(subject)??[];
    const label=rows.length?sourceSubjectPlace(sourceScalarFacts(rows)).label?.trim()||null:null;
    sourceLabels.set(subject,label);return label;
  };
  const rockLabel=(subject:string,id:string,name:string,findings:RockLabelFinding[])=>{
    const own=!outline.has(subject)?readingLabel(subject):null;
    if(own){if(own.length<=24)return own;findings.push({code:'rock_printed_label_invalid',recordId:id,name,labels:[own.slice(0,80)]});return null;}
    const labels=[...new Set((mappedReadings.get(subject)??[]).map(readingLabel).filter((label):label is string=>Boolean(label)))];
    if(labels.some(label=>label.length>24)){findings.push({code:'rock_printed_label_invalid',recordId:id,name,labels:labels.slice(0,100).map(label=>label.slice(0,80))});return null;}
    if(labels.length>1)findings.push({code:'rock_printed_label_conflict',recordId:id,name,labels:labels.sort().slice(0,100)});
    return labels.length===1?labels[0]!:null;
  };
  const mergedParents=new Set<SourceSubjectFact>();
  const scalar=(rows:CurrentSourceFact[])=>{
    const originals=new Map(rows.map(row=>[row.sequence,row.fact]));
    return sourceScalarFacts(rows).map(f=>{
    // A permanent owner merge resolves references in this working assembly;
    // the original observations and their approval hashes stay immutable.
    if(f.operation!=='upsert'||!f.value||typeof f.value!=='object')return f;
    const v=f.value as Record<string,unknown>;
    const original=originals.get(f.sequence)!;
    const contracted=(target:string)=>target!==original.sourceSubjectId&&subjectFor(target)===subjectFor(original.sourceSubjectId);
    if(outline.has(original.sourceSubjectId)&&f.field==='spatial_observation'&&v.subject){
      // Where an outline place sits is the outline's statement; the reading keeps only its geometry.
      const {parentSourceSubjectId:_parent,...subject}=v.subject as Record<string,unknown>;
      return {...f,value:{...v,subject}};
    }
    if(f.field==='subject_relation'&&typeof v.targetSourceSubjectId==='string'){
      const mapped={...f,value:{...v,targetSourceSubjectId:subjectFor(v.targetSourceSubjectId)}};
      if(v.relation==='parent'&&contracted(v.targetSourceSubjectId))mergedParents.add(mapped);
      return mapped;
    }
    if(f.field==='spatial_observation'&&v.subject){const subject=v.subject as Record<string,unknown>;
      const mapped={...f,value:{...v,subject:{...subject,
        ...(typeof subject.parentSourceSubjectId==='string'?{parentSourceSubjectId:subjectFor(subject.parentSourceSubjectId)}:{})}}};
      if(typeof subject.parentSourceSubjectId==='string'&&contracted(subject.parentSourceSubjectId))mergedParents.add(mapped);
      return mapped;
    }
    return f;
    });
  };
  const scalarSubjects=[...groups].map(([subjectId,rows])=>({sourceId:input.sourceId,subjectId,facts:scalar(rows)}));
  const assertedParents=new Map(scalarSubjects.map(subject=>[subject.subjectId,subject.facts.some(f=>{
    if(f.operation!=='upsert'||mergedParents.has(f))return false;
    const v=f.value as {relation?:string;targetSourceSubjectId?:string;subject?:{parentSourceSubjectId?:string}}|null;
    return Boolean(f.field==='subject_relation'&&v?.relation==='parent'&&v.targetSourceSubjectId||
      f.field==='spatial_observation'&&v?.subject?.parentSourceSubjectId);
  })]));
  // A verified guide outline states where a rock or climb's container is. Earlier
  // container readings then do not compete with it; the outline itself was read
  // and independently checked against the guide's originals before adoption.
  const overrides=new Map(Object.entries(input.parentOverrides??{}).map(([subject,parent])=>[subjectFor(subject),subjectFor(parent)]));
  const subjects=resolveSourceParents(scalarSubjects,mergedParents).map(subject=>{
    const parent=overrides.get(subject.subjectId);
    if(parent===undefined||parent===subject.subjectId)return subject;
    return {...subject,facts:subject.facts.map(f=>f.field==='subject_relation'&&(f.value as {relation?:string})?.relation==='parent'?
      {...f,value:{relation:'parent',targetSourceSubjectId:parent}}:f)};
  });
  const source=new Map(subjects.map(s=>[s.subjectId,sourceSubjectPlace(s.facts)]));
  const kinds=new Map<string,ReturnType<typeof sourceRecordKind>>();
  for(const [id,place] of source){try{kinds.set(id,sourceRecordKind(place.subjectKind??''));}catch{/* Non-climbing observations remain internal. */}}
  const accepted=new Map(input.snapshot.records.map(s=>[s.record.id,s]));
  // Only bouldering problems get a physical boulder; trad and sport are always on cliffs (user, 2026-11-20): a rock
  // read as a boulder that a route or pitch climbs is a cliff (Boulder Azul, Blocos de Gulliver, Gaivota), and so is
  // one the owner already holds as a cliff, so a problem on it later delivers the same rock. The owner refuses a
  // route under a boulder (climb_rock_kind_mismatch).
  const rockOf=(id:string)=>{let parent=source.get(id)?.parentId??null;const seen=new Set<string>();
    while(parent&&!seen.has(parent)){seen.add(parent);if(['BOULDER','CLIFF'].includes(kinds.get(parent)??''))return parent;parent=source.get(parent)?.parentId??null;}
    return null;};
  const cliffs=new Set<string>();
  for(const [id,kind] of kinds)if(kind==='ROUTE'||kind==='PITCH'){const rock=rockOf(id);if(rock&&kinds.get(rock)==='BOULDER')cliffs.add(rock);}
  for(const [id,kind] of kinds)if(kind==='BOULDER'&&accepted.get(canonical(id))?.record.kind==='CLIFF')cliffs.add(id);
  for(const id of cliffs)kinds.set(id,'CLIFF');
  const available=(subject:string,kind:string)=>{const r=accepted.get(canonical(subject))?.record;return r?.kind===kind&&r.stage!=='ARCHIVED';};
  const value=(subject:string,field:string)=>groups.get(subject)?.filter(r=>r.fact.operation==='upsert'&&r.fact.field===field).at(-1)?.fact.value;
  const replacements=(id:string)=>(accepted.get(id)?.contributions??[]).filter(c=>!c.withdrawn&&isClimbSourceContribution(c.key,input.sourceId,c.fields)&&c.key!=='rocksuite:'+input.sourceId+':'+id).map(c=>({key:c.key,revision:c.revision}));
  const retained=new Set<string>();
  // An existing climb or independent human/source record keeps its ancestry.
  for(const s of input.snapshot.records)if(s.record.stage!=='ARCHIVED'&&(isClimb(s.record.kind)||s.independent)){
    let current:ClimbingRecord|undefined=s.record;const seen=new Set<string>();
    while(current&&!seen.has(current.id)){seen.add(current.id);retained.add(current.id);current=current.parentId?accepted.get(current.parentId)?.record:undefined;}
    for(const id of [s.record.climb?.rockId,s.record.climb?.routeId])if(id)retained.add(id);
  }
  const legacy=input.snapshot.records.filter(s=>!retained.has(s.record.id)&&['REGION','AREA','SECTOR','BOULDER','CLIFF'].includes(s.record.kind))
    .flatMap(s=>s.contributions.filter(c=>!c.withdrawn&&!c.key.startsWith('rocksuite:')&&isClimbSourceContribution(c.key,input.sourceId,c.fields))
      .map(c=>({id:s.record.id,key:c.key,revision:c.revision}))).slice(0,256);
  const out:Candidate[]=[];
  for(const [subjectId,kind] of kinds){
    if(!isClimb(kind))continue;
    if(onlySubjectId&&subjectFor(onlySubjectId)!==subjectId)continue;
    try{
    const errors:string[]=[],findings:RockLabelFinding[]=[],own=groups.get(subjectId)!;
    if(!own.some(r=>r.fact.operation==='upsert'))continue;
    const dependencies:string[]=[subjectId],chain:string[]=[];let parent=source.get(subjectId)?.parentId??null;
    while(parent){
      if(dependencies.includes(parent)){errors.push('source_parent_cycle');break;}
      dependencies.push(parent);chain.push(parent);
      if(!source.has(parent)){errors.push('source_parent_unresolved');break;}
      parent=source.get(parent)!.parentId;
    }
    for(const subject of dependencies){
      if(assertedParents.get(subject)&&!source.get(subject)?.parentId)errors.push('source_parent_conflict:'+subject);
    }
    const at=(type:string)=>chain.find(id=>kinds.get(id)===type)??null;
    const sector=at('SECTOR'),area=at('AREA'),region=at('REGION');
    const rock=chain.find(id=>['BOULDER','CLIFF'].includes(kinds.get(id)??''))??null,route=kind==='PITCH'?at('ROUTE'):null;
    // Every delivered climb is on an established boulder or cliff (user, 2026-11-18:
    // no "rock unknown" placeholder). Without one the climb waits for the native
    // rock recovery the producer schedules for this blocker.
    if(!rock)errors.push('physical_rock_unresolved');

    const evidenceSubjects=[...new Set(dependencies.flatMap(id=>(groups.get(id)??[]).map(r=>r.fact.sourceSubjectId)))];
    // An outline-assigned reading's identity question is settled by the verified outline; only its
    // reviewed facts are used, and its media must still be ready.
    for(const id of evidenceSubjects){if(!settled.has(id)&&!outlineSourced(id))errors.push('unfinished_subject:'+id);
      if(input.pendingMediaSubjects.includes(id))errors.push('unfinished_media:'+id);}
    const collected=[...new Set([subjectId,...[sector,area,region,rock].filter((id):id is string=>Boolean(id))])];
    const records:Candidate['records']=collected.map(subject=>{
      const recordKind=kinds.get(subject)!,id=canonical(subject),rows=groups.get(subject)!;
      const parentSubject=subject===subjectId?(rock??sector??area??region):recordKind==='SECTOR'?area??region:recordKind==='AREA'?region:recordKind==='REGION'?null:sector??area??region;
      const claim=sourceRecordContribution({key:'rocksuite:'+input.sourceId+':'+id,sourceId:input.sourceId,subjectId:subject,
        kind:recordKind,parentId:parentSubject?canonical(parentSubject):null,rows,established:true,
        // A rock made a cliff by the rule keeps only what applies to a cliff (a boulder's characteristics are refused).
        dropInapplicableCharacteristics:cliffs.has(subject),
        isPlaceName,
        resolveRelatedProblem:reference=>{
          const target=accepted.get(canonical(subjectFor(reference)))?.record;
          if(recordKind!=='PROBLEM'||!parentSubject||!target||target.id===id||target.kind!=='PROBLEM'||target.stage==='ARCHIVED')return undefined;
          return (target.climb?.rockId??target.parentId)===canonical(parentSubject)?target.id:undefined;
        }});
      const fields=claim.fields;
      const identitySubjects=[...new Set(rows.filter(r=>!placeEvidence.has(r.fact.revisionId)&&!accessRows.has(r.fact.revisionId))
        .map(r=>r.fact.sourceSubjectId))];
      const evidence=[...new Set(rows.filter(r=>placeEvidence.has(r.fact.revisionId)).map(r=>r.fact.sourceSubjectId))].filter(s=>!identitySubjects.includes(s));
      const sourceSubjects=[...identitySubjects,...evidence];
      fields.sources=sourceSubjects.map(subjectId=>({sourceId:input.sourceId,subjectId,...input.sourceLabel}));
      // The outline states its places' guide maps; an earlier reading's map assignment is not repeated.
      fields.media=[...new Map(input.photos.filter(p=>identitySubjects.includes(p.subjectId)||evidence.includes(p.subjectId)&&p.media.kind!=='SOURCE_MAP')
        .map(p=>[p.media.id,p.media])).values()];
      if(identitySubjects.some(id=>input.pendingMediaSubjects.includes(id))&&!fields.media.some(m=>m.kind==='SOURCE_MAP')){
        fields.media.push(...accepted.get(id)?.record.media.filter(m=>m.kind==='SOURCE_MAP'&&m.source?.sourceId===input.sourceId)??[]);
      }
      // A guide map the owner's catalog already provides on this record goes as the catalog's own media (Altos Picos,
      // 2026-11-21: the adopted AREA abc1837b holds map adfa16c3 page 5 as provider media 49f143fa; our copy d6c44b29
      // made the merged map name page 5 twice). Same map, page, role and document: the provider's object, so the
      // owner keeps one. Another page or document of a map the provider holds cannot share its map: the climb waits.
      type Media=(typeof fields.media)[number];
      const provided=(accepted.get(id)?.providerMedia??[]).flatMap(snapshot=>snapshot.media as Media[]).filter(m=>m.source?.mapId);
      if(provided.length){
        const page=(m:Media)=>[m.source?.mapId,m.source?.page,m.source?.role,m.source?.sourceDocumentId].join('|');
        const byPage=new Map(provided.map(m=>[page(m),m]));
        const providedMaps=new Set(provided.map(m=>String(m.source?.mapId)));
        fields.media=[...new Map(fields.media.map(m=>{
          if(m.kind!=='SOURCE_MAP'||!m.source?.mapId||!providedMaps.has(String(m.source.mapId)))return m;
          const same=byPage.get(page(m));
          if(same)return same;
          errors.push('guide_map_provider_conflict:'+id+':'+m.source.mapId);
          return m;
        }).map(m=>[m.id,m])).values()];
      }
      if(['SECTOR','AREA','REGION','BOULDER','CLIFF'].includes(recordKind))fields.grouping={membership:'EXPLICIT',nameComponents:[]};
      if(['BOULDER','CLIFF'].includes(recordKind)){
        // A located physical rock can be explicitly unnamed in its source.
        // The resolver's display fallback must not become a published name.
        if(rows.some(r=>r.fact.operation==='upsert'&&r.fact.field==='source_name'&&r.fact.value===null)&&!sourceClimbName(rows))
          fields.name='';
        fields.printedLabel=rockLabel(subject,id,fields.name,findings);
        const hint=sourceLocationHint([subject,...chain.slice(chain.indexOf(subject)+1)].map(id=>({kind:kinds.get(id)??'',rows:groups.get(id)??[]})));
        fields.rock={schemaVersion:1,...(hint?{locationHint:hint}:{})};
        if(hint)claim.claimIds=[...new Set([...claim.claimIds,...hint.evidenceIds])];
      }
      return {id,fields,aliases:identitySubjects.flatMap(id=>['climbing_ingest:'+input.sourceId+':'+id,input.sourceId+':'+id]),evidenceIds:claim.claimIds,replaces:replacements(id)};
    });
    const climb=records[0]!,rockRecord=rock?records.find(r=>r.id===canonical(rock)):undefined;

    climb.fields.name=sourceClimbName(own);
    // The rock's position is a supported location for a climb on that rock.
    if(!climb.fields.spatial.point&&rockRecord?.fields.spatial.point&&rockRecord.fields.spatial.precision!=='UNKNOWN')
      climb.fields.spatial={...rockRecord.fields.spatial,footprint:null};
    const ownSubjects=new Set(own.map(r=>r.fact.sourceSubjectId)),rockSubjects=new Set((rock?groups.get(rock):[])?.map(r=>r.fact.sourceSubjectId));
    // The rock's photographs, and the guide's drawing of the rock (a TOPO original that is final: ORIGINAL + READY), are
    // its climbs' too: one drawing per boulder with numbered problems is the common case (032a79, 2026-11-20). A
    // photograph's original still awaiting its cleaned version (PENDING) is not copied.
    const illustration=(m:typeof input.photos[number]['media'])=>m.kind==='TOPO'&&m.imageView?.role==='ORIGINAL'&&m.imageView?.processing==='READY';
    const selected=input.photos.filter(p=>ownSubjects.has(p.subjectId)||rockSubjects.has(p.subjectId)&&(p.media.kind==='PHOTO'||illustration(p.media)));
    const photoFacts=new Map(own.filter(r=>r.fact.field==='source_documentary_photo').map(r=>[r.fact.revisionId,r.fact]));
    const drawnAssets=new Set(selected.filter(p=>!p.media.documentaryPhoto).flatMap(({media:m,drawing})=>
      [m.id,m.assetId,m.sha256,m.imageView?.originalSha256,m.preparation?.originalSha256,drawing?.photoId,drawing?.photoSha256]));
    const photos=selected.filter(({media,drawing,subjectId})=>{
      const proof=media.documentaryPhoto;
      if(!proof)return true;
      const fact=photoFacts.get(proof.evidenceId),value=fact?.value;
      return !drawing&&ownSubjects.has(subjectId)&&proof.sourceId===input.sourceId&&proof.sourceSubjectId===subjectId&&
        Boolean(fact&&fact.operation==='upsert'&&!fact.uncertain&&fact.sourceSubjectId===subjectId&&
          fact.sourceVersionId===proof.sourceDocumentId&&fact.citation.sourceDocumentId===proof.sourceDocumentId&&
          fact.citation.evidenceSha256===proof.evidenceSha256&&value&&typeof value==='object'&&'assetId' in value&&
          value.assetId===media.assetId&&'assetSha256' in value&&value.assetSha256===media.sha256&&
          'attribution' in value&&value.attribution===media.attribution)&&
        ![media.id,media.assetId,media.sha256,proof.originalSha256].some(x=>drawnAssets.has(x));
    }).map(p=>ownSubjects.has(p.subjectId)?p:{...p,drawing:null});
    climb.fields.media=[...new Map(photos.map(p=>[p.media.id,p.media])).values()];
    climb.fields.climb={schemaVersion:1,ownership:rock?'ROCK':'SECTOR',sectorId:sector?canonical(sector):null,areaId:area?canonical(area):null,regionId:region?canonical(region):null,
      rockId:rock?canonical(rock):null,routeId:route?canonical(route):null,omissions:[],drawings:photos.flatMap(p=>p.drawing?[p.drawing]:[])};
    const locationHint=sourceLocationHint([subjectId,...chain].map(id=>({kind:kinds.get(id)??'',rows:groups.get(id)??[]})));
    if(locationHint){climb.fields.climb.locationHint=locationHint;climb.evidenceIds=[...new Set([...climb.evidenceIds,...locationHint.evidenceIds])];}
    // Pitches remain individually identified. Their existing route is an association, not another generation.
    if(kind==='PITCH'&&!route){
      // A pitch whose reading reaches no route waits for one, never fails assembly: the core requires a separately
      // described pitch's owning route. Cabo, 2026-11-20: 10 pitches failed on every backoff retry while their route
      // readings sat outside the adopted guide outline (the outline follow-up places them), woken by that change.
      out.push({subjectId,id:climb.id,records:[],dependencies:evidenceSubjects,missing:[],retireLegacyContext:[],
        errors:[...new Set([...errors,'owning_route_unresolved'])],...(findings.length?{findings}:{}),
        dependencySha256:sha({route:null,chain,evidence:evidenceSubjects.map(id=>[id,groups.get(id)??[]])})});
      continue;
    }
    // The owner may hold the route's identity as something else (an older import of that reading). The core would then
    // throw as it does for a missing route; the pitch waits instead, woken when its route is delivered as a route.
    const heldRoute=route?accepted.get(canonical(route)):undefined;
    if(route&&heldRoute&&heldRoute.record.stage!=='ARCHIVED'&&heldRoute.record.kind!=='ROUTE'){
      out.push({subjectId,id:climb.id,records:[],dependencies:evidenceSubjects,missing:[],retireLegacyContext:[],
        errors:[...new Set([...errors,'owning_route_unresolved'])],...(findings.length?{findings}:{}),
        dependencySha256:sha({route:canonical(route),held:heldRoute.record.kind,evidence:evidenceSubjects.map(id=>[id,groups.get(id)??[]])})});
      continue;
    }
    if(route&&!input.snapshot.records.some(s=>s.record.id===canonical(route)&&s.record.stage!=='ARCHIVED')){
      // Until the route is imported (again) the pitch waits for it, woken by the route's delivery. Completing its
      // hierarchy on a parent the owner does not hold only threw, which turned the wait into a failure (Cabo,
      // 2026-11-19: pitches of routes withdrawn or never delivered).
      out.push({subjectId,id:climb.id,records:[],dependencies:evidenceSubjects,missing:[],retireLegacyContext:[],
        errors:[...new Set([...errors,'owning_route_not_imported'])],...(findings.length?{findings}:{}),
        dependencySha256:sha({route:canonical(route),evidence:evidenceSubjects.map(id=>[id,groups.get(id)??[]])})});
      continue;
    }
    if(kind==='ROUTE'&&climb.fields.route){
      const sequence=value(subjectId,'pitch_sequence');
      const ordered=sequence?SourcePitchSequenceSchema.parse(sequence):null;
      const count=Number(value(subjectId,'pitch_count'));
      const pitches=ordered?.pitchSourceSubjectIds??[...kinds].filter(([s,k])=>k==='PITCH'&&source.get(s)?.parentId===subjectId)
        .map(([s])=>({id:s,order:Number(value(s,'pitch_order'))})).filter(p=>Number.isInteger(p.order)&&p.order>0)
        .sort((a,b)=>a.order-b.order).map(p=>p.id);
      const retained=pitches.filter(s=>available(s,'PITCH'));
      const emptyComplete=count===1||!count&&!sourceStatesMultipitch(climb.fields.information);
      climb.fields.route={...climb.fields.route,pitchIds:retained.map(canonical),
        pitchSequenceComplete:pitches.length===0?(ordered?.sequenceComplete??emptyComplete):retained.length===pitches.length&&(ordered?.sequenceComplete??count===pitches.length),
        statedPitchCount:ordered?.statedPitchCount??(Number.isInteger(count)&&count>0&&count<=100?count:null)};
    }
    if(kind==='PROBLEM'&&value(subjectId,VARIANT_OF_FIELD)){
      const main=VariantOfClaimSchema.parse(value(subjectId,VARIANT_OF_FIELD)).mainSourceSubjectId;
      if(!available(main,'PROBLEM'))errors.push('variant_identity_pending');
      else climb.fields.variantOfId=canonical(main);
    }
    const hierarchy=new Map<string,RecordState>(input.snapshot.boundaryRecords.map(record=>[record.id,{record,createdByHuman:false,contributions:[],corrections:{}}]));
    // A described pitch may reference an accepted route. Bring in that route
    // and its physical ancestry for validation without asserting them again.
    if(route){
      const pending=[canonical(route)],seen=new Set<string>();
      while(pending.length){
        const id=pending.pop()!;
        if(seen.has(id))continue;
        seen.add(id);
        const state=accepted.get(id);
        if(!state||state.record.stage==='ARCHIVED')continue;
        hierarchy.set(id,state);
        for(const target of [state.record.parentId,state.record.climb?.rockId,state.record.climb?.sectorId])if(target)pending.push(target);
      }
    }
    const existingContext=new Set(hierarchy.keys());
    for(const r of records){
      const previous=hierarchy.get(r.id)?.record;
      const parent=previous?.parentId?hierarchy.get(previous.parentId)?.record:undefined;
      // A sector-only source still has the area the shared hierarchy assigned on its first delivery.
      // Discarding that edge makes the same deterministic area appear to belong to two branches.
      if(!r.fields.parentId && previous?.kind===r.fields.kind && parent?.generated &&
          parent.grouping?.membership==='AUTOMATIC' && parent.stage!=='ARCHIVED' &&
          !r.fields.sources.some(s=>assertedParents.get(subjectFor(s.subjectId))))
        r.fields.parentId=parent.id;
      hierarchy.set(r.id,{record:ClimbingRecordSchema.parse({...r.fields,id:r.id,revision:1}),
        createdByHuman:false,contributions:[],corrections:{}});
    }
    for(const [id,state] of completePhysicalHierarchy(hierarchy,(kind,parts)=>identity(input.sourceId+':'+kind+':'+parts.join(':')))){
      hierarchy.set(id,state);
      const {id:_,revision:__,ratings:___,sourceResolution:_resolution,...fields}=state.record;
      const existing=records.find(r=>r.id===id);
      if(existing)existing.fields=fields;
      else if(!existingContext.has(id)&&['SECTOR','AREA','REGION'].includes(fields.kind))records.push({id,fields:{...fields,sources:climb.fields.sources},aliases:[],evidenceIds:climb.evidenceIds,replaces:replacements(id)});
    }
    const ancestors=new Set<string>();
    let ancestorId=climb.fields.parentId;
    while(ancestorId&&!ancestors.has(ancestorId)){
      ancestors.add(ancestorId);
      const ancestor=hierarchy.get(ancestorId)?.record;
      if(!ancestor)throw Error('automatic_context_unavailable');
      if(!records.some(value=>value.id===ancestor.id)){
        const reference=sourceContextReference(ancestor);
        // References identify an owner revision. Owner review, verification and votes cannot be sent as source fields.
        const {review,verification,ratings,discoveryOrigins,...fields}=reference.fields;
        records.push({...reference,fields});
      }
      ancestorId=ancestor.parentId;
    }
    // Only this climb's closure may be delivered, even if other old context
    // also needs completion during a historical snapshot's validation.
    for(let i=records.length-1;i>0;i--)if(['SECTOR','AREA','REGION'].includes(records[i]!.fields.kind)&&!ancestors.has(records[i]!.id))records.splice(i,1);
    const heldApproaches:{name:string;evidenceIds:string[];reason:string}[]=[];
    if(sector){
      // The shared hierarchy may have supplied the area and region when the source named only a sector.
      const branch=climb.fields.climb!;
      const access=sourceAccessContributions({key:'climbing_ingest:'+input.sourceId+':'+sector,sourceId:input.sourceId,subjectId:sector,
        sectorId:canonical(sector),parentId:branch.areaId??branch.regionId,visibility:'PUBLIC',rows:groups.get(sector)!,
        sectorFootprint:records.find(r=>r.id===canonical(sector))?.fields.spatial.footprint??null,
        sectorPoint:(()=>{const spatial=records.find(r=>r.id===canonical(sector))?.fields.spatial;
          return spatial&&!spatial.footprint&&spatial.point&&(spatial.precision==='PRECISE'||spatial.precision==='APPROXIMATE')
            ?spatial.point.coordinates as ApproachCoordinate:null;})(),
        sectorRocks:(input.sectorRocks?.[sector]??[]) as ApproachCoordinate[],
        priorParking:id=>{const state=accepted.get(id);const point=state?.corrections.spatial?.point;
          const retained=state?.record;return point?{point:point.coordinates,estimated:false,corrected:true}:retained?.spatial.point?{point:retained.spatial.point.coordinates,estimated:Boolean(retained.parkingEstimate)}:undefined;},
        identity:key=>aliases.get(key)??identity(key),parkings:new Map(),known:key=>aliases.get(key),held:heldApproaches,
        ownerParkings:[...accepted.values()].filter(s=>s.record.kind==='PARKING'&&s.record.stage!=='ARCHIVED'&&
          (s.record.sources.some(x=>x.sourceId===input.sourceId)||s.contributions.some(c=>!c.withdrawn&&isClimbSourceContribution(c.key,input.sourceId,c.fields))))
          .map(s=>({id:s.record.id,name:s.record.name,point:(s.record.spatial.point?.coordinates??null) as ApproachCoordinate|null})),
        sectorName:records.find(r=>r.id===canonical(sector))?.fields.name??null});
      for(const a of access){
        const fields=a.contribution.fields,prior=accepted.get(a.id)?.record;
        if(fields.kind==='PARKING'&&prior?.kind==='PARKING'&&prior.stage!=='ARCHIVED'){
          // One identified source parking can serve several already imported
          // sectors. Do not create another copy with each neighbouring climb.
          fields.sectorIds=[...new Set([...fields.sectorIds,...prior.sectorIds.filter(id=>{
            const sector=accepted.get(id)?.record;return sector?.kind==='SECTOR'&&sector.stage!=='ARCHIVED';})])].sort();
          if(prior.parentId!==fields.parentId)fields.parentId=branch.regionId??fields.parentId;
        }
        records.push({id:a.id,fields,aliases:a.aliases,evidenceIds:a.contribution.claimIds,replaces:replacements(a.id)});
      }
    }
    // Human edits are authoritative. Hold an incompatible source arrangement here,
    // before the queue, so the receiver is never used to discover or repair it.
    for(const r of records){const correction=accepted.get(r.id)?.corrections;
      if(correction&&['parentId','kind','climb'].some(key=>Object.hasOwn(correction,key)&&canonicalValue(correction[key as keyof RecordFields])!==canonicalValue(r.fields[key as keyof RecordFields])))
        errors.push('human_relationship_conflict:'+r.id);
    }
    const record=ClimbingRecordSchema.parse({...climb.fields,id:climb.id,revision:1});

    const missing=missingClimbElements(record);
    // Rules 5: every delivered climb needs source-supported whereabouts (the owner refuses it otherwise).
    // Native recovery looks for them; a missing name or position stays a verified gap.
    if(!hasClimbLocation(record))errors.push('climb_location_not_established');
    const access=accessPreparation(records,climb.fields.climb!.sectorId!);
    const dependencySha256=sha({records,access,dependencies:evidenceSubjects.map(id=>({id,ready:settled.has(id),revisions:input.rows.filter(r=>r.fact.sourceSubjectId===id).map(r=>r.fact.revisionId)})),photos,retireLegacyContext:legacy.filter(r=>!records.some(record=>record.id===r.id))});
    const outlineSubjects=evidenceSubjects.filter(outlineSourced).sort();
    out.push({subjectId,id:climb.id,records,...(access?{access}:{}),dependencies:evidenceSubjects,missing,errors:[...new Set(errors)],
      ...(findings.length?{findings}:{}),dependencySha256,
      retireLegacyContext:legacy.filter(r=>!records.some(record=>record.id===r.id)),...(outlineSubjects.length?{outlineSubjects}:{}),
      ...(heldApproaches.length?{heldApproaches}:{})});
    }catch(error){out.push({subjectId,id:canonical(subjectId),records:[],dependencies:[subjectId],missing:[],retireLegacyContext:[],
      errors:['assembly_failed:'+(error instanceof Error?error.message:'invalid evidence').slice(0,200)],dependencySha256:sha(groups.get(subjectId))});}
  }
  return out;
}

/** A caller supplies only this climb's connected source evidence. The source
 * inventory is discovery input, never an instruction to assemble its siblings. */
export function assembleClimb(raw:AssemblyInput&{climbSubjectId:string}):Candidate{
  const {climbSubjectId,...input}=raw;
  z.string().uuid().parse(climbSubjectId);
  const candidates=assemble(input,climbSubjectId);
  if(candidates.length!==1)throw Error('climb_definition_pending');
  return candidates[0]!;
}

/** The same shared validator is run before sealing, enqueueing and every send. */
export function validate(raw:unknown){return validateCurrentClimbDelivery(raw);}
export function validateReceipt(raw:unknown){return RockSuiteClimbReceiptSchema.parse(raw);}

/** A source withdrawal reuses the accepted revision and permanent alias map. */
export function withdrawalBase(input:{payload:unknown;snapshot:Snapshot}){
  const payload=RockSuiteClimbDeliverySchema.parse(input.payload),aliases=new Map(input.snapshot.aliases);
  const records=payload.records.map(r=>{
    let state:RecordState={record:{...r.fields,id:r.id,revision:r.revision},createdByHuman:false,contributions:[],corrections:{}};
    for(const [from,to] of aliases)if(from!==to)state=replaceRecordReferences(state,from,to);
    // Discovery provenance belongs to the owner, including during withdrawals.
    const id=aliases.get(r.id)??r.id,{revision:_revision,id:_id,discoveryOrigins:_origins,...fields}=state.record;
    const current=input.snapshot.records.find(s=>s.record.id===id);
    const prior=current?.contributions.find(c=>c.key==='rocksuite:'+payload.sourceId+':'+id);
    // A context reference asserts nothing of its own, so it replaces nothing (rules 5 refuses it otherwise).
    return {...r,id,fields,revision:Math.max(r.revision,prior?.revision??0),
      replaces:r.referenceRevision!==undefined?[]:(current?.contributions??[]).filter(c=>!c.withdrawn&&isClimbSourceContribution(c.key,payload.sourceId,c.fields)&&c.key!=='rocksuite:'+payload.sourceId+':'+id)
        .map(c=>({key:c.key,revision:c.revision}))};
  });
  return {...payload,climbId:aliases.get(payload.climbId)??payload.climbId,records:[...new Map(records.map(r=>[r.id,r])).values()],retireLegacyContext:[]};
}

export function validateGraph(input:{payload:unknown;snapshot:Snapshot}){
  input={...input,snapshot:SnapshotSchema.parse(input.snapshot)};
  const payload=validate(input.payload),states=new Map(input.snapshot.records.map(s=>[s.record.id,s] as [string,RecordState]));
  /** Records whose state this delivery changes; everything else is the owner's current, already checked state. */
  const applied=new Set<string>();
  for(const record of payload.records){
    if(payload.operation==='WITHDRAW'&&record.id!==payload.climbId)continue;
    if(record.referenceRevision!==undefined){const current=input.snapshot.boundaryRecords.find(r=>r.id===record.id);
      if(!current||current.revision!==record.referenceRevision||current.kind!==record.fields.kind||current.parentId!==record.fields.parentId)throw Error('source_context_changed');
      states.set(record.id,{record:{...record.fields,id:record.id,revision:record.referenceRevision},createdByHuman:false,contributions:[],corrections:{}});continue;}
    let before=states.get(record.id);
    for(const replacement of record.replaces){const old=before?.contributions.find(c=>c.key===replacement.key);
      if(!old||!isClimbSourceContribution(old.key,payload.sourceId,old.fields)||old.revision!==replacement.revision&&!old.withdrawn)throw Error('source_context_changed');
      if(before&&!old.withdrawn)before={...before,contributions:before.contributions.map(c=>c.key===old.key?{...c,revision:c.revision+1,withdrawn:true}:c)};
    }
    const claim={key:'rocksuite:'+payload.sourceId+':'+record.id,revision:record.revision,withdrawn:payload.operation==='WITHDRAW',fields:record.fields,claimIds:record.evidenceIds,
      ...(record.publicationDate!==undefined?{publicationDate:record.publicationDate}:{}),...(record.assertedFields?{assertedFields:record.assertedFields}:{})};
    const old=before?.contributions.find(c=>c.key===claim.key);
    if(old&&old.revision>claim.revision){
      if(canonicalValue(old.fields)!==canonicalValue(claim.fields)||old.withdrawn!==claim.withdrawn)throw Error('source_context_changed');
      continue;
    }
    let next=before?contribute(before,claim):newSourceRecord(record.id,claim);
    // As the owner does: PENDING_COMPLETION holds the climb, any other outcome clears a hold.
    if(record.id===payload.climbId)next=withCompletionHold(next,payload.operation==='WITHDRAW'&&payload.withdrawal?.kind==='PENDING_COMPLETION'?
      {requestId:payload.withdrawal.requestId}:undefined);
    states.set(record.id,next);applied.add(record.id);
  }
  const shared=new Set(input.snapshot.heads.filter(h=>h.climb_id!==payload.climbId&&h.operation==='UPSERT').flatMap(h=>h.context_ids));
  const released=payload.releaseContextIds.filter(id=>!shared.has(id));
  const protectedIds=protectedClimbContext(states,payload.sourceId,released);
  const retire=[...payload.retireLegacyContext,...released.filter(id=>!protectedIds.has(id)).flatMap(id=>{
    const claim=states.get(id)?.contributions.find(c=>c.key==='rocksuite:'+payload.sourceId+':'+id&&!c.withdrawn);
    return claim?[{id,key:claim.key,revision:claim.revision}]:[];
  })];
  for(const r of retire){const before=states.get(r.id),old=before?.contributions.find(c=>c.key===r.key);
    if(!before||!old||!isClimbSourceContribution(old.key,payload.sourceId,old.fields)||old.revision!==r.revision&&!old.withdrawn)throw Error('source_context_changed');
    if(!old.withdrawn)states.set(r.id,contribute(before,{...old,revision:old.revision+1,withdrawn:true}));applied.add(r.id);
  }
  // The owner's snapshot leaves out ARCHIVED climbs, which photos of unchanged context still name: a withdrawn climb
  // stays an ARCHIVED record there, under its rock. Stand in for each one as the owner holds it, so this check covers
  // what the delivery changes; the owner checks its full graph at intake. A delivery's own records are checked in full.
  const graph=[...states.values()].map(s=>s.record),present=new Set(graph.map(r=>r.id));
  // Boundary records are owner records too. A record can now resolve onto one: a withdrawn climb falls back to the
  // owner's derived parent, a canonical sector outside this source. Refer to it, and to its parents, as the owner does.
  const boundary=new Map((input.snapshot.boundaryRecords??[]).map(r=>[r.id,r]));
  for(let i=0;i<graph.length;i++){const r=graph[i]!;
    for(const id of [r.parentId,r.climb?.sectorId,r.climb?.rockId]){
      const owner=id&&!present.has(id)?boundary.get(id):undefined;
      if(owner){present.add(owner.id);graph.push(owner as ClimbingRecord);}
    }
  }
  for(const r of [...graph]){
    if(applied.has(r.id))continue;
    for(const m of r.media){
      const named:[string,'PROBLEM'|'ROUTE'|'PITCH'][]=[...m.problemIds.map(id=>[id,'PROBLEM'] as [string,'PROBLEM']),
        ...(m.presentation?.schemaVersion===2?m.presentation.routes.map(route=>[route.climb.id,route.climb.kind] as [string,'PROBLEM'|'ROUTE'|'PITCH']):[])];
      for(const [id,kind] of new Map(named)){ // a typed topo route's kind wins over the plain reference
        if(present.has(id))continue;
        present.add(id);
        graph.push({...emptySourceFields(kind,'Archived climb'),id,revision:1,stage:'ARCHIVED',
          parentId:PARENT_KINDS[kind].includes(r.kind)?r.id:null});
      }
    }
  }
  // A held climb (PENDING_COMPLETION) keeps the owner's references, including the derived parent the snapshot may no
  // longer carry. As an ARCHIVED record only their existence is checked, so stand in for those the snapshot leaves out
  // (a top-level archived region: its kind is not part of that check and it raises no rule of its own).
  const held=payload.operation==='WITHDRAW'?graph.find(r=>r.id===payload.climbId&&r.stage==='ARCHIVED'):undefined;
  if(held)for(const id of [held.parentId,held.sectorId,held.parkingId,...held.sectorIds,...held.segmentIds,...(held.route?.pitchIds??[])]){
    if(!id||present.has(id))continue;
    present.add(id);
    graph.push({...emptySourceFields('REGION','Historical context'),id,revision:1,stage:'ARCHIVED'});
  }
  assertClimbingGraph(graph);
  if(payload.operation==='UPSERT')assertImportedBoundaries([...new Map([
    ...(input.snapshot.boundaryRecords??[]).map(r=>[r.id,r] as const),
    ...[...states.values()].map(s=>[s.record.id,s.record] as const),
  ]).values()],new Set(payload.records.map(r=>r.id)));
  return payload;
}
