import {it,expect} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import type {FactWorkspace,SourceFactSubject} from '@topomare/rockingest-core';
import {FactRows} from './FactRows.js';

it('bounds fields within a large subject while preserving every field in its pagination',()=>{
  const subject={key:'area',rowNumber:1,name:'Area',kind:'area',section:'area',parentKey:null,
    facts:Array.from({length:100},(_,index)=>({key:`fact-${index}`,field:'description',value:`Passage ${index}`,
      decision:'pending',ready:true,citation:{pageId:'page',sourceText:'Evidence',locator:{}}}))} as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[subject],pages:[],columns:[]} as unknown as FactWorkspace;
  const markup=renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false}
    canReview reviewable={()=>true} onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} expanded={new Set()} onExpand={()=>{}}/>);
  expect(markup.match(/data-fact-key=/gu)).toHaveLength(12);
  expect(markup).toContain('100');
  expect(markup).toContain('fact-field-pagination');
  expect(subject.facts).toHaveLength(100);
});
