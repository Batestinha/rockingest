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
import * as guideAccess from '@batestinha/rockexplorer/climbing/guide-access';
import {compareGuideTrace,isGuideSection} from '@batestinha/rockexplorer/climbing/guide-access';

/** Why a gap of a compared stretch stays the guide's drawing (core 2.11.0, rules 7). Indices are into the chunk. */
export type TraceGap={first:number;last:number;reason:'NO_NETWORK_LINK'|'DETOUR_TOO_LONG'|'OFF_NETWORK'};
type WithGaps=(line:Parameters<typeof compareGuideTrace>[0],evidence:Parameters<typeof compareGuideTrace>[1],
  original:Parameters<typeof compareGuideTrace>[2],identity:Parameters<typeof compareGuideTrace>[3],options?:{bridges?:boolean})=>
  {sections:ReturnType<typeof compareGuideTrace>;gaps:TraceGap[]};
/** Rules 7 (a2's contract, rockexplorer bd5dac7): compareGuideTraceWithGaps bridges a gap whose both ends lie on the network
 * (Baía Assentiz, 2026-11-21: straight 73 m lines between a service road and a pedestrian way) and names why every other
 * gap stays FREE. compareGuideTrace itself stays the rules <= 6 answer. Until core 2.11.0 is vendored it is absent here, and
 * the comparison is today's.
 * TODO(16j vendoring): import it statically; the owner refuses a rules-7 delivery whose gaps are missing. */
const compareWithGaps=(guideAccess as unknown as {compareGuideTraceWithGaps?:WithGaps}).compareGuideTraceWithGaps;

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
  const evidence=guideComparisonEvidence(proof),identity=(key:string)=>uuidOf([input.chunkId,key]);
  const {sections,gaps}=compareWithGaps?compareWithGaps(trace,evidence,input.section,identity,{bridges:true}):
    {sections:compareGuideTrace(trace,evidence,input.section,identity),gaps:[] as TraceGap[]};
  const outcome=sections.length===1&&sections[0]===input.section?'GUIDEBOOK' as const:'ALIGNED' as const;
  // Written only when there are some: the owner reproduces them as `c.gaps ?? []`.
  return {outcome,sections,comparison:{mode:'TRACE' as const,proofSha256:proof.proofSha256,graphSha256:proof.graphSha256!,
    chunkId:input.chunkId,first:input.first,last:input.last,traceSha256:await comparisonTraceSha256(trace),outcome,
    ...(gaps.length?{gaps}:{})}};
}

/** Metres of the routed walk that are stubs to the mapped network, at its start and its end (0: none at that end). */
export type RouteStubs={readonly from:number;readonly to:number};
type FreeSection=z.infer<typeof ApproachFreeSectionSchema>;
/** A ROUTED reply as delivered sections (core 2.11.0, a2's contract 2026-11-21): a stub (stubs.from / stubs.to > 0) is the
 * first / last EDGE of the routed coordinates, a 2-point FREE estimated connector the apps draw dashed "Não verificado";
 * the rest is the mapped walk citing OpenStreetMap. Adjacent sections share their joining vertex, so the line is the
 * routed coordinates exactly. The owner checks this split byte for byte against its receipt and refuses any other
 * (409 geometry_mismatch). Altos Picos, 2026-11-21: its sector point 88 m off the path was a straight 390 m connector. */
export function routedSections(coordinates:readonly (readonly number[])[],stubs:RouteStubs|undefined,connector:FreeSection,
  osm:{sourceId:string;edition:string;kind:'OSM';permission:'UNKNOWN';recordedAt:string}):FreeSection[]{
  const n=coordinates.length,lead=stubs&&stubs.from>0?1:0,tail=stubs&&stubs.to>0?1:0,path=connector.path!;
  if(n-lead-tail<2)throw Error('route_stub_split');
  const stub=(c:readonly (readonly number[])[])=>ApproachFreeSectionSchema.parse({...connector,coordinates:c,
    path:{...path,classification:'ESTIMATED_CONNECTOR'}});
  const mapped=ApproachFreeSectionSchema.parse({...connector,coordinates:coordinates.slice(lead,n-tail),backing:'OSM',
    path:{...path,classification:'UNVERIFIED',sources:[...path.sources,osm]}});
  return [...(lead?[stub([coordinates[0]!,coordinates[1]!])]:[]),mapped,...(tail?[stub([coordinates[n-2]!,coordinates[n-1]!])]:[])];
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
  const osm={sourceId:'openstreetmap',edition:'valhalla:'+proof.graphSha256,kind:'OSM' as const,permission:'UNKNOWN' as const,
    recordedAt:proof.issuedAt};
  // Core 2.11.0 (owner r2110, CLIMBING_ROUTE_STUBS): an end off the mapped network is joined to its nearest walkable way by a
  // stub, the first or last edge of the routed coordinates. Without stubs this is today's one routed section.
  const stubs=routed?(routed as {stubs?:RouteStubs}).stubs:undefined;
  const sections=routed?routedSections(routed.coordinates,stubs,input.section,osm):
    [ApproachFreeSectionSchema.parse({...input.section,coordinates:[route.from,route.to],path:{...path,classification:'ESTIMATED_CONNECTOR'}})];
  const outcome=routed?'ROUTED' as const:'NO_ROUTE' as const;
  return {outcome,sections,comparison:{mode:'ROUTE' as const,proofSha256:proof.proofSha256,graphSha256:proof.graphSha256!,
    chunkId:input.chunkId,first:0,last:1,traceSha256:await comparisonTraceSha256([route.from,route.to]),outcome}};
}

