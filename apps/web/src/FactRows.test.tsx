import {it,expect,vi} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import type {FactWorkspace,SourceFactSubject} from '@topomare/rockingest-core';
import {FactRows} from './FactRows.js';
import {publishPreferences} from './workspace-preferences.js';

vi.mock('lucide-react',()=>({ChevronDown:()=>null,ChevronUp:()=>null}));

it('shows every field of a large subject without a nested pager',()=>{
  const subject={key:'area',rowNumber:1,name:'Area',kind:'area',section:'area',parentKey:null,
    facts:Array.from({length:100},(_,index)=>({key:`fact-${index}`,field:'description',value:`Passage ${index}`,
      decision:'pending',ready:true,citation:{pageId:'page',sourceText:'Evidence',locator:{}}}))} as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[subject],pages:[],columns:[]} as unknown as FactWorkspace;
  const markup=renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false}
    canReview reviewable={()=>true} onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} expanded={new Set()} onExpand={()=>{}}/>);
  expect(markup.match(/data-fact-key=/gu)).toHaveLength(100);
  expect(markup).not.toContain('fact-field-pagination');
});

it('names facts in plain words and offers direct approval and rejection',()=>{
  publishPreferences({language:'en',theme:'light'});
  const subject={key:'trikini',rowNumber:2,name:'Trikini',kind:'boulder_problem',section:'BIKINI',parentKey:null,
    facts:[{key:'trikini/grade',field:'grade',value:'6c+/7a',decision:'pending',ready:true,citation:{pageId:'page',sourceText:'Evidence',locator:{}}}]} as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[subject],pages:[],columns:[{letter:'a',field:'$subject'},{letter:'b',field:'grade'}]} as unknown as FactWorkspace;
  const render=(canSubmit:boolean)=>renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false}
    canReview canSubmit={canSubmit} reviewable={()=>true} onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} onApprovePlace={()=>{}} onReject={()=>{}} expanded={new Set()} onExpand={()=>{}}/>);
  const markup=render(true);
  expect(markup).toContain('aria-label="Show evidence for Grade · Trikini"');
  expect(markup).toContain('aria-label="Approve Trikini"');
  expect(markup).toContain('aria-label="Reject Grade · Trikini"');
  expect(markup).not.toContain('fact-reference');
  expect(renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false} canReview reviewable={()=>true} onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} expanded={new Set()} onExpand={()=>{}}/>)).toContain('1 to review');
  expect(render(false)).not.toContain('Approve Grade');
});

it('keeps bookkeeping out of the way and approves a boulder with its problems',()=>{
  publishPreferences({language:'en',theme:'light'});
  const citation={pageId:'page',sourceText:'Evidence',locator:{}};
  const fact=(subject:string,field:string,value:unknown,extra={})=>({key:`${subject}/${field}`,field,value,decision:'pending',ready:true,citation,...extra});
  const boulder={key:'b',rowNumber:1,name:'Boulder G',kind:'boulder',section:'S',parentKey:null,facts:[fact('b','name','Boulder G'),fact('b','source_label','G'),
    fact('b','map_position',{label:'G'}),fact('b','subject_relation',{relation:'parent'})]} as unknown as SourceFactSubject;
  const problem={key:'p',rowNumber:2,name:'Ritual',kind:'problem',section:'S',parentKey:'b',facts:[fact('p','name','Ritual'),fact('p','grade','6b')]} as unknown as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[boulder,problem],pages:[],columns:[]} as unknown as FactWorkspace;
  const render=(expanded:Set<string>)=>renderToStaticMarkup(<FactRows workspace={workspace} subjects={[boulder,problem]} selected={[]} busy={false} canReview canSubmit
    reviewable={()=>true} onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} onApprovePlace={()=>{}} expanded={expanded} onExpand={()=>{}}/>);
  const closed=render(new Set());
  expect(closed).not.toContain('data-field="source_label"');
  expect(closed).not.toContain('data-field="map_position"');
  expect(closed).toContain('Approve with 1 problem');
  expect(render(new Set(['b']))).toContain('data-field="map_position"');
});

it('shows a bookkeeping fact that a check questioned',()=>{
  const uncertain={key:'b/label',field:'source_label',value:'G',decision:'pending',ready:true,uncertain:true,citation:{pageId:'page',sourceText:'',locator:{}}};
  const subject={key:'b',rowNumber:1,name:'B',kind:'boulder',section:'S',parentKey:null,facts:[uncertain]} as unknown as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[subject],pages:[],columns:[]} as unknown as FactWorkspace;
  expect(renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false} canReview reviewable={()=>true} onSelect={()=>{}}
    onFocus={()=>{}} onEdit={()=>{}} expanded={new Set()} onExpand={()=>{}}/>)).toContain('data-field="source_label"');
});

it('names a climbing discipline instead of showing its data keys',()=>{
  const subject={key:'s',rowNumber:1,name:'Sadhu Guru',kind:'problem',section:'S',parentKey:null,
    facts:[{key:'s/d',field:'climbing_discipline',value:{disciplines:['bouldering']},decision:'approved',ready:true,citation:{pageId:'page',sourceText:'',locator:{}}}]} as unknown as SourceFactSubject;
  const workspace={sourceId:'source',subjects:[subject],pages:[],columns:[]} as unknown as FactWorkspace;
  const render=()=>renderToStaticMarkup(<FactRows workspace={workspace} subjects={[subject]} selected={[]} busy={false} canReview={false} reviewable={()=>false}
    onSelect={()=>{}} onFocus={()=>{}} onEdit={()=>{}} expanded={new Set()} onExpand={()=>{}}/>);
  publishPreferences({language:'en',theme:'light'});
  expect(render()).toContain('>Bouldering</div>');
  expect(render()).not.toContain('Disciplines');
  publishPreferences({language:'pt',theme:'light'});
  expect(render()).toContain('>Bloco</div>');
  publishPreferences({language:'en',theme:'light'});
});
