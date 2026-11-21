import {createHash,randomUUID} from 'node:crypto';
import {describe,it,expect} from 'vitest';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import {type ApproachCoordinate,type ApproachNetworkManifest,type ApproachNetworkShard,type ApproachSection} from '@batestinha/rockexplorer/climbing/approach-network';
import {guideComparisonEvidence,type ApproachEvidenceRequest,type ApproachEvidenceV2} from '@batestinha/rockexplorer/climbing/approach-evidence';
import {compareGuideTrace,guideSection} from '@batestinha/rockexplorer/climbing/guide-access';
import {traceComparisonIssue} from '@batestinha/rockexplorer/climbing/climb-delivery';
import {alignGuideSection,checkParking,estimateParking,routeConnector,routedSections} from '../src/approach-routing.js';
import {finishGuideAccess,recomputeAccess} from '../src/assemble.js';
import {emptySourceFields} from '../src/source-record.js';

const hash=(v:unknown)=>createHash('sha256').update(canonicalValue(v)).digest('hex');
const p=(x:number,y=0):ApproachCoordinate=>[-8+x/85_180,40+y/111_195];
const graph='9'.repeat(64),sourceId=randomUUID();
const basis={sourceId,edition:randomUUID(),recordedAt:'2026-11-14T00:00:00Z',evidenceId:randomUUID()};
function network(tags:Record<string,string>={highway:'path'}){
  const shard:ApproachNetworkShard={schemaVersion:1,contract:'topomare.rockdev.approach-network-shard.v1',releaseId:'fixture',shardId:'one',
    bounds:[-8.1,39.9,-7.9,40.1],edges:[{edgeId:'one',wayId:'1',fromNode:'1',toNode:'3',nodeIds:['1','2','3'],
      coordinates:[p(0),p(0,20),p(80,20)],direction:'BOTH',tags}]};
  const manifest:ApproachNetworkManifest={schemaVersion:1,contract:'topomare.rockdev.approach-network.v1',releaseId:shard.releaseId,
    createdAt:'2026-11-14T00:00:00Z',source:{kind:'OSM_HIGHWAY',snapshot:'fixture',sha256:'a'.repeat(64),license:'ODbL-1.0',attribution:'OpenStreetMap contributors'},
    shards:[{shardId:'one',bounds:shard.bounds,sha256:hash(shard),byteSize:Buffer.byteLength(canonicalValue(shard)),path:'approach-network/one.json'}]};
  return {binding:{releaseId:shard.releaseId,manifestSha256:hash(manifest)},manifest,shards:[shard]};
}
/** A fresh v2 proof exactly as the owner issues and signs it. */
function evidence(request:ApproachEvidenceRequest,answer:Partial<ApproachEvidenceV2>,net:ReturnType<typeof network>|null=null,issued=Date.now()){
  const unsigned={schemaVersion:2,contract:'rocksuite.approach-evidence.v2',sourceId,request,issuedAt:new Date(issued).toISOString(),
    expiresAt:new Date(issued+60_000).toISOString(),...answer,authoredSections:[],network:net};
  return {...unsigned,proofSha256:hash(unsigned)};
}
/** The owner's reproduction check (services/climbing-api approach-verification): geometry, modes and bindings. */
const shape=(s:ApproachSection)=>s.mode==='FOLLOW'?{mode:'FOLLOW',coordinates:s.coordinates,network:s.network,radiusMetres:s.radiusMetres,
  anchors:s.anchors,steps:s.steps,connectors:s.connectors.map(c=>c.coordinates)}:
  {mode:'FREE',coordinates:s.coordinates,classification:s.path?.classification??null,
    trail:s.traversal&&s.path?{segmentId:s.path.segmentId,revision:s.path.revision,traversal:s.traversal}:null};

