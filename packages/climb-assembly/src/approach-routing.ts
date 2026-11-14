import {z} from 'zod';
import {createHash} from 'node:crypto';
import {RecordFieldsSchema,ClimbingRecordSchema} from '@batestinha/rockexplorer/climbing/model';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import {verifyApproachEvidence} from '@batestinha/rockexplorer/climbing/approach-evidence';
import {computeApproachTerminalWithTrails} from '@batestinha/rockexplorer/climbing/approach-terminal-routing';
import {approachLength,joinApproachCoordinates,ApproachTrailRequestSchema} from '@batestinha/rockexplorer/climbing/approach-network';
import {approachSectorArrival,lineMetres} from '@batestinha/rockexplorer/map/approach-clip';
import {emptySourceFields} from './source-record.js';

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
  const extension=supported?{id:input.extensionId,fields:{...emptySourceFields('PATH_SEGMENT',approach.fields.name),
    stage:approach.fields.stage,generated:true,sources:approach.fields.sources,
    line:{type:'LineString' as const,coordinates:computed.extension!},
    ...(computed.extensionSections?{pathSections:computed.extensionSections}:{})}}:null;
  const terminal={...(supported?computed.terminal:{outcome:'UNREACHED' as const,cut:null,route:null,gapMetres:computed.terminal.gapMetres}),
    extensionId:extension?.id??null,outlineSha256:sha(polygon)};
  if(extension)ClimbingRecordSchema.parse({...extension.fields,id:extension.id,revision:1});
  const fields={...approach.fields,segmentIds:[...approach.fields.segmentIds,...(extension?[extension.id]:[])],approachTerminal:terminal};
  ClimbingRecordSchema.parse({...fields,id:approach.id,revision:1});
  const resolved=extension?joinApproachCoordinates([...lines,extension.fields.line.coordinates]):line;
  const arrival=approachSectorArrival(polygon,resolved);
  const reaches=Boolean(arrival&&lineMetres([arrival.coordinate,resolved.at(-1)!])<=.02);
  if(extension&&!reaches)throw Error('approach_routing_border');
  return {approach:{id:approach.id,fields},extension,distance:{metres:approachLength(resolved),basis:'GEOMETRY' as const},
    reaches,unassessedContinuation:Boolean(extension),proofSha256:proof.proofSha256,
    network:proof.network?.binding??null,recipe:'rockingest-approach-terminal-v1'};
}
