import {it,expect} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import type {FactWorkspace,SourceFactSubject} from '@topomare/rockingest-core';
import {FactRows} from './FactRows.js';
import {publishPreferences} from './workspace-preferences.js';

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

it('names facts in plain words and offers direct approval and rejection',()=>{
  publishPreferences({language:'en',theme:'light'});
  const subject={key:'trikini',rowNumber:2,name:'Trikini',kind:'boulder_problem',section:'BIKINI',parentKey:null,
    facts:[{key:'trikini/grade',field:'grade',value:'6c+/7a',decision:'pending',ready:true,citation:{pageId:'page',sourceText:'Evidence',locator:{}}}]} as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[subject],pages:[],columns:[{letter:'a',field:'$subject'},{letter:'b',field:'grade'}]} as unknown as FactWorkspace;
  const render=(canSubmit:boolean)=>renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false}
    canReview canSubmit={canSubmit} reviewable={()=>true} onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} onApprove={()=>{}} onReject={()=>{}} expanded={new Set()} onExpand={()=>{}}/>);
  const markup=render(true);
  expect(markup).toContain('aria-label="Show evidence for Grade · Trikini"');
  expect(markup).toContain('aria-label="Approve Grade · Trikini"');
  expect(markup).toContain('aria-label="Reject Grade · Trikini"');
  expect(markup).not.toContain('fact-reference');
  expect(markup).toContain('1 to review');
  expect(render(false)).not.toContain('Approve Grade');
});