describe('guide stretch comparison (TRACE)',()=>{
  const trace=[p(0,2),p(0,18),p(60,20)],chunkId=randomUUID(),section=guideSection(trace,chunkId,basis);
  const request={requestId:randomUUID(),point:trace.at(-1)!,trace};
  it('keeps the guide line when the graph has no unique match, and states the comparison',async()=>{
    const proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,trace:{status:'NO_MATCH',valhallaErrorCode:171}});
    const result=await alignGuideSection({sourceId,request,proof,section,chunkId,first:0,last:2});
    expect(result.outcome).toBe('GUIDEBOOK');expect(result.sections).toEqual([section]);
    expect(result.comparison).toEqual({mode:'TRACE',proofSha256:proof.proofSha256,graphSha256:graph,chunkId,first:0,last:2,
      traceSha256:hash(trace),outcome:'GUIDEBOOK'});
  });
  it('aligns onto the matched way exactly as the owner reproduces it from the same evidence',async()=>{
    const net=network(),proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,
      trace:{status:'MATCHED',points:trace.map(()=>({wayId:'1',distance:.5}))}},net);
    const result=await alignGuideSection({sourceId,request,proof,section,chunkId,first:0,last:2});
    expect(result.outcome).toBe('ALIGNED');expect(result.sections!.some(s=>s.mode==='FOLLOW')).toBe(true);
    const original={...section,path:{...section.path!,segmentId:chunkId,sources:[{...section.path!.sources[0]!,edition:'ledger'}]}};
    const owner=compareGuideTrace(trace,guideComparisonEvidence(proof as ApproachEvidenceV2),original,key=>key);
    expect(result.sections!.map(shape)).toEqual(owner.map(shape));
    const fields={traceComparisons:[result.comparison!],pathSections:result.sections!,
      line:{type:'LineString' as const,coordinates:result.sections!.flatMap((s,i)=>s.coordinates.slice(i?1:0))}};
    expect(traceComparisonIssue(fields)).toBeUndefined();
  });
  it('withholds geometry outside the graph coverage',async()=>{
    const proof=evidence(request,{coverage:'OUTSIDE',graphSha256:null,trace:{status:'OUTSIDE_COVERAGE'}});
    expect(await alignGuideSection({sourceId,request,proof,section,chunkId,first:0,last:2}))
      .toEqual({outcome:'OUTSIDE_COVERAGE',proofSha256:proof.proofSha256});
  });
  it('binds the compared stretch, its range and the evidence',async()=>{
    const proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,trace:{status:'NO_MATCH',valhallaErrorCode:171}});
    await expect(alignGuideSection({sourceId,request,proof,section:guideSection([p(1),...trace.slice(1)],chunkId,basis),chunkId,first:0,last:2}))
      .rejects.toThrow('guide_trace_binding');
    await expect(alignGuideSection({sourceId,request,proof,section,chunkId,first:0,last:3})).rejects.toThrow('guide_trace_binding');
    await expect(alignGuideSection({sourceId,request,proof,section:guideSection(trace,chunkId,basis,true),chunkId,first:0,last:2}))
      .rejects.toThrow('guide_trace_binding');
    await expect(alignGuideSection({sourceId,request,proof:{...proof,proofSha256:'f'.repeat(64)},section,chunkId,first:0,last:2})).rejects.toThrow();
    const stale=evidence(request,{coverage:'INSIDE',graphSha256:graph,trace:{status:'NO_MATCH',valhallaErrorCode:171}},null,Date.now()-600_000);
    await expect(alignGuideSection({sourceId,request,proof:stale,section,chunkId,first:0,last:2})).rejects.toThrow();
  });
});

