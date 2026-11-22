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

// User rule 2026-11-22 (e7 in the user's stead): only the climb's own rock or sector lends it whereabouts.
describe('inherited whereabouts',()=>{
  let seq=0;
  const row=(field:string,value:unknown,revisionId=`rev-${++seq}`)=>({sequence:++seq,receivedAt:'2026-11-22T00:00:00Z',
    fact:{operation:'upsert',field,value,revisionId,uncertain:false}} as CurrentSourceFact);
  const at=(kind:string,...rows:CurrentSourceFact[])=>({kind,rows});
  const areaText='Stretching from the southern Espinhaço region down to Baía das Caixas';
  it('never takes an area or region description; their names still say where the climb is',()=>{
    const hint=sourceLocationHint([at('PROBLEM'),at('SECTOR',row('name','Placa')),
      at('AREA',row('name','Casa da Pirolita'),row('location_description',areaText)),at('REGION',row('name','Sintra'),row('whereabouts','Inside the PNSC'))]);
    expect(hint?.description).toBe('Placa → Casa da Pirolita → Sintra');
  });
  it('takes the nearest description of its own rock or sector, and a climb\'s own first',()=>{
    expect(sourceLocationHint([at('PROBLEM'),at('BOULDER',row('location_description','Junto ao trilho')),at('AREA',row('location_description',areaText))])?.description)
      .toBe('Junto ao trilho');
    expect(sourceLocationHint([at('ROUTE'),at('CLIFF'),at('SECTOR',row('location_description','Face norte, por baixo do farol'))])?.description)
      .toBe('Face norte, por baixo do farol');
    expect(sourceLocationHint([at('PROBLEM',row('location_description','No topo')),at('SECTOR',row('location_description','Placa'))])?.description).toBe('No topo');
  });
  it('gives a rock only its sector\'s description',()=>{
    expect(sourceLocationHint([at('BOULDER'),at('SECTOR',row('location_description','Entre pinheiros')),at('AREA',row('location_description',areaText))])?.description)
      .toBe('Entre pinheiros');
    expect(sourceLocationHint([at('BOULDER'),at('AREA',row('location_description',areaText))])).toBeUndefined();
  });
});
