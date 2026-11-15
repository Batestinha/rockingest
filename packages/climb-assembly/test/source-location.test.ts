import {describe,expect,it} from 'vitest';
import {sourceLocationHint} from '../src/source-location.js';
import type {CurrentSourceFact} from '../src/source-record.js';

const qualified={type:'source_alternatives',value:'The rock with problem 11 at the coastal beach',
  alternatives:[],explanation:'The guide establishes the beach, but not the exact position of this rock.'};
const branch=(value:unknown)=>[{kind:'BOULDER',rows:[{sequence:1,receivedAt:'2026-11-15T00:00:00Z',fact:{
  operation:'upsert',field:'location_description',value,revisionId:'reviewed-source-revision',uncertain:true,
}} as CurrentSourceFact]}];

describe('qualified source whereabouts',()=>{
  it('preserves the verified location and its complete qualification without creating coordinates',()=>{
    const input=branch(qualified),before=structuredClone(input),hint=sourceLocationHint(input);
    expect(hint).toEqual({description:qualified.value+'\n'+qualified.explanation,evidenceIds:['reviewed-source-revision']});
    expect(input).toEqual(before);
  });
  it('does not choose between alternatives or use empty or unexplained whereabouts',()=>{
    for(const value of [{...qualified,alternatives:[{value:'Another beach'}]},
      {...qualified,explanation:''},{...qualified,value:' '},{...qualified,value:null}])
      expect(sourceLocationHint(branch(value))).toBeUndefined();
  });
  it('never truncates away a location qualification',()=>{
    expect(sourceLocationHint(branch({...qualified,explanation:'x'.repeat(4000)}))).toBeUndefined();
  });
});