describe('gap connector routing (ROUTE)',()=>{
  const from=p(-20),to=p(0,2),id=randomUUID(),section=guideSection([from,to],id,basis,true);
  const request={requestId:randomUUID(),point:from,route:{from,to}};
  const comparison=(proof:{proofSha256:string},outcome:string)=>({mode:'ROUTE',proofSha256:proof.proofSha256,graphSha256:graph,
    chunkId:id,first:0,last:1,traceSha256:hash([from,to]),outcome});
  const accepted=(r:Awaited<ReturnType<typeof routeConnector>>)=>traceComparisonIssue({traceComparisons:[r.comparison!],pathSections:r.sections!,
    line:{type:'LineString',coordinates:r.sections![0]!.coordinates}});
  it('uses the routed walk as a solid path citing OpenStreetMap',async()=>{
    const routed=[from,p(-10,1),to],proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,route:{status:'ROUTED',coordinates:routed,distanceMetres:22}});
    const result=await routeConnector({sourceId,request,proof,section,chunkId:id});
    expect(result.outcome).toBe('ROUTED');expect(result.comparison).toEqual(comparison(proof,'ROUTED'));
    expect(result.sections![0]).toMatchObject({mode:'FREE',coordinates:routed,backing:'OSM',path:{segmentId:id,classification:'UNVERIFIED'}});
    expect(result.sections![0]!.path!.sources.map(s=>s.kind)).toEqual(['GUIDEBOOK','OSM']);
    expect(accepted(result)).toBeUndefined();
  });
  it('keeps exactly the straight estimated connector on a definite no-route answer',async()=>{
    const proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,route:{status:'NO_ROUTE',valhallaErrorCode:442}});
    const result=await routeConnector({sourceId,request,proof,section,chunkId:id});
    expect(result.outcome).toBe('NO_ROUTE');expect(result.comparison).toEqual(comparison(proof,'NO_ROUTE'));
    expect(result.sections).toEqual([section]);expect(accepted(result)).toBeUndefined();
  });
  it('withholds geometry outside coverage and for a route the record model cannot hold',async()=>{
    const outside=evidence(request,{coverage:'OUTSIDE',graphSha256:null,route:{status:'OUTSIDE_COVERAGE'}});
    expect((await routeConnector({sourceId,request,proof:outside,section,chunkId:id})).outcome).toBe('OUTSIDE_COVERAGE');
    const long=Array.from({length:4097},(_,i)=>p(-20+i/200,0)),proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,
      route:{status:'ROUTED',coordinates:long,distanceMetres:21}});
    expect((await routeConnector({sourceId,request,proof,section,chunkId:id})).outcome).toBe('UNREPRESENTABLE');
  });
  it('routes only an estimated connector between the requested ends, over valid evidence',async()=>{
    const proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,route:{status:'NO_ROUTE',valhallaErrorCode:442}});
    await expect(routeConnector({sourceId,request,proof,section:guideSection([from,p(1)],id,basis,true),chunkId:id})).rejects.toThrow('connector_route_binding');
    await expect(routeConnector({sourceId,request,proof,section:guideSection([from,to],id,basis),chunkId:id})).rejects.toThrow('connector_route_binding');
    await expect(routeConnector({sourceId:randomUUID(),request,proof,section,chunkId:id})).rejects.toThrow();
    await expect(routeConnector({sourceId,request,proof:{...proof,proofSha256:'f'.repeat(64)},section,chunkId:id})).rejects.toThrow();
  });
});

it('keeps an estimated parking explicitly bound to an accessible road in the proof',async()=>{
  const request={requestId:randomUUID(),point:p(0)};
  const run=(tags:Record<string,string>)=>estimateParking({sourceId,request,proof:evidence(request,{},network(tags))});
  expect((await run({highway:'residential'})).point).toBeTruthy();
  expect((await run({highway:'residential',motor_vehicle:'private'})).point).toBe(null);
});

