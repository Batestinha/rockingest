import {ApproachClaimSchema,ServedByParkingClaimSchema,type ParkingClaimSchema} from '@batestinha/rockexplorer/climbing/source-claims';
import type {Visibility} from '@batestinha/rockexplorer/climbing/model';
import type {Contribution,RecordState} from '@batestinha/rockexplorer/climbing/record-state';
import {DEFAULT_APPROACH_SNAP_RADIUS_METRES,joinApproachCoordinates,type ApproachCoordinate} from '@batestinha/rockexplorer/climbing/approach-network';
import type {z} from 'zod';
import {emptySourceFields,type CurrentSourceFact} from './source-record.js';
import {canonicalHash} from './canonical-hash.js';
import {snapLineToSegments,type SnapCandidate} from '@batestinha/rockexplorer/climbing/approach-snap';
import {estimatedEntry,guideSection} from '@batestinha/rockexplorer/climbing/guide-access';
import type {ApproachSection} from '@batestinha/rockexplorer/climbing/approach-network';
import {approachSectorArrival,clipLineAtArrival,type SectorPolygon} from '@batestinha/rockexplorer/map/approach-clip';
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
/** The same parking in one source: the same name, the same description of where it is and the same printed point. */
export const sourceParkingKey=(sourceId:string,claim:z.infer<typeof ParkingClaimSchema>)=>
  'source_access:'+canonicalHash(claim.sourceSubjectId?[sourceId,'parking-subject',claim.sourceSubjectId]:[sourceId,'parking',plain(claim.name),plain(claim.where),claim.point??null]);
export function sourceAccessContributions(input:{key:string;sourceId:string;subjectId:string;sectorId:string;parentId:string|null;
  visibility:Visibility;rows:readonly CurrentSourceFact[];identity:(key:string)=>string;
  /** Source-supported border. The delivered approach ends at its first arrival;
   * the immutable Raw Fact retains the original line inside the sector. */
  sectorFootprint?:SectorPolygon|null;
  priorParking?:(id:string)=>{point:ApproachCoordinate;estimated:boolean;corrected?:boolean}|undefined;
  segments?:readonly ReusableSegment[];snapRadiusMetres?:number;network?:ImportApproachRouter;
  /** Shared across the sectors of one projection; without it each statement keeps its own parking (older callers). */
  parkings?:PlannedParkings;known?:(key:string)=>string|undefined;
  /** The PARKING record of a parking place the source states, for a claim that names it by its source subject. */
  subjectParking?:(subjectId:string)=>string|undefined}){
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
      const shared=input.parkings?sourceParkingKey(input.sourceId,claim):undefined,held=shared?input.parkings!.get(shared):undefined;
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
      const value=fields('PARKING',claim.name);value.description=claim.where??'';value.sectorIds=[input.sectorId];value.parentId=input.parentId;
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
      const id=input.known?.(shared)??input.known?.(key('parking'))??input.identity(shared);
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
      const same=canonicalHash([plain(claim.name??null),plain(claim.directions??null),claim.minutes??null,claim.metres??null,
        claim.lineOrigin??null,claim.line?.coordinates??null,claim.parking?[plain(claim.parking.name),plain(claim.parking.where??null),
        claim.parking.point??null,claim.parking.sourceSubjectId??null]:null,claim.steepnessStars??null,claim.safetyStars??null]);
      const stated=statements.get(same);
      if(stated){
        const c=stated.contribution;
        if(!c.claimIds.includes(fact.revisionId))c.claimIds=[...c.claimIds,fact.revisionId].sort();
        c.revision=Math.max(c.revision,sequence);
        continue;
      }
      const value=fields('APPROACH',claim.name??'Approach');
      value.parentId=input.parentId;value.sectorId=input.sectorId;value.description=claim.directions??'';
      value.sourceAccess={minutes:claim.minutes,metres:claim.metres,lineOrigin:claim.lineOrigin,...(claim.line?{originalLine:claim.line.coordinates}:{})};
      value.parkingId=claim.parking?parking(claim.parking,claim.line?.coordinates[0]):null;
      const basis={sourceId:input.sourceId,edition:fact.citation.sourceDocumentId,recordedAt:receivedAt,evidenceId:fact.revisionId};
      value.sourceAccess.guideEvidence=basis;
      const boundParking=value.parkingId?input.priorParking?.(value.parkingId)?.point??claim.parking?.point??undefined:undefined;
      if(claim.line){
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
      if(!claim.line&&claim.directions?.trim()&&boundParking&&input.sectorFootprint){
        const line=estimatedEntry(boundParking,input.sectorFootprint);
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
