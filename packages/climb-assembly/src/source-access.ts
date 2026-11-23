import {ApproachClaimSchema,ServedByParkingClaimSchema,type ParkingClaimSchema} from '@batestinha/rockexplorer/climbing/source-claims';
import type {Visibility} from '@batestinha/rockexplorer/climbing/model';
import type {Contribution,RecordState} from '@batestinha/rockexplorer/climbing/record-state';
import {DEFAULT_APPROACH_SNAP_RADIUS_METRES,approachMetres,joinApproachCoordinates,type ApproachCoordinate} from '@batestinha/rockexplorer/climbing/approach-network';
import type {z} from 'zod';
import {emptySourceFields,type CurrentSourceFact} from './source-record.js';
import {canonicalHash} from './canonical-hash.js';
import {snapLineToSegments,type SnapCandidate} from '@batestinha/rockexplorer/climbing/approach-snap';
import {estimatedEntry,guideSection} from '@batestinha/rockexplorer/climbing/guide-access';
import type {ApproachSection} from '@batestinha/rockexplorer/climbing/approach-network';
import {approachSectorArrival,clipLineAtArrival,type SectorPolygon} from '@batestinha/rockexplorer/map/approach-clip';
import {planLegNetwork,namesSectorAccess,type LegPlan} from './leg-network.js';
type ImportApproachRouter={route(line:ApproachCoordinate[],radius:number,ends:{start:boolean;end:boolean}):ApproachSection[]|undefined};

export type ReusableSegment=SnapCandidate&{visibility:Visibility};
/** The trails an imported approach may follow: active authored path segments.
 * Segments that a source import made are never followed by another import, so
 * replays converge: two imports can never each adopt the other's copy while
 * withdrawing their own. Editors may share imported segments explicitly. */
export function reusablePathSegments(states:ReadonlyMap<string,RecordState>):ReusableSegment[]{
  const result:ReusableSegment[]=[];
  for(const state of states.values()){const r=state.record;
    // Nor are the owner's own generated segments (an approach's end on its sector border): following one would
    // re-plan the imported approach onto it and leave its stored terminal stale (2026-11-10).
    if(r.kind!=='PATH_SEGMENT'||r.stage==='ARCHIVED'||!r.line||state.contributions.length||state.generatedByOwner)continue;
    result.push({id:r.id,coordinates:r.line.coordinates,visibility:r.visibility});
  }
  return result.sort((a,b)=>a.id.localeCompare(b.id));
}

/** Access is stated about a sector. Each complete approach keeps that one
 * owner, and each source observation retains its own identity. Approaches and
 * parking live beside the sector, under its area or region. An imported line
 * follows existing authored trails within the snap radius, as the editor's
 * Follow paths flow does, and only its trail-less stretches become new segments.
 * Those stretches are routed over the current OSM approach network with the
 * editor's own rules (`routeApproachLine`): vertices within the snap distance
 * of a mapped path become Follow sections bound to the network release, the
 * rest stays Free, exactly as a manually drawn segment is stored. Without a
 * network (unconfigured, unreachable, no coverage) a stretch stays a free line
 * and the next replay routes it.
 * Similar parking names or lines are not sufficient evidence to merge
 * independently stated objects; explicit editor links can share parking and
 * segments afterwards. */
/** Parkings already planned in this projection, by their source identity: one source's
 * parking stated for several sectors (served_by_parking on each, or an approach's parking)
 * is one PARKING serving all of them, as the editor models it (many-to-many). */
export type PlannedParkings=Map<string,{id:string;contribution:Contribution}>;
const plain=(text:string|null)=>(text??'').normalize('NFC').replace(/\s+/gu,' ').trim().toLocaleLowerCase('pt');
/** Written directions to a sector with no border: from the parking to the sector's own point, unless the parking is at it. */
export function pointEntry(start:ApproachCoordinate,point:ApproachCoordinate):ApproachCoordinate[]|undefined{
  return approachMetres(start,point)>SECTOR_POINT_REACHED_METRES?[start,point]:undefined;
}
/** A parking this close to the sector's point is at the sector: no walk to estimate. */
export const SECTOR_POINT_REACHED_METRES=20;
/** Written directions to a sector with neither border nor point of its own: from the parking to the nearest of the sector's
 * positioned rocks, where the walk arrives (train 20, E′: Pedra do Urso, Penoita, Gigante and Éden have only placed rocks,
 * 2026-11-22). The connector is estimated and routed like any other; nothing nearer than the reached radius is a walk. */