/** Ways a car reaches a parking by: the roads a parking is placed on, unless closed to motor vehicles. */
const PARKING_ROADS=new Set(['residential','service','unclassified','tertiary','secondary','primary','living_street']);
const carAccessible=(tags:Readonly<Record<string,string|undefined>>)=>PARKING_ROADS.has(tags.highway??'')&&
  ![tags.access,tags.vehicle,tags.motor_vehicle].some(t=>t==='no'||t==='private');

/** A sector's missing parking placed on the nearest accessible road named by one fresh proof. */
export async function estimateParking(raw:unknown){
  const input=z.object({sourceId:z.string().uuid(),request:ApproachEvidenceRequestSchema,proof:z.unknown(),outline:z.union([PolygonSchema,MultiPolygonSchema]).nullable().optional()}).strict().parse(raw);
  const proof=await verifyApproachEvidenceV2(input.proof,{sourceId:input.sourceId,request:input.request});
  const {nearestOnLine}=await import('@batestinha/rockexplorer/climbing/approach-snap');
  const candidates=(proof.network?.shards.flatMap(s=>s.edges)??[]).flatMap(edge=>{
    if(!carAccessible(edge.tags))return [];
    const found=nearestOnLine(input.request.point,edge.coordinates);return found&&found.distance<=320&&(!input.outline||!pointReachesSector(input.outline,found.coordinate))?[{...found,id:edge.edgeId}]:[];
  }).sort((a,b)=>a.distance-b.distance||a.id.localeCompare(b.id));
  const first=candidates[0];
  const chosen=first&&!candidates.some(c=>c.distance<=first.distance+10&&approachMetres(c.coordinate,first.coordinate)>10)?first:undefined;
  return {point:chosen?.coordinate??null,distance:chosen?.distance??null,network:proof.network?.binding??null,proofSha256:proof.proofSha256};
}

/** The owner's trail-read radius: the proof holds every network shard this close to the requested point. */
const PARKING_MEASURE_METRES=320;
const ParkingCheckInput=z.object({sourceId:z.string().uuid(),request:ApproachEvidenceRequestSchema,proof:z.unknown(),
  reviseMetres:z.number().positive().max(PARKING_MEASURE_METRES)}).strict();
/** A placed parking checked against the pinned network in one fresh proof (user 2026-11-19, Monte Rodel "Place P2",
 * 50 m into the forest: "you're expect to drive thru 50 meters of forest to park. this is obviously non sensical and
 * can be detected"; "path or road of course"). It answers how far the nearest mapped way of any kind is, and the
 * nearest car-accessible way within `reviseMetres`, which a parking off every way is moved onto. That road is named
 * only when no other road about as near lies somewhere else (then which one the guide meant is unknown). Points of
 * one road around its nearest point are the same place, not a competitor. The owner selects every network shard
 * within its trail-read radius of the point; with none there, the point lies outside the network (`covered` false)
 * and nothing is measured. A proof without any network release is a transient owner state, never an answer. */
export async function checkParking(raw:unknown){
  const input=ParkingCheckInput.parse(raw);
  if(input.request.trace||input.request.route)throw Error('parking_check_binding');
  const proof=await verifyApproachEvidenceV2(input.proof,{sourceId:input.sourceId,request:input.request});
  if(!proof.network)throw Error('parking_check_network_unavailable');
  const {nearestOnLine}=await import('@batestinha/rockexplorer/climbing/approach-snap');
  const point=input.request.point,shards=proof.network.shards,covered=shards.length>0;
  // Only ways whose extent comes within the read radius are measured exactly: one far beyond it is never the answer.
  const dy=PARKING_MEASURE_METRES/111_320,dx=dy/Math.max(.08,Math.cos(point[1]*Math.PI/180));
  const meets=(line:readonly (readonly number[])[])=>{let w=Infinity,s=Infinity,e=-Infinity,n=-Infinity;
    for(const p of line){const x=p[0]??NaN,y=p[1]??NaN;w=Math.min(w,x);e=Math.max(e,x);s=Math.min(s,y);n=Math.max(n,y);}
    return w<=point[0]+dx&&e>=point[0]-dx&&s<=point[1]+dy&&n>=point[1]-dy;};
  const near=shards.flatMap(s=>s.edges).flatMap(edge=>{const found=meets(edge.coordinates)?nearestOnLine(point,edge.coordinates):undefined;
    return found&&found.distance<=PARKING_MEASURE_METRES?[{coordinate:found.coordinate,distance:found.distance,id:edge.edgeId,tags:edge.tags}]:[];})
    .sort((a,b)=>a.distance-b.distance||a.id.localeCompare(b.id));
  const roads=near.filter(c=>c.distance<=input.reviseMetres&&carAccessible(c.tags)),first=roads[0];
  const road=first&&!roads.some(c=>c.distance<=first.distance+10&&approachMetres(c.coordinate,first.coordinate)>Math.max(30,first.distance))?first:undefined;
  const tenth=(metres:number)=>Math.round(metres*10)/10,way=near[0];
  return {covered,way:way?{metres:tenth(way.distance),highway:way.tags.highway??null}:null,
    road:road?{point:road.coordinate,metres:tenth(road.distance),highway:road.tags.highway??null}:null,
    network:proof.network?.binding??null,proofSha256:proof.proofSha256};
}
