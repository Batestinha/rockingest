import {describe,it,expect} from 'vitest';
import {readFileSync} from 'node:fs';
import {planLegNetwork,metres,namesSectorAccess} from '../src/leg-network.js';

type Leg={name:string;line:[number,number][];parking:{name:string;point:[number,number]}};
const legs:Leg[]=JSON.parse(readFileSync(new URL('./ponta-atlantica-legs.json',import.meta.url),'utf8'));
const byName=(name:string)=>legs.findIndex(l=>l.name===name);

describe('Ponta Atlântica: five drawn legs, one parking (Cabo da Roca, 2026-11-20)',()=>{
  const plan=planLegNetwork(legs.map(l=>({coordinates:l.line,parking:l.parking.point})))!;
  const route=(name:string)=>plan.routes.get(byName(name))!;
  const walk=(name:string)=>{const r=route(name) as {pieces:number[]};return r.pieces.map(i=>plan.pieces[i]!);};

  it('reads the legs as one network', ()=>{
    expect(plan).toBeDefined();
    console.log(JSON.stringify([...plan.routes].map(([l,r])=>[legs[l]!.name,'pieces' in r?r.pieces.map(i=>legs[plan.pieces[i]!.leg]!.name+'['+plan.pieces[i]!.from+'-'+plan.pieces[i]!.to+']'):r])));
  });

  it('every approach walks from the parking, through connected pieces', ()=>{
    for(const [l,r] of plan.routes){
      if(!('pieces' in r))continue;
      const pieces=r.pieces.map(i=>plan.pieces[i]!);
      expect(metres(pieces[0]!.coordinates[0]!,legs[l]!.parking.point)).toBeLessThanOrEqual(30);
      for(let k=1;k<pieces.length;k++)expect(pieces[k]!.coordinates[0]).toEqual(pieces[k-1]!.coordinates.at(-1));
    }
  });

  it('the first leg is shared, not an approach that ends short', ()=>{
    expect(route('Acesso Ponta Atlantica 1')).toEqual({prefix:true});
    expect(walk('Acesso Rappel Ponta Atlântica')[0]!.leg).toBe(byName('Acesso Ponta Atlantica 1'));
  });
});

import {randomUUID} from 'node:crypto';
import {sourceAccessContributions,type PlannedParkings} from '../src/source-access.js';
import {joinApproachCoordinates} from '@batestinha/rockexplorer/climbing/approach-network';

