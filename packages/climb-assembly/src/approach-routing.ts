/** Producer-owned Valhalla checks of approach geometry (delivery rules 5, user decision 2026-11-18).
 *
 * Every delivered PATH_SEGMENT carries the comparisons the owner reproduces from its own ledger of issued
 * evidence: a guide stretch is compared chunk by chunk (TRACE), and a gap the guide does not draw is routed
 * between its two known ends (ROUTE). Outside the pinned graph's coverage there is no approach geometry,
 * only the source's written directions. The former FOLLOW terminal extension is gone: the owner can never
 * reproduce it, so it could only ever be refused. */
import {z} from 'zod';
import {createHash} from 'node:crypto';
import {PolygonSchema,MultiPolygonSchema} from '@batestinha/rockexplorer/climbing/model';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import {verifyApproachEvidenceV2,guideComparisonEvidence,comparisonTraceSha256,ApproachEvidenceRequestSchema} from '@batestinha/rockexplorer/climbing/approach-evidence';
import {approachMetres,ApproachFreeSectionSchema} from '@batestinha/rockexplorer/climbing/approach-network';
import {pointReachesSector} from '@batestinha/rockexplorer/map/approach-clip';
import {compareGuideTrace,isGuideSection} from '@batestinha/rockexplorer/climbing/guide-access';

const sha=(value:unknown)=>createHash('sha256').update(canonicalValue(value)).digest('hex');
const uuidOf=(parts:unknown)=>{const h=sha(parts);return h.slice(0,8)+'-'+h.slice(8,12)+'-5'+h.slice(13,16)+'-a'+h.slice(17,20)+'-'+h.slice(20,32);};
/** A segment holds at most this many sections and a FREE section this many points (the record model's bounds). */
export const MAX_SEGMENT_SECTIONS=512;
const MAX_SECTION_POINTS=4096;

const ChunkInput=z.object({sourceId:z.string().uuid(),request:ApproachEvidenceRequestSchema,proof:z.unknown(),
  section:ApproachFreeSectionSchema,chunkId:z.string().uuid(),first:z.number().int().nonnegative(),last:z.number().int().positive(),
  retained:z.literal(true).optional()}).strict();
/** A proof Rockingest already verified fresh and retained under an immutable receipt is checked again as of its own
 * issue time: the same bytes, request binding and digests, so a newer comparison rule (TRACE recipe v3) re-reads
 * the evidence the owner issued and still holds in its ledger instead of asking Valhalla again. */
const issuedAt=(proof:unknown)=>Date.parse(z.object({issuedAt:z.string()}).passthrough().parse(proof).issuedAt)+1000;
/** One chunk (at most 512 points) of a guide stretch compared with the pinned Valhalla pedestrian graph.
 * The owner reproduces this exact comparison from the evidence it issued: the sections are compareGuideTrace's
 * own answer over that evidence, GUIDEBOOK when nothing matches uniquely. Outside coverage there is no geometry. */
export async function alignGuideSection(raw:unknown){
  const input=ChunkInput.parse(raw),trace=input.request.trace;
  if(!isGuideSection(input.section)||input.section.path.classification!=='UNVERIFIED'||!trace||input.request.route||
    canonicalValue(trace)!==canonicalValue(input.section.coordinates)||trace.length!==input.last-input.first+1)
    throw Error('guide_trace_binding');
  const proof=await verifyApproachEvidenceV2(input.proof,{sourceId:input.sourceId,request:input.request},
    input.retained?issuedAt(input.proof):Date.now());
  if(proof.coverage!=='INSIDE'||!proof.trace||proof.trace.status==='OUTSIDE_COVERAGE')
    return {outcome:'OUTSIDE_COVERAGE' as const,proofSha256:proof.proofSha256};
  const sections=compareGuideTrace(trace,guideComparisonEvidence(proof),input.section,key=>uuidOf([input.chunkId,key]));
  const outcome=sections.length===1&&sections[0]===input.section?'GUIDEBOOK' as const:'ALIGNED' as const;
  return {outcome,sections,comparison:{mode:'TRACE' as const,proofSha256:proof.proofSha256,graphSha256:proof.graphSha256!,
    chunkId:input.chunkId,first:input.first,last:input.last,traceSha256:await comparisonTraceSha256(trace),outcome}};
}

const ConnectorInput=z.object({sourceId:z.string().uuid(),request:ApproachEvidenceRequestSchema,proof:z.unknown(),
  section:ApproachFreeSectionSchema,chunkId:z.string().uuid()}).strict();
/** A gap between two known ends that the guide does not draw (parking to its line, between two of its
 * stretches, its line's end to the sector border, or parking to the sector for written directions), routed
 * over the pinned pedestrian graph. ROUTED: the walk as routed, a solid path that cites OpenStreetMap.
 * A definite NO_ROUTE: exactly the straight [from, to], an estimated connector the apps show dashed and
 * "Unverified". Outside coverage, or a route the record model cannot hold: no geometry. */
export async function routeConnector(raw:unknown){
  const input=ConnectorInput.parse(raw),route=input.request.route,path=input.section.path;
  if(!route||input.request.trace||!path||path.classification!=='ESTIMATED_CONNECTOR'||
    canonicalValue(input.section.coordinates)!==canonicalValue([route.from,route.to]))throw Error('connector_route_binding');
  const proof=await verifyApproachEvidenceV2(input.proof,{sourceId:input.sourceId,request:input.request});
  if(proof.coverage!=='INSIDE'||!proof.route||proof.route.status==='OUTSIDE_COVERAGE')
    return {outcome:'OUTSIDE_COVERAGE' as const,proofSha256:proof.proofSha256};
  const routed=proof.route.status==='ROUTED'?proof.route:undefined;
  if(routed&&routed.coordinates.length>MAX_SECTION_POINTS)return {outcome:'UNREPRESENTABLE' as const,proofSha256:proof.proofSha256};
  const coordinates=routed?routed.coordinates:[route.from,route.to];
  const section=ApproachFreeSectionSchema.parse({...input.section,coordinates,...(routed?{backing:'OSM'}:{}),path:{...path,
    classification:routed?'UNVERIFIED':'ESTIMATED_CONNECTOR',
    sources:routed?[...path.sources,{sourceId:'openstreetmap',edition:'valhalla:'+proof.graphSha256,kind:'OSM',
      permission:'UNKNOWN',recordedAt:proof.issuedAt}]:path.sources}});
  const outcome=routed?'ROUTED' as const:'NO_ROUTE' as const;
  return {outcome,sections:[section],comparison:{mode:'ROUTE' as const,proofSha256:proof.proofSha256,graphSha256:proof.graphSha256!,
    chunkId:input.chunkId,first:0,last:1,traceSha256:await comparisonTraceSha256([route.from,route.to]),outcome}};
}

/** A sector's missing parking placed on the nearest accessible road named by one fresh proof. */
export async function estimateParking(raw:unknown){
  const input=z.object({sourceId:z.string().uuid(),request:ApproachEvidenceRequestSchema,proof:z.unknown(),outline:z.union([PolygonSchema,MultiPolygonSchema]).nullable().optional()}).strict().parse(raw);
  const proof=await verifyApproachEvidenceV2(input.proof,{sourceId:input.sourceId,request:input.request});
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
