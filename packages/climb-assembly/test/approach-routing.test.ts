import {createHash,randomUUID} from 'node:crypto';
import {describe,it,expect} from 'vitest';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import {type ApproachCoordinate,type ApproachNetworkManifest,type ApproachNetworkShard,approachLength,joinApproachCoordinates} from '@batestinha/rockexplorer/climbing/approach-network';
import {type ApproachEvidence} from '@batestinha/rockexplorer/climbing/approach-evidence';
import {estimateParking,routeApproach} from '../src/approach-routing.js';
import {emptySourceFields} from '../src/source-record.js';

const hash=(v:unknown)=>createHash('sha256').update(canonicalValue(v)).digest('hex');
const p=(x:number,y=0):ApproachCoordinate=>[-8+x/85_180,40+y/111_195];
function fixture(){
  const sourceId=randomUUID(),request={requestId:randomUUID(),point:p(0)},now=Date.now();
  const sector={id:randomUUID(),fields:emptySourceFields('SECTOR','Sector')};
  sector.fields.spatial.footprint={type:'Polygon',coordinates:[[p(60,10),p(100,10),p(100,30),p(60,30),p(60,10)]]};
  const parking={id:randomUUID(),fields:emptySourceFields('PARKING','Parking')};
  parking.fields.spatial.point={type:'Point',coordinates:p(-20)};parking.fields.sectorIds=[sector.id];
  const segment={id:randomUUID(),fields:emptySourceFields('PATH_SEGMENT','Source path')};
  segment.fields.line={type:'LineString',coordinates:[p(-20),p(0)]};
  const approach={id:randomUUID(),fields:emptySourceFields('APPROACH','Approach')};
  Object.assign(approach.fields,{sectorId:sector.id,parkingId:parking.id,segmentIds:[segment.id]});
  const proof:ApproachEvidence={schemaVersion:1,contract:'rocksuite.approach-evidence.v1',sourceId,request,
    issuedAt:new Date(now).toISOString(),expiresAt:new Date(now+60_000).toISOString(),authoredSections:[],network:null,proofSha256:''};
  return {sourceId,request,sector,parking,approach,segments:[segment],extensionId:randomUUID(),proof};
}
function sign(f:ReturnType<typeof fixture>){const {proofSha256:_,...unsigned}=f.proof;f.proof.proofSha256=hash(unsigned);return f;}
function network(){
  const shard:ApproachNetworkShard={schemaVersion:1,contract:'topomare.rockdev.approach-network-shard.v1',releaseId:'fixture',shardId:'one',
    bounds:[-8.1,39.9,-7.9,40.1],edges:[{edgeId:'one',wayId:'1',fromNode:'1',toNode:'3',nodeIds:['1','2','3'],
      coordinates:[p(0),p(0,20),p(80,20)],direction:'BOTH',tags:{highway:'path'}}]};
  const manifest:ApproachNetworkManifest={schemaVersion:1,contract:'topomare.rockdev.approach-network.v1',releaseId:shard.releaseId,
    createdAt:'2026-11-14T00:00:00Z',source:{kind:'OSM_HIGHWAY',snapshot:'fixture',sha256:'a'.repeat(64),license:'ODbL-1.0',attribution:'OpenStreetMap contributors'},
    shards:[{shardId:'one',bounds:shard.bounds,sha256:hash(shard),byteSize:Buffer.byteLength(canonicalValue(shard)),path:'approach-network/one.json'}]};
  return {binding:{releaseId:shard.releaseId,manifestSha256:hash(manifest)},manifest,shards:[shard]};
}
describe('Rockingest approach routing',()=>{
  it('follows the mapped bend, keeps its binding and measures the entire resulting walk without rewriting source segments',async()=>{
    const f=fixture();f.proof.network=network();sign(f);const original=structuredClone(f),result=await routeApproach(f);
    expect(result.approach.fields.approachTerminal).toMatchObject({route:'OSM',outcome:'EXTENDED',extensionId:f.extensionId});
    expect(result.extension!.fields.line.coordinates).toContainEqual(p(0,20));
    expect(result.extension!.fields.pathSections?.some(s=>s.mode==='FOLLOW'&&s.network.releaseId==='fixture')).toBe(true);
    expect(result.distance.metres).toBeCloseTo(approachLength(joinApproachCoordinates([f.segments[0]!.fields.line!.coordinates,result.extension!.fields.line.coordinates])),6);
    expect(result.distance.metres).toBeGreaterThan(95);expect(result.reaches).toBe(true);expect(result.unassessedContinuation).toBe(true);
    expect(f).toEqual(original);
  });
  it('retains authored trail metadata and traversal in the separate producer segment',async()=>{
    const f=fixture(),path={schemaVersion:1 as const,segmentId:randomUUID(),revision:2,classification:'UNVERIFIED' as const,
      sources:[{sourceId:'fixture',edition:'1',kind:'SURVEY' as const,permission:'UNKNOWN' as const,recordedAt:'2026-11-14T00:00:00Z'}],
      evidence:{method:'UNKNOWN' as const,notes:'Source evidence',photoIds:[]},attributes:{highway:'path' as const},derivedFrom:[]};
    const section={mode:'FREE' as const,coordinates:[p(0),p(0,20),p(80,20)],path,topology:{nodeIds:[randomUUID(),randomUUID(),randomUUID()]}};
    f.proof.authoredSections=[section];const result=await routeApproach(sign(f));
    expect(result.approach.fields.approachTerminal?.route).toBe('TRAIL');
    expect(result.extension!.fields.pathSections?.some(s=>s.mode==='FREE'&&s.path?.segmentId===path.segmentId&&s.traversal)).toBe(true);
    expect(result.extension!.fields.generated).toBe(true);expect(result.reaches).toBe(true);
  });
  it('leaves a short unsupported gap incomplete instead of adding the editor free-chord fallback',async()=>{
    const f=fixture();f.sector.fields.spatial.footprint={type:'Polygon',coordinates:[[p(20,-5),p(40,-5),p(40,5),p(20,5),p(20,-5)]]};
    const result=await routeApproach(sign(f));expect(result.extension).toBeNull();expect(result.reaches).toBe(false);
    expect(result.approach.fields.approachTerminal).toMatchObject({outcome:'UNREACHED',route:null,extensionId:null});
    expect(result.approach.fields.segmentIds).toEqual(f.approach.fields.segmentIds);
  });
  it('rejects stale, wrong-source, tampered and incomplete geographic proofs',async()=>{
    const f=fixture();f.proof.network=network();sign(f);
    const changed=structuredClone(f);changed.proof.network!.shards=[];sign(changed);
    await expect(routeApproach(changed)).rejects.toThrow();
    const stale=structuredClone(f);stale.proof.expiresAt='2020-01-01T00:00:00Z';sign(stale);
    await expect(routeApproach(stale)).rejects.toThrow();
    await expect(routeApproach({...f,sourceId:randomUUID()})).rejects.toThrow();
    await expect(routeApproach({...f,proof:{...f.proof,proofSha256:'f'.repeat(64)}})).rejects.toThrow();
    await expect(routeApproach({...f,request:{...f.request,point:p(1)}})).rejects.toThrow('approach_routing_endpoints');
  });
});

it('keeps an estimated parking explicitly bound to an accessible road in the proof',async()=>{
  const f=fixture();
  const graph=network();f.proof.network=graph;
  const edge=graph.shards[0]!.edges[0]!;
  edge.tags={highway:'residential'};
  const run=()=>{
    graph.manifest.shards[0]!.sha256=hash(graph.shards[0]);
    graph.binding.manifestSha256=hash(graph.manifest);
    sign(f);
    return estimateParking({sourceId:f.sourceId,request:f.request,proof:f.proof});
  };
  expect((await run()).point).toBeTruthy();
  edge.tags.motor_vehicle='private';
  expect((await run()).point).toBe(null);
});