export function rockEntry(start:ApproachCoordinate,rocks:readonly ApproachCoordinate[]):ApproachCoordinate[]|undefined{
  const nearest=[...rocks].sort((a,b)=>approachMetres(start,a)-approachMetres(start,b)||a[0]-b[0]||a[1]-b[1])[0];
  return nearest?pointEntry(start,nearest):undefined;
}
/** Where written directions to a sector arrive: its border, else its own point, else its nearest positioned rock. */
export function sectorEntry(start:ApproachCoordinate,target:{footprint?:SectorPolygon|null;point?:ApproachCoordinate|null;
    rocks?:readonly ApproachCoordinate[]}):ApproachCoordinate[]|undefined{
  if(target.footprint)return estimatedEntry(start,target.footprint);
  if(target.point)return pointEntry(start,target.point);
  return target.rocks?.length?rockEntry(start,target.rocks):undefined;
}

/** A linked map's parking pin says where it is by this phrase: Rockingest's, not the guide's (engine linked_maps.WHERE).
 * It stays in the claim, part of a subject-less parking's identity, and is never shown as the parking's description
 * (sidecar-e7, 2026-11-22: Parking Pirolita read "on the map the guide links to" in a Portuguese interface). */
export const LINKED_MAP_WHERE='on the map the guide links to';
/** The same parking in one source: the same name, the same description of where it is and the same printed point. */
export const sourceParkingKey=(sourceId:string,claim:z.infer<typeof ParkingClaimSchema>)=>
  'source_access:'+canonicalHash(claim.sourceSubjectId?[sourceId,'parking-subject',claim.sourceSubjectId]:[sourceId,'parking',plain(claim.name),plain(claim.where),claim.point??null]);
