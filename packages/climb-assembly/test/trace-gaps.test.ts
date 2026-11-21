import {createHash,randomUUID} from 'node:crypto';
import {describe,it,expect,vi} from 'vitest';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import type {ApproachCoordinate} from '@batestinha/rockexplorer/climbing/approach-network';
import type {ApproachEvidenceRequest,ApproachEvidenceV2} from '@batestinha/rockexplorer/climbing/approach-evidence';

// Core 2.11.0's compareGuideTraceWithGaps (a2's contract, rockexplorer bd5dac7), stood in for until it is vendored: the
// sections are today's answer, the gaps whatever the test sets.
const state=vi.hoisted(()=>({gaps:[] as {first:number;last:number;reason:string}[],calls:[] as unknown[]}));
vi.mock('@batestinha/rockexplorer/climbing/guide-access',async importOriginal=>{
  const actual=await importOriginal<typeof import('@batestinha/rockexplorer/climbing/guide-access')>();
  return {...actual,compareGuideTraceWithGaps:(...args:Parameters<typeof actual.compareGuideTrace>&[unknown?])=>{
    state.calls.push(args[4]);
    return {sections:actual.compareGuideTrace(args[0],args[1],args[2],args[3]),gaps:state.gaps};
  }};
});
const {alignGuideSection}=await import('../src/approach-routing.js');
const {guideSection}=await import('@batestinha/rockexplorer/climbing/guide-access');

const hash=(v:unknown)=>createHash('sha256').update(canonicalValue(v)).digest('hex');
const p=(x:number,y=0):ApproachCoordinate=>[-8+x/85_180,40+y/111_195];
const graph='9'.repeat(64),sourceId=randomUUID();
const basis={sourceId,edition:randomUUID(),recordedAt:'2026-11-14T00:00:00Z',evidenceId:randomUUID()};
function evidence(request:ApproachEvidenceRequest,answer:Partial<ApproachEvidenceV2>){
  const issued=Date.now(),unsigned={schemaVersion:2,contract:'rocksuite.approach-evidence.v2',sourceId,request,issuedAt:new Date(issued).toISOString(),
    expiresAt:new Date(issued+60_000).toISOString(),...answer,authoredSections:[],network:null};
  return {...unsigned,proofSha256:hash(unsigned)};
}

describe('a compared stretch names why each gap stays the guide drawing (rules 7)',()=>{
  const trace=[p(0,2),p(0,18),p(60,20)],chunkId=randomUUID(),section=guideSection(trace,chunkId,basis);
  const request={requestId:randomUUID(),point:trace.at(-1)!,trace};
  const proof=evidence(request,{coverage:'INSIDE',graphSha256:graph,trace:{status:'NO_MATCH',valhallaErrorCode:171}});
  it('writes the gaps core gives, asking it to bridge gaps between network pieces',async()=>{
    state.gaps=[{first:0,last:2,reason:'OFF_NETWORK'}];
    const result=await alignGuideSection({sourceId,request,proof,section,chunkId,first:0,last:2});
    expect(result.comparison).toMatchObject({mode:'TRACE',outcome:'GUIDEBOOK',gaps:[{first:0,last:2,reason:'OFF_NETWORK'}]});
    expect(state.calls.at(-1)).toEqual({bridges:true});
  });
  it('omits the field when there are none (the owner reads `gaps ?? []`)',async()=>{
    state.gaps=[];
    const result=await alignGuideSection({sourceId,request,proof,section,chunkId,first:0,last:2});
    expect(result.comparison).not.toHaveProperty('gaps');
  });
});
