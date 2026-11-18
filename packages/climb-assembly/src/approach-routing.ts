import {hasEstimatedSection} from '@batestinha/rockexplorer/climbing/access-presentation';
import {z} from 'zod';
import {createHash} from 'node:crypto';
import {RecordFieldsSchema,ClimbingRecordSchema,PolygonSchema,MultiPolygonSchema} from '@batestinha/rockexplorer/climbing/model';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import {verifyApproachEvidence} from '@batestinha/rockexplorer/climbing/approach-evidence';
import {computeApproachTerminalWithTrails} from '@batestinha/rockexplorer/climbing/approach-terminal-routing';
import {approachLength,approachMetres,joinApproachCoordinates,ApproachTrailRequestSchema} from '@batestinha/rockexplorer/climbing/approach-network';
import {approachSectorArrival,lineMetres,pointReachesSector} from '@batestinha/rockexplorer/map/approach-clip';
import {emptySourceFields} from './source-record.js';

import {compareGuideTrace,estimatedEntry,guideSection,isGuideSection} from '@batestinha/rockexplorer/climbing/guide-access';
import {ApproachFreeSectionSchema} from '@batestinha/rockexplorer/climbing/approach-network';
export async function alignGuideSection(raw:unknown){
  const input=z.object({sourceId:z.string().uuid(),request:ApproachTrailRequestSchema,proof:z.unknown(),
    section:ApproachFreeSectionSchema,chunkId:z.string().uuid()}).strict().parse(raw);
  const proof=await verifyApproachEvidence(input.proof,input);
  if(!isGuideSection(input.section)||!input.request.trace||canonicalValue(input.request.trace)!==canonicalValue(input.section.coordinates))
    throw Error('guide_trace_binding');
  const identity=(key:string)=>{const h=sha([input.chunkId,key]);return h.slice(0,8)+'-'+h.slice(8,12)+'-5'+h.slice(13,16)+'-a'+h.slice(17,20)+'-'+h.slice(20,32);};
  const sections=compareGuideTrace(input.section.coordinates,proof,input.section,identity);
  return {sections,coordinates:joinApproachCoordinates(sections.map(s=>s.coordinates)),proofSha256:proof.proofSha256,
    graphSha256:proof.trace?.graphSha256??null,outcome:sections.length===1&&sections[0]===input.section?'GUIDEBOOK':'ALIGNED'};
}
export async function estimateParking(raw:unknown){
  const input=z.object({sourceId:z.string().uuid(),request:ApproachTrailRequestSchema,proof:z.unknown(),outline:z.union([PolygonSchema,MultiPolygonSchema]).nullable().optional()}).strict().parse(raw);
  const proof=await verifyApproachEvidence(input.proof,input);
  const {nearestOnLine}=await import('@batestinha/rockexplorer/climbing/approach-snap');
  const roads=new Set(['residential','service','unclassified','tertiary','secondary','primary','living_street']);
  const candidates=(proof.network?.shards.flatMap(s=>s.edges)??[]).flatMap(edge=>{
    if(!roads.has(edge.tags.highway??'')||[edge.tags.access,edge.tags.vehicle,edge.tags.motor_vehicle].some(t=>t==='no'||t==='private'))return [];
    const found=nearestOnLine(input.request.point,edge.coordinates);return found&&found.distance<=320&&(!input.outline||!pointReachesSector(input.outline,found.coordinate))?[{...found,id:edge.edgeId}]:[];
  }).sort((a,b)=>a.distance-b.distance||a.id.localeCompare(b.id));
  const first=candidates[0];
  const chosen=first&&!candidates.some(c=>c.distance<=first.distance+10&&approachMetres(c.coordinate,first.coordinate)>10)?first:undefined;
  return {point:chosen?.coordinate??null,distance:chosen?.distance??null,network:proof.network?.binding??null,proofSha256:proof.proofSha256};
}
function sectionId(parent:string,key:string){
  const h=createHash('sha256').update(parent+':'+key).digest('hex');
  return h.slice(0,8)+'-'+h.slice(8,12)+'-5'+h.slice(13,16)+'-a'+h.slice(17,20)+'-'+h.slice(20,32);
}

const Record=z.object({id:z.string().uuid(),fields:RecordFieldsSchema}).strict();
const Input=z.object({sourceId:z.string().uuid(),request:ApproachTrailRequestSchema,proof:z.unknown(),
  approach:Record,sector:Record,parking:Record,segments:z.array(Record).min(1).max(4095),extensionId:z.string().uuid()}).strict();
const sha=(value:unknown)=>createHash('sha256').update(canonicalValue(value)).digest('hex');

