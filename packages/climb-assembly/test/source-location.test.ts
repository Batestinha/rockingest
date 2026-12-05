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
  it('binds exact printed whereabouts without absorbing new grade or development facts',()=>{
    const input=branch('Upper wall'),base=input[0]!.rows[0]!;
    const add=(field:string,value:unknown,id:string)=>({...base,fact:{...base.fact,field,value,revisionId:id}});
    input[0]!.rows.unshift(add('location_description','Conflicting shelf','older-conflict'));
    input[0]!.rows.push(add('location_description','Upper wall','equal-location'),
      add('grade_system','FRENCH','new-grade'),add('record_information',{schemaVersion:1,history:[]},'new-history'),
      add('name','A route title','unrelated-name'));
    expect(sourceLocationHint(input)).toEqual({description:'Upper wall',evidenceIds:['reviewed-source-revision','equal-location']});
    const ancestor=[{kind:'ROUTE',rows:[add('subject_relation',{relation:'parent'},'parent-edge'),add('grade','6b','grade-row')]},
      {kind:'BOULDER',rows:[add('whereabouts','Beyond the river','ancestor-location'),add('name','Rock','name-row')]}];
    expect(sourceLocationHint(ancestor)).toEqual({description:'Beyond the river',evidenceIds:['parent-edge','ancestor-location']});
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