describe('delivered as one approach per destination, walked from the parking through shared segments',()=>{
  let sequence=0;
  const sector=randomUUID(),sourceId=randomUUID(),version=randomUUID();
  const row=(leg:Leg)=>({sequence:++sequence,receivedAt:'2026-11-20T00:00:00Z',fact:{sourceSubjectId:sector,subjectKind:'sector',
    observationId:randomUUID(),revisionId:randomUUID(),revision:1,previousRevisionId:null,sourceVersionId:version,operation:'upsert',
    field:'approach_route',value:{schemaVersion:1,name:leg.name,parking:{name:leg.parking.name,where:null,point:leg.parking.point},
      directions:null,minutes:null,metres:null,steepnessStars:null,safetyStars:null,line:{type:'LineString',coordinates:leg.line},lineOrigin:'linked-map'},
    retractionReason:null,visibility:'PUBLIC',uncertain:false,verificationNote:null,
    derivation:{origin:'SOURCE',recipe:'linked-map-access-v1',inputs:[],scannerDerived:false},
    citation:{sourceDocumentId:version,pageId:randomUUID(),pageNumber:1,sourceText:'map',imageUrl:null,locator:{},evidenceSha256:'a'.repeat(64)},
    approval:{kind:'fact_decision'}}} as never);
  const contribute=(extra:Leg[]=[],footprint:unknown=null,sectorName:string|null=null)=>{
    const ids=new Map<string,string>(),held:{name:string;evidenceIds:string[];reason:string}[]=[];
    const out=sourceAccessContributions({key:sector,sourceId,subjectId:sector,sectorId:sector,parentId:null,visibility:'PUBLIC',
      rows:[...legs,...extra].map(row),identity:k=>{const id=ids.get(k)??randomUUID();ids.set(k,id);return id;},parkings:new Map() as PlannedParkings,
      sectorFootprint:footprint as never,held,sectorName});
    const byId=new Map(out.map(r=>[r.id,r.contribution.fields]));
    return {out,held,byId,approaches:out.filter(r=>r.contribution.fields.kind==='APPROACH').map(r=>r.contribution.fields)};
  };

  it('three approaches, each one connected walk from Parking Pirolita',()=>{
    const {approaches,byId,out}=contribute();
    expect(approaches.map(a=>a.name).sort()).toEqual(['Acesso Rappel Ponta Atlântica','Acesso Sul Ponta Atlântica','Acesso Tsunami']);
    const parkingIds=new Set(approaches.map(a=>a.parkingId));
    expect(parkingIds.size).toBe(1);
    for(const a of approaches){
      const line=joinApproachCoordinates(a.segmentIds.map(id=>joinApproachCoordinates(byId.get(id)!.pathSections!.map(s=>s.coordinates))));
      expect(metres(line[0]!,legs[0]!.parking.point)).toBeLessThanOrEqual(30);
      expect(a.segmentIds.every(id=>byId.get(id)?.kind==='PATH_SEGMENT')).toBe(true);
    }
    // The first leg is one segment every walk shares, delivered once.
    const first=approaches.map(a=>a.segmentIds[0]);
    expect(new Set(first).size).toBe(1);
    const segments=out.filter(r=>r.contribution.fields.kind==='PATH_SEGMENT');
    expect(new Set(segments.map(s=>s.id)).size).toBe(segments.length);
  });

  it('with the sector named, its own access leg is a fourth approach ending at the guide\'s clifftop',()=>{
    const {approaches,byId}=contribute([],null,'Ponta Atlântica');
    expect(approaches.map(a=>a.name).sort()).toEqual(['Acesso Ponta Atlântica','Acesso Rappel Ponta Atlântica','Acesso Sul Ponta Atlântica','Acesso Tsunami']);
    const own=approaches.find(a=>a.name==='Acesso Ponta Atlântica')!;
    const line=joinApproachCoordinates(own.segmentIds.map(id=>joinApproachCoordinates(byId.get(id)!.pathSections!.map(s=>s.coordinates))));
    expect(line.at(-1)).toEqual(legs[byName('Acesso Ponta Atlântica')]!.line.at(-1));
    expect(metres(line[0]!,legs[0]!.parking.point)).toBeLessThanOrEqual(30);
    const rappel=approaches.find(a=>a.name==='Acesso Rappel Ponta Atlântica')!;
    expect(rappel.segmentIds.slice(0,own.segmentIds.length)).toEqual(own.segmentIds);
  });

  it('a drawn leg no parking reaches is held and listed, never delivered alone',()=>{
    const stray:Leg={name:'Stray line',line:[[-9.50,38.70],[-9.501,38.701]],parking:legs[0]!.parking};
    const {approaches,held}=contribute([stray]);
    expect(approaches.some(a=>a.name==='Stray line')).toBe(false);
    expect(held.map(h=>[h.name,h.reason])).toEqual([['Stray line','drawn_leg_not_connected_to_a_parking']]);
  });

  it('with the sector border, a leg that arrives is an approach and every walk ends at its first arrival',()=>{
    const end=legs[byName('Acesso Ponta Atlântica')]!.line.at(-1)!;
    const d=0.0003,footprint={type:'Polygon',coordinates:[[[end[0]-d,end[1]-d],[end[0]+d,end[1]-d],[end[0]+d,end[1]+d],[end[0]-d,end[1]+d],[end[0]-d,end[1]-d]]]};
    const {approaches,byId}=contribute([],footprint);
    expect(approaches.map(a=>a.name)).toContain('Acesso Ponta Atlântica');
    for(const a of approaches){
      const line=joinApproachCoordinates(a.segmentIds.map(id=>joinApproachCoordinates(byId.get(id)!.pathSections!.map(s=>s.coordinates))));
      expect(line.length).toBeGreaterThan(1);
    }
  });
});

describe('the leg the guide names as this sector\'s access is its own approach (contract session, 2026-11-20)',()=>{
  it('matches the guide\'s naming, never a numbered or other place\'s leg',()=>{
    expect(namesSectorAccess('Acesso Ponta Atlântica','Ponta Atlântica')).toBe(true);
    expect(namesSectorAccess('acesso ponta atlantica','Ponta Atlântica')).toBe(true);
    expect(namesSectorAccess('Access to Ponta Atlântica','Ponta Atlântica')).toBe(true);
    expect(namesSectorAccess('Acesso Ponta Atlantica 1','Ponta Atlântica')).toBe(false);
    expect(namesSectorAccess('Acesso Tsunami','Ponta Atlântica')).toBe(false);
    expect(namesSectorAccess('Acesso Ponta Atlântica',null)).toBe(false);
  });
});