/** Producer calculation over one fresh, authenticated geographic proof. Source
 * segments stay unchanged; a supported continuation is a separate record. */
export async function routeApproach(raw:unknown){
  const input=Input.parse(raw),{approach,sector,parking,segments}=input;
  for(const record of [approach,sector,parking,...segments])ClimbingRecordSchema.parse({...record.fields,id:record.id,revision:1});
  if(approach.fields.kind!=='APPROACH'||sector.fields.kind!=='SECTOR'||parking.fields.kind!=='PARKING'||
    approach.fields.sectorId!==sector.id||approach.fields.parkingId!==parking.id||!sector.fields.spatial.footprint||
    !parking.fields.spatial.point||segments.some(s=>s.fields.kind!=='PATH_SEGMENT'||!s.fields.line)||
    canonicalValue(approach.fields.segmentIds)!==canonicalValue(segments.map(s=>s.id)))throw Error('approach_routing_binding');
  const lines=segments.map(s=>s.fields.line!.coordinates),line=joinApproachCoordinates(lines),polygon=sector.fields.spatial.footprint;
  if(canonicalValue(line[0])!==canonicalValue(parking.fields.spatial.point.coordinates)||
    canonicalValue(line.at(-1))!==canonicalValue(input.request.point))throw Error('approach_routing_endpoints');
  const proof=await verifyApproachEvidence(input.proof,{sourceId:input.sourceId,request:input.request});
  const computed=computeApproachTerminalWithTrails(lines,polygon,{authoredSections:proof.authoredSections,
    ...(proof.network?{network:proof.network}:{})});
  // A short direct chord is not source evidence for an imported approach.
  const supported=computed.terminal.outcome==='EXTENDED'&&computed.terminal.route!=='FREE'&&computed.extension!==null;
  if(supported&&!computed.extensionSections?.length)throw Error('approach_routing_provenance_unavailable');
  const basis=approach.fields.sourceAccess?.guideEvidence;
  const estimated=!supported&&basis&&approach.fields.description.trim()?estimatedEntry(line.at(-1)!,polygon):undefined;
  const extensionLine=supported?computed.extension:estimated;
  const sections=computed.extensionSections?.map((s,i)=>{
    if(!basis)return s;
    if(s.mode==='FREE')return s.path?s:guideSection(s.coordinates,sectionId(input.extensionId,String(i)),basis,true);
    return {...s,connectors:s.connectors.map((c,j)=>c.path?c:guideSection(c.coordinates,sectionId(input.extensionId,i+':'+j),basis,true))};
  });
  const extension=extensionLine?{id:input.extensionId,fields:{...emptySourceFields('PATH_SEGMENT',approach.fields.name),
    stage:approach.fields.stage,generated:true,sources:approach.fields.sources,
    line:{type:'LineString' as const,coordinates:extensionLine},
    ...(supported&&sections?{pathSections:sections}:basis?{pathSections:[guideSection(extensionLine,input.extensionId,basis,true)]}:{})}}:null;
  const terminal={...(supported?computed.terminal:estimated?{outcome:'EXTENDED' as const,route:'FREE' as const,cut:null,gapMetres:approachLength(estimated)}:{outcome:'UNREACHED' as const,cut:null,route:null,gapMetres:computed.terminal.gapMetres}),
    extensionId:extension?.id??null,outlineSha256:sha(polygon)};
  if(extension)ClimbingRecordSchema.parse({...extension.fields,id:extension.id,revision:1});
  const fields={...approach.fields,segmentIds:[...approach.fields.segmentIds,...(extension?[extension.id]:[])],approachTerminal:terminal};
  ClimbingRecordSchema.parse({...fields,id:approach.id,revision:1});
  const resolved=extension?joinApproachCoordinates([...lines,extension.fields.line.coordinates]):line;
  const arrival=approachSectorArrival(polygon,resolved);
  const reaches=Boolean(arrival&&lineMetres([arrival.coordinate,resolved.at(-1)!])<=.02);
  if(extension&&!reaches)throw Error('approach_routing_border');
  const estimatedDistance=[...segments,...(extension?[extension]:[])].some(s=>hasEstimatedSection(s.fields.pathSections));
  return {approach:{id:approach.id,fields},extension,distance:{metres:approachLength(resolved),basis:estimatedDistance?'ESTIMATED_GEOMETRY':'GEOMETRY'},
    reaches,unassessedContinuation:Boolean(extension),proofSha256:proof.proofSha256,
    network:proof.network?.binding??null,recipe:'rockingest-approach-terminal-v1'};
}