/** The owner's duplicate-parking radius (services/climbing-api duplicate-containers, DUPLICATE_PARKING_METRES). */
export const SAME_PARKING_METRES=100;
/** The owner's place-name key: case, accents, spaces and punctuation never make a different place; a prime does. */
export const parkingNameKey=(name:string)=>
  name.normalize('NFD').replace(/\p{M}/gu,'').toLowerCase().replace(/[’′ʼ`´]/gu,"'").replace(/[^\p{L}\p{N}']/gu,'');
/** A live owner parking that holds this source: its id, name and point. */
export type OwnerParking={id:string;name:string;point:ApproachCoordinate|null};
/** The parking this claim names, when the source already has it: the same name within the owner's radius. One source states
 * one parking once (sidecar-e7's ruling for the user, 2026-11-21: Monte da Cruz minted "Place P" 8b635617 for the P2 pin its
 * page 19 prints, beside the live 650cfebe Dinossauros delivered for the same pin printed on page 3, and the owner refused
 * eight deliveries as duplicate_container_same_source). Planned in this projection first, then the owner's. */
export function sameParking<T extends {name:string;point:ApproachCoordinate|null}>(name:string,point:ApproachCoordinate|null|undefined,
  places:Iterable<T>):T|undefined{
  const key=parkingNameKey(name);if(!key||!point)return undefined;
  let best:T|undefined,distance=Infinity;
  for(const place of places){
    if(!place.point||parkingNameKey(place.name)!==key)continue;
    const d=approachMetres(point,place.point);
    if(d<=SAME_PARKING_METRES&&d<distance)[best,distance]=[place,d];
  }
  return best;
}
export function sourceAccessContributions(input:{key:string;sourceId:string;subjectId:string;sectorId:string;parentId:string|null;
  visibility:Visibility;rows:readonly CurrentSourceFact[];identity:(key:string)=>string;
  /** Source-supported border. The delivered approach ends at its first arrival;
   * the immutable Raw Fact retains the original line inside the sector. */
  sectorFootprint?:SectorPolygon|null;
  /** Without a border: the sector's own positioned point (PRECISE or APPROXIMATE, never a sketch-placed one). Written
   * directions are then estimated from their parking to it and routed like any connector (contract session, 2026-11-20). */
  sectorPoint?:ApproachCoordinate|null;
  /** Without a border or point: the positions of the sector's placed rocks (rockEntry). */
  sectorRocks?:readonly ApproachCoordinate[];
  priorParking?:(id:string)=>{point:ApproachCoordinate;estimated:boolean;corrected?:boolean}|undefined;
  segments?:readonly ReusableSegment[];snapRadiusMetres?:number;network?:ImportApproachRouter;
  /** Shared across the sectors of one projection; without it each statement keeps its own parking (older callers). */
  parkings?:PlannedParkings;known?:(key:string)=>string|undefined;
  /** The PARKING record of a parking place the source states, for a claim that names it by its source subject. */
  subjectParking?:(subjectId:string)=>string|undefined;
  /** The owner's live parkings that hold this source: a claim naming one of them (same name, within its radius) is it. */
  ownerParkings?:readonly OwnerParking[];
  /** Drawn legs no parking reaches: held, never delivered alone (leg-network). */
  held?:{name:string;evidenceIds:string[];reason:string}[];
  /** The sector's name: a leg named as its access is its own approach (leg-network). */
  sectorName?:string|null}){
  const result:{id:string;contribution:Contribution;aliases:string[]}[]=[];
  const candidates=input.segments??[];
  /** Approach statements already made in this call, by their exact content. */
  const statements=new Map<string,{contribution:Contribution}>();
  const radius=input.snapRadiusMetres??DEFAULT_APPROACH_SNAP_RADIUS_METRES;
  /** A new stretch routed over the OSM network the way the editor routes a drawing. Only a stretch
   * that actually follows a mapped path retains sections; the plain line is otherwise unchanged. */
  const routed=(line:ApproachCoordinate[],start:boolean,end:boolean)=>{
    const sections=input.network?.route(line,radius,{start,end});
    if(!sections||!sections.some(s=>s.mode==='FOLLOW'))return undefined;
    const coordinates=joinApproachCoordinates(sections.map(s=>s.coordinates));
    return coordinates.length<=65_536?{sections,coordinates}:undefined;
  };
  const sameStatement=(claim:z.infer<typeof ApproachClaimSchema>)=>canonicalHash([plain(claim.name??null),plain(claim.directions??null),
    claim.minutes??null,claim.metres??null,claim.lineOrigin??null,claim.line?.coordinates??null,claim.parking?[plain(claim.parking.name),
    plain(claim.parking.where??null),claim.parking.point??null,claim.parking.sourceSubjectId??null]:null,claim.steepnessStars??null,claim.safetyStars??null]);
  // The guide's drawn legs of this sector, read as one network (leg-network): once per statement.
  const legRows:{row:typeof input.rows[number];claim:z.infer<typeof ApproachClaimSchema>}[]=[];
  {const seen=new Set<string>();
    for(const row of input.rows){
      if(row.fact.operation!=='upsert'||row.fact.field!=='approach_route')continue;
      const claim=ApproachClaimSchema.parse(row.fact.value);
      if(!claim.line||claim.line.coordinates.length<2)continue;
      const same=sameStatement(claim);if(seen.has(same))continue;seen.add(same);legRows.push({row,claim});}}
  const footprint=input.sectorFootprint;
  const plan:LegPlan|undefined=planLegNetwork(legRows.map(l=>({coordinates:l.claim.line!.coordinates,parking:l.claim.parking?.point??null})),
    footprint?coordinates=>Boolean(approachSectorArrival(footprint,[...coordinates])):undefined,
    leg=>namesSectorAccess(legRows[leg]!.claim.name,input.sectorName));
  const legOf=new Map(legRows.map((l,i)=>[sameStatement(l.claim),i]));
  /** One PATH_SEGMENT per leg piece, made once and shared by every walk through it, under its own leg's statement. */
  const pieceSegments=new Map<string,string[]>();
  const pieceSegment=(index:number,coordinates?:ApproachCoordinate[],suffix=''):string[]=>{
    const piece=plan!.pieces[index]!,leg=legRows[piece.leg]!,legFact=leg.row.fact;
    const whole=Math.min(piece.from,piece.to)===0&&Math.max(piece.from,piece.to)===leg.claim.line!.coordinates.length-1;
    const role=(whole?'segment':`segment:piece:${Math.min(piece.from,piece.to)}-${Math.max(piece.from,piece.to)}`)+suffix;
    const known=pieceSegments.get(role+':'+legFact.observationId);if(known)return known;
    const line=coordinates??piece.coordinates;
    const chunks=line.length<=512?[line]:Array.from({length:Math.ceil((line.length-1)/511)},(_,i)=>line.slice(i*511,i*511+512));
    const basis={sourceId:input.sourceId,edition:legFact.citation.sourceDocumentId,recordedAt:leg.row.receivedAt,evidenceId:legFact.revisionId};
    const ids=chunks.map((chunk,i)=>{
      const chunkRole=i?`${role}:${i}`:role,alias='source_access:'+canonicalHash([input.key,legFact.observationId,chunkRole]),id=input.identity(alias);
      const segment={...emptySourceFields('PATH_SEGMENT',leg.claim.name??'Approach segment'),visibility:'PUBLIC' as const,
        stage:'DEVELOPMENT_ADVANCED' as const,sources:[{sourceId:input.sourceId,subjectId:input.subjectId}]};
      segment.line={type:'LineString',coordinates:chunk};
      segment.pathSections=[guideSection(chunk,input.identity(alias),basis)];
      result.push({id,contribution:{key:alias,revision:leg.row.sequence,withdrawn:false,fields:segment,claimIds:[legFact.revisionId]},aliases:[alias]});
      return id;
    });
    pieceSegments.set(role+':'+legFact.observationId,ids);
    return ids;
  };
  for(const {fact,sequence,receivedAt} of input.rows){
    if(fact.operation!=='upsert'||!['served_by_parking','approach_route'].includes(fact.field))continue;
    const key=(role:string)=>'source_access:'+canonicalHash([input.key,fact.observationId,role]);
    const fields=(kind:'PARKING'|'APPROACH'|'PATH_SEGMENT',name:string)=>({...emptySourceFields(kind,name),
      visibility:'PUBLIC' as const,stage:'DEVELOPMENT_ADVANCED' as const,sources:[{sourceId:input.sourceId,subjectId:input.subjectId}]});
    const put=(role:string,value:ReturnType<typeof fields>)=>{
      const alias=key(role),id=input.identity(alias);
      result.push({id,contribution:{key:alias,revision:sequence,withdrawn:false,fields:value,claimIds:[fact.revisionId]},aliases:[alias]});
      return id;
    };
    const parking=(claim:z.infer<typeof ParkingClaimSchema>,traceStart?:ApproachCoordinate)=>{
      // The source says which parking place this is: that one record serves this sector (the projection adds the sector).
      const subject=claim.sourceSubjectId?input.subjectParking?.(claim.sourceSubjectId):undefined;
      if(subject)return subject;
      const shared=input.parkings?sourceParkingKey(input.sourceId,claim):undefined;
      // The same parking another reading of this source names (another printed pin of it, another sector's statement): one.
      const planned=shared&&!input.parkings!.has(shared)?sameParking(claim.name,claim.point??null,[...input.parkings!.values()].map(p=>
        ({...p,name:p.contribution.fields.name,point:(p.contribution.fields.spatial.point?.coordinates??null) as ApproachCoordinate|null}))):undefined;
      if(planned)input.parkings!.set(shared!,{id:planned.id,contribution:planned.contribution});
      const held=shared?input.parkings!.get(shared):undefined;
      if(held){
        // Another sector of this source already stated this parking: it serves this sector too.
        const c=held.contribution;
        if(!c.fields.sectorIds.includes(input.sectorId))c.fields.sectorIds=[...c.fields.sectorIds,input.sectorId].sort();
        if(!c.claimIds.includes(fact.revisionId))c.claimIds=[...c.claimIds,fact.revisionId].sort();
        c.revision=Math.max(c.revision,sequence);
        if(!c.fields.spatial.point&&traceStart){c.fields.spatial.point={type:'Point',coordinates:traceStart};c.fields.spatial.precision='APPROXIMATE';
          c.fields.parkingEstimate={basis:'GUIDE_TRACE_START',evidenceIds:[fact.revisionId]};}
        return held.id;
      }
      const value=fields('PARKING',claim.name);value.description=claim.where===LINKED_MAP_WHERE?'':claim.where??'';value.sectorIds=[input.sectorId];value.parentId=input.parentId;
      value.spatial.point=claim.point?{type:'Point',coordinates:claim.point}:null;
      value.spatial.precision=claim.point?'APPROXIMATE':'UNKNOWN';
      value.spatial.evidenceIds=[fact.revisionId];
      const estimate=(fields:typeof value)=>{
        if(!fields.spatial.point&&traceStart){fields.spatial.point={type:'Point',coordinates:traceStart};fields.spatial.precision='APPROXIMATE';
          fields.parkingEstimate={basis:'GUIDE_TRACE_START',evidenceIds:[fact.revisionId]};}
      };
      estimate(value);
      if(!shared)return put('parking',value);
      // The record keeps the identity this sector's statement had before parkings were shared, so its history and corrections stay.
      const id=input.known?.(shared)??input.known?.(key('parking'))??sameParking(claim.name,claim.point??null,input.ownerParkings??[])?.id??
        input.identity(shared);
      const prior=input.priorParking?.(id);
      if(prior&&(prior.corrected||!value.spatial.point)){value.spatial.point={type:'Point',coordinates:prior.point};value.spatial.precision='APPROXIMATE';
        delete value.parkingEstimate;
        if(prior.estimated)value.parkingEstimate={basis:'NEARBY_ROAD',evidenceIds:[fact.revisionId]};}
      const contribution:Contribution={key:shared,revision:sequence,withdrawn:false,fields:value,claimIds:[fact.revisionId]};
      result.push({id,contribution,aliases:[shared]});input.parkings!.set(shared,{id,contribution});
      return id;
    };
    if(fact.field==='served_by_parking')parking(ServedByParkingClaimSchema.parse(fact.value).parking);
    else{
      const claim=ApproachClaimSchema.parse(fact.value);
      // The same statement read twice (on another page, or by another reading of the same place) is one
      // approach: the same name, directions, times, line, parking and ratings. Similar statements stay distinct.
      const same=sameStatement(claim);
      const stated=statements.get(same);
      if(stated){
        const c=stated.contribution;
        if(!c.claimIds.includes(fact.revisionId))c.claimIds=[...c.claimIds,fact.revisionId].sort();
        c.revision=Math.max(c.revision,sequence);
        continue;
      }
      const leg=plan&&claim.line?legOf.get(same):undefined,walk=leg!==undefined?plan!.routes.get(leg):undefined;
      if(walk&&'held' in walk){
        input.held?.push({name:claim.name??'Approach',evidenceIds:[fact.revisionId],reason:'drawn_leg_not_connected_to_a_parking'});
        continue;
      }
      // A leg every walk only passes through on its way on is a shared segment, not an approach of its own.
      if(walk&&'prefix' in walk)continue;
      const value=fields('APPROACH',claim.name??'Approach');
      value.parentId=input.parentId;value.sectorId=input.sectorId;value.description=claim.directions??'';
      value.sourceAccess={minutes:claim.minutes,metres:claim.metres,lineOrigin:claim.lineOrigin,...(claim.line?{originalLine:claim.line.coordinates}:{})};
      // A walk through the network starts at its first leg's parking.
      const rootClaim=walk&&'pieces' in walk?legRows[walk.root]!.claim:claim;
      value.parkingId=rootClaim.parking?parking(rootClaim.parking,rootClaim.line?.coordinates[0]):null;
      const basis={sourceId:input.sourceId,edition:fact.citation.sourceDocumentId,recordedAt:receivedAt,evidenceId:fact.revisionId};
      value.sourceAccess.guideEvidence=basis;
      const boundParking=value.parkingId?input.priorParking?.(value.parkingId)?.point??claim.parking?.point??undefined:undefined;
      if(walk&&'pieces' in walk){
        // The walk from the parking through the shared leg pieces, ending at its first arrival in the sector.
        const pieces=walk.pieces.map(i=>({i,coordinates:plan!.pieces[i]!.coordinates}));
        const segmentIds:string[]=[];
        let travelled:ApproachCoordinate[]=[];
        for(const {i,coordinates} of pieces){
          const through=travelled.length?[...travelled,...coordinates.slice(1)]:[...coordinates];
          const arrival=footprint?approachSectorArrival(footprint,through):undefined;
          if(arrival){
            const clipped=clipLineAtArrival(through,arrival.coordinate).coordinates.slice(Math.max(travelled.length-1,0));
            segmentIds.push(...pieceSegment(i,clipped.length>1?clipped:coordinates,':arrival:'+canonicalHash([fact.observationId])));
            break;
          }
          segmentIds.push(...pieceSegment(i));travelled=through;
        }
        value.segmentIds=segmentIds;
      }
      else if(claim.line){
        let made=0;
        const arrival=input.sectorFootprint?approachSectorArrival(input.sectorFootprint,claim.line.coordinates):undefined;
        const line=arrival?clipLineAtArrival(claim.line.coordinates,arrival.coordinate).coordinates:claim.line.coordinates;
        const parts=snapLineToSegments(line,candidates,radius).flatMap(part=>{
          if(part.kind==='EXISTING'||part.coordinates.length<=512)return [part];
          // Overlap the end vertex. Each shared section can be compared in a single bounded pedestrian request.
          return Array.from({length:Math.ceil((part.coordinates.length-1)/511)},(_,i)=>({...part,coordinates:part.coordinates.slice(i*511,i*511+512)}));
        });
        value.segmentIds=parts.map((part,index)=>{
          if(part.kind==='EXISTING')return part.segmentId;
          // The first new stretch keeps the identity an unsnapped import always had.
          const segment=fields('PATH_SEGMENT',claim.name??'Approach segment'),network=routed(part.coordinates,index===0,index===parts.length-1);
          segment.line={type:'LineString',coordinates:network?network.coordinates:part.coordinates};
          const role=made++?`segment:${made-1}`:'segment';
          segment.pathSections=network?.sections??[guideSection(part.coordinates,input.identity(key(role)),basis)];
          return put(role,segment);
        });
      }
      if(!claim.line&&claim.directions?.trim()&&boundParking&&(input.sectorFootprint||input.sectorPoint||input.sectorRocks?.length)){
        const line=sectorEntry(boundParking,{footprint:input.sectorFootprint??null,point:input.sectorPoint??null,rocks:input.sectorRocks??[]});
        if(line){const segment=fields('PATH_SEGMENT',claim.name??'Approach segment');
          segment.generated=true;segment.line={type:'LineString',coordinates:line};
          segment.pathSections=[guideSection(line,input.identity(key('segment')),basis,true)];
          value.segmentIds=[put('segment',segment)];}
      }
      if(claim.steepnessStars)value.characteristics.push({key:'APPROACH_STEEPNESS',valueSchemaVersion:1,value:{stars:claim.steepnessStars}});
      if(claim.safetyStars)value.characteristics.push({key:'APPROACH_SAFETY',valueSchemaVersion:1,value:{stars:claim.safetyStars}});
      put('approach',value);statements.set(same,result.at(-1)!);
    }
  }
  return result;
}