/** One shard of straight two-point ways, all with the same tags (the fixture network() has a single L-shaped path). */
function waysNetwork(lines:ApproachCoordinate[][],tags:Record<string,string>={highway:'residential'}){
  const base=network(tags),shard:ApproachNetworkShard={...base.shards[0]!,edges:lines.map((coordinates,i)=>({edgeId:'way'+i,wayId:String(10+i),
    fromNode:String(100+2*i),toNode:String(101+2*i),nodeIds:[String(100+2*i),String(101+2*i)],coordinates,direction:'BOTH' as const,tags}))};
  const manifest:ApproachNetworkManifest={...base.manifest,shards:[{...base.manifest.shards[0]!,sha256:hash(shard),byteSize:Buffer.byteLength(canonicalValue(shard))}]};
  return {binding:{releaseId:shard.releaseId,manifestSha256:hash(manifest)},manifest,shards:[shard]};
}
describe('parking road check (user 2026-11-19: a parking 50 m into the forest "can be detected")',()=>{
  const check=(point:ApproachCoordinate,net:ReturnType<typeof network>|null,reviseMetres=100)=>{
    const request={requestId:randomUUID(),point};
    return checkParking({sourceId,request,proof:evidence(request,{},net),reviseMetres});
  };
  it('measures a parking beside a path as on a way, with no road to move it to',async()=>{
    const result=await check(p(5,5),network({highway:'path'}));
    expect(result.covered).toBe(true);expect(result.way).toEqual({metres:5,highway:'path'});expect(result.road).toBe(null);
  });
  it('names the nearest car-accessible road for a parking off every way',async()=>{
    const result=await check(p(40,-30),network({highway:'residential'}));
    expect(result.way).toEqual({metres:50,highway:'residential'});
    expect(result.road!.metres).toBe(50);expect(result.road!.highway).toBe('residential');
  });
  it('never moves a parking onto a road closed to cars, nor beyond the revision radius',async()=>{
    expect((await check(p(40,-30),network({highway:'residential',motor_vehicle:'no'}))).road).toBe(null);
    expect((await check(p(40,-30),network({highway:'track'}))).road).toBe(null);
    const far=await check(p(40,-150),network({highway:'residential'}));
    expect(far.way!.metres).toBeGreaterThan(100);expect(far.road).toBe(null);
  });
  it('leaves the choice open between two roads about as near on either side, but not between pieces of one road',async()=>{
    const sides=await check(p(0),waysNetwork([[p(-200,40),p(200,40)],[p(-200,-45),p(200,-45)]]));
    expect(sides.way!.metres).toBe(40);expect(sides.road).toBe(null);
    const split=await check(p(0),waysNetwork([[p(-200,40),p(10,40)],[p(10,40),p(200,40)]]));
    expect(split.road!.metres).toBe(40);expect(split.road!.point[1]).toBeCloseTo(p(0,40)[1],7);
  });
  it('knows nothing outside the network, refuses a proof without one, and checks only a point',async()=>{
    const outside=await check([-9,41],{...network(),shards:[]});
    expect(outside).toMatchObject({covered:false,way:null,road:null});
    await expect(check(p(5,5),null)).rejects.toThrow('parking_check_network_unavailable');
    const routed={requestId:randomUUID(),point:p(0),route:{from:p(0),to:p(10)}};
    await expect(checkParking({sourceId,request:routed,proof:{},reviseMetres:100})).rejects.toThrow('parking_check_binding');
  });
});

describe('guide approach connectors',()=>{
  const record=(kind:Parameters<typeof emptySourceFields>[0],name:string)=>({id:randomUUID(),fields:emptySourceFields(kind,name)});
  function approach(){
    const sector=record('SECTOR','Sector');
    sector.fields.spatial.footprint={type:'Polygon',coordinates:[[p(60,-10),p(100,-10),p(100,30),p(60,30),p(60,-10)]]};
    const parking=record('PARKING','Parking');parking.fields.spatial.point={type:'Point',coordinates:p(-30)};
    const one=record('PATH_SEGMENT','One'),two=record('PATH_SEGMENT','Two');
    one.fields.line={type:'LineString',coordinates:[p(-10),p(0)]};one.fields.pathSections=[guideSection([p(-10),p(0)],randomUUID(),basis)];
    two.fields.line={type:'LineString',coordinates:[p(0,1),p(30)]};two.fields.pathSections=[guideSection([p(0,1),p(30)],randomUUID(),basis)];
    const a=record('APPROACH','Approach');
    Object.assign(a.fields,{sectorId:sector.id,parkingId:parking.id,segmentIds:[one.id,two.id],
      sourceAccess:{minutes:null,metres:null,lineOrigin:null,guideEvidence:basis}});
    return {records:[sector,parking,one,two,a],sector,parking,one,two,a};
  }
  it('adds a parking, a join and a border connector, so the walk is continuous from parking to the sector',()=>{
    const f=approach(),result=finishGuideAccess({records:f.records,sectorId:f.sector.id});
    const ids=result.updated.find(u=>u.id===f.a.id)!.segmentIds,lines=new Map([...f.records,...result.added].map(r=>[r.id,r.fields.line?.coordinates]));
    expect(ids.length).toBe(5);expect(ids[1]).toBe(f.one.id);expect(ids[3]).toBe(f.two.id);
    expect(lines.get(ids[0]!)).toEqual([p(-30),p(-10)]);expect(lines.get(ids[2]!)).toEqual([p(0),p(0,1)]);
    expect(lines.get(ids[4]!)![0]).toEqual(p(30));
    for(const added of result.added)expect((added.fields.pathSections![0] as {path?:{classification:string}}).path!.classification).toBe('ESTIMATED_CONNECTOR');
    for(let i=1;i<ids.length;i++)expect(lines.get(ids[i]!)![0]).toEqual(lines.get(ids[i-1]!)!.at(-1));
    expect(result.access).toMatchObject({complete:true,missing:[]});
    expect(result.access.distances[f.a.id]!.basis).toBe('ESTIMATED_GEOMETRY');
  });
  it('measures the routed walk once its connectors are routed',()=>{
    const f=approach(),result=finishGuideAccess({records:f.records,sectorId:f.sector.id});
    f.a.fields.segmentIds=result.updated.find(u=>u.id===f.a.id)!.segmentIds;
    const records=[...f.records,...result.added],routed=records.find(r=>r.id===f.a.fields.segmentIds[0])!;
    const line=[p(-30),p(-20,5),p(-10)],first=routed.fields.pathSections![0] as {path:{classification:string}};
    routed.fields={...routed.fields,line:{type:'LineString',coordinates:line},
      pathSections:[{...first,coordinates:line,path:{...first.path,classification:'UNVERIFIED'}}]} as typeof routed.fields;
    const before=result.access.distances[f.a.id]!.metres!,after=recomputeAccess({records,sectorId:f.sector.id});
    expect(after.distances[f.a.id]!.metres!).toBeGreaterThan(before);expect(after.complete).toBe(true);
  });
});

