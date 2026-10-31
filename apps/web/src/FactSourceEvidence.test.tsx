import {it,expect,vi} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import type {FactWorkspace,ReviewFact,SourceFactSubject} from '@topomare/rockingest-core';
import {t} from './i18n.js';
import {FactSourceEvidence} from './FactSourceEvidence.js';

// The hoisted icon package uses another React copy in the SSR test runner.
vi.mock('lucide-react',()=>Object.fromEntries(['ZoomIn','ZoomOut','ScanLine','RotateCcw','RotateCw','Focus','Maximize','FileText','Ellipsis'].map(name=>[name,()=>null])));

it('defers unrelated evidence-page controls until a fact needs them',()=>{
  const pages=Array.from({length:600},(_,index)=>({id:`page-${index}`,pageNumber:index+1,text:'Captured text',imageUrl:null,sourceUrl:null}));
  const citation={pageId:'page-0',pageNumber:1,sourceText:'Quote',imageUrl:null,locator:{}};
  const fact={key:'fact',field:'description',value:'Value',citation,supportingCitations:[{...citation,pageId:'page-9',pageNumber:10}]} as ReviewFact;
  const subject={key:'subject',name:'Subject',facts:[fact]} as SourceFactSubject;
  const workspace={scope:'summary',subjects:[subject],pages} as unknown as FactWorkspace;
  const render=(active?:SourceFactSubject)=>renderToStaticMarkup(<FactSourceEvidence workspace={workspace} pageIds={pages.map(page=>page.id)}
    subject={active} memory={{views:new Map(),pages:new Map()}}/>);
  expect(render()).not.toContain(t('Page {0}',10));
  expect(render()).not.toContain(t('Page {0}',600));
  expect(render(subject)).toContain(t('Page {0}',10));
  expect(render(subject)).not.toContain(t('Page {0}',600));
});
