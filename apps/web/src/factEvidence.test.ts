import {describe,it,expect} from 'vitest';
import type {FactWorkspace,ReviewFact} from '@topomare/rockingest-core';
import {addEvidence,emptyEvidence,evidenceChunks,pollDelay,withEvidence} from './factEvidence.js';

const citation=(pageId:string,sourceText='')=>({pageId,pageNumber:1,sourceText,imageUrl:null,locator:{},evidenceSha256:'e'.repeat(64)}) as ReviewFact['citation'];
const fact=(key:string)=>({key,field:'name',value:key,factSha256:'f'.repeat(64),citation:citation('p1'),sourceLocations:[]}) as unknown as ReviewFact;
const workspace={subjects:[{key:'s1',facts:[fact('a'),fact('b')]},{key:'s2',facts:[fact('c')]}]} as unknown as FactWorkspace;

describe('per-page evidence',()=>{
  it('overlays loaded citations and locations on the summary by fact key',()=>{
    const box={x:.1,y:.2,width:.3,height:.1};
    const cache=addEvidence(emptyEvidence('rev'),{subjects:[{key:'s1',facts:[
      {key:'a',citation:citation('p1','Quote'),supportingCitations:[],sourceLocations:[{pageId:'p1',pageNumber:1,boxes:[box],order:[.2,.1]}]},
      {key:'other-edition',citation:citation('p9'),supportingCitations:[],sourceLocations:[]}]}]},['s1']);
    const merged=withEvidence(workspace,cache);
    expect(merged.subjects[0]!.facts[0]!.sourceLocations![0]!.boxes).toEqual([box]);
    expect(merged.subjects[0]!.facts[0]!.citation.sourceText).toBe('Quote');
    expect(merged.subjects[0]!.facts[1]).toBe(workspace.subjects[0]!.facts[1]);
    expect(merged.subjects[1]).toBe(workspace.subjects[1]);
    expect(merged.subjects.flatMap(subject=>subject.facts).map(item=>item.key)).toEqual(['a','b','c']);
    expect(cache.subjects).toEqual(new Set(['s1']));
    expect(withEvidence(workspace,emptyEvidence())).toBe(workspace);
  });
  it('keeps requests short and polling proportionate to load time',()=>{
    expect(evidenceChunks(Array.from({length:250},(_,index)=>String(index))).map(chunk=>chunk.length)).toEqual([120,120,10]);
    expect(pollDelay(900)).toBe(15000);
    expect(pollDelay(17000)).toBe(68000);
  });
});