describe('a routed walk with stubs to the mapped network (core 2.11.0)',()=>{
  // Altos Picos, 2026-11-21: the sector's printed point lies 88 m off the path, so its walk was one straight 390 m connector.
  const from=p(-300),to=p(0,88),id=randomUUID(),connector=guideSection([from,to],id,basis,true);
  const osm={sourceId:'openstreetmap',edition:'valhalla:'+graph,kind:'OSM' as const,permission:'UNKNOWN' as const,recordedAt:'2026-11-21T00:00:00Z'};
  const walk=[from,p(-290),p(-100),p(0),to];
  const joined=(s:ReturnType<typeof routedSections>)=>s.flatMap((x,i)=>x.coordinates.slice(i?1:0));
  it('splits a stub at each end off the network from the mapped walk, sharing the joining vertices',()=>{
    const s=routedSections(walk,{from:10,to:88},connector,osm);
    // A stub is the estimated connector itself over its own edge, backing included, as today's NO_ROUTE connector.
    expect(s.map(x=>[x.path!.classification,x.coordinates.length,x.backing??null])).toEqual(
      [['ESTIMATED_CONNECTOR',2,connector.backing??null],['UNVERIFIED',3,'OSM'],['ESTIMATED_CONNECTOR',2,connector.backing??null]]);
    expect(joined(s)).toEqual(walk);
    expect(s[1]!.path!.sources.map(x=>x.kind)).toEqual(['GUIDEBOOK','OSM']);
    expect(s[0]!.path!.sources.map(x=>x.kind)).toEqual(['GUIDEBOOK']);
    expect(s.every(x=>x.mode==='FREE'&&x.path!.segmentId===id)).toBe(true);
  });
  it('stubs only the end that is off the network',()=>{
    const s=routedSections(walk,{from:0,to:11},connector,osm);
    expect(s.map(x=>x.path!.classification)).toEqual(['UNVERIFIED','ESTIMATED_CONNECTOR']);
    expect(joined(s)).toEqual(walk);
  });
  it('without stubs is exactly the one routed section of today',()=>{
    for(const stubs of [undefined,{from:0,to:0}]){
      const s=routedSections(walk,stubs,connector,osm);
      expect(s).toHaveLength(1);
      expect(s[0]).toMatchObject({coordinates:walk,backing:'OSM',path:{segmentId:id,classification:'UNVERIFIED'}});
    }
  });
  it('never leaves the mapped walk without a span of its own',()=>{
    expect(()=>routedSections([from,p(-100),to],{from:5,to:5},connector,osm)).toThrow('route_stub_split');
  });
});
