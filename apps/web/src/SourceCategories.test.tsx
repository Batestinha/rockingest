import {describe,it,expect,vi,afterEach} from 'vitest';
import {renderToStaticMarkup} from 'react-dom/server';
import {CategoryBadges,CategoryFilter,categoryFilterKey,savedCategoryFilter,sameCategories} from './SourceCategories.js';
import type {SourceCategory} from '@topomare/rockingest-core';
import {publishPreferences} from './workspace-preferences.js';

const category:SourceCategory={id:'33333333-3333-4333-8333-333333333333',name:'Climbing clubs',description:'',position:7,archived:false,revision:1};
afterEach(()=>{vi.unstubAllGlobals();publishPreferences({language:'pt'});});
describe('data-driven source categories',()=>{
  it('renders a new category by its supplied name in filters and badges',()=>{
    const badge=renderToStaticMarkup(<CategoryBadges categories={[category]} ids={[category.id]}/>);
    const filter=renderToStaticMarkup(<CategoryFilter categories={[category]} counts={{[category.id]:4}} total={8} value={category.id} onChange={()=>{}}/>);
    expect(badge).toContain('Climbing clubs');expect(filter).toContain('Climbing clubs (4)');expect(filter).not.toContain(category.id);
  });
  it.each([['en','archived'],['pt','arquivada']] as const)('keeps archived names visible in %s', (language,suffix)=>{
    publishPreferences({language});
    expect(renderToStaticMarkup(<CategoryBadges categories={[{...category,archived:true}]} ids={[category.id]}/>)).toContain(`Climbing clubs (${suffix})`);
  });
  it('remembers a different category selection in each processing state',()=>{
    const store=new Map([[categoryFilterKey('processing'),category.id],[categoryFilterKey('ready_for_review'),'uncategorised']]);
    vi.stubGlobal('localStorage',{getItem:(key:string)=>store.get(key)??null});
    expect(savedCategoryFilter('processing')).toBe(category.id);expect(savedCategoryFilter('ready_for_review')).toBe('uncategorised');
    expect(savedCategoryFilter('reviewed')).toBe('all');expect(sameCategories(['one','two'],['two','one'])).toBe(true);
  });
});
