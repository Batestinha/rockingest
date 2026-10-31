import {reviewSubjectWindow} from './reviewCounts.js';
import {describe,it,expect} from 'vitest';
import {reviewPageGroups,type FactWorkspace,type ReviewFact,type SourceFactSubject} from '@topomare/rockingest-core';
import {collapsedFactCount,filterReviewSubjects,reviewCounts,rowIdentity} from './reviewCounts.js';

const fact=(key:string,field:string,page=1,extra:Partial<ReviewFact>={})=>({key,field,value:key,ready:true,decision:'pending',
  citation:{pageId:`page-${page}`},...extra}) as ReviewFact;
const subject=(key:string,facts:ReviewFact[],parentKey:string|null=null)=>({key,name:key,kind:'problem',section:'boulder',parentKey,facts}) as SourceFactSubject;
const filters={section:'all',information:'all',query:'',needsReview:true};

describe('review counts and discoverability',()=>{
  it('accounts for each field on its source page without counting repeated ancestor headings as subjects with facts',()=>{
    const boulder=subject('Boulder A',[fact('Boulder A','name'),fact('position','map_position',2)]);
    const climb=subject('Problem 1',[fact('Problem 1','name',3),fact('6b','grade',3),fact('photo line','topo_line',3),fact('map line','topo_line',2)],boulder.key);
    const workspace={subjects:[boulder,climb],pages:[1,2,3].map(n=>({id:`page-${n}`,pageNumber:n}))} as FactWorkspace;
    const groups=reviewPageGroups(workspace);
    expect(reviewCounts(workspace.subjects)).toEqual({facts:6,subjects:2,readyFacts:6,readySubjects:2,context:0});
    expect(groups.map(group=>reviewCounts(group.subjects).facts)).toEqual([1,2,3]);
    expect(reviewCounts(groups[2]!.subjects)).toEqual({facts:3,subjects:1,readyFacts:3,readySubjects:1,context:1});
    expect(new Set(groups.flatMap(group=>group.subjects.flatMap(s=>s.facts.map(f=>f.key)))).size).toBe(6);
  });
  it('keeps reviewed and unverified fields out of Needs review and keeps nonmatching ancestors out of bulk selection',()=>{
    const parent=subject('Boulder A',[fact('Boulder A','name')]);
    const child=subject('Problem 1',[fact('Problem 1','name',1,{decision:'approved'}),fact('6b','grade'),
      fact('note','description',1,{ready:false}),fact('fixed','access',1,{decision:'corrected'}),fact('bad','hazard',1,{decision:'rejected'})],parent.key);
    const rows=filterReviewSubjects([parent,child],{...filters,query:'Problem 1'});
    expect(rows.map(row=>row.key)).toEqual(['Boulder A','Problem 1']);
    expect(rows[0]!.facts).toEqual([]);
    expect(rows[1]!.facts.map(f=>f.key)).toEqual(['6b','fixed']);
    expect(reviewCounts(rows)).toEqual({facts:2,subjects:1,readyFacts:2,readySubjects:1,context:1});
    const all=filterReviewSubjects([parent,child],{...filters,needsReview:false});
    expect(reviewCounts(all).facts).toBe(6);
    expect(reviewCounts(filterReviewSubjects([parent,child],{...filters,information:'grade'})).facts).toBe(1);
  });
  it('counts collapsed fields separately from the name already displayed in the row heading',()=>{
    const row=subject('Problem 1',[fact('Problem 1','name'),fact('6b','grade'),fact('Boulder A','parent'),fact('1','source_label'),fact('**','quality')]);
    expect(rowIdentity(row)?.key).toBe('Problem 1');
    expect(reviewCounts([row]).facts).toBe(5);
    expect(collapsedFactCount([row],new Set())).toBe(3);
    expect(collapsedFactCount([row],new Set([row.key]))).toBe(0);
  });
});

it('pages a large nested hierarchy without duplicating parent facts or losing children',()=>{
  const parent=subject('parent',[fact('parent','name')]);
  const children=Array.from({length:47},(_,index)=>subject(`child-${index}`,[fact(`grade-${index}`,'grade')],parent.key));
  const all=[parent,...children];
  const windows=[1,2,3].map(page=>reviewSubjectWindow(all,page));
  expect(windows.map(rows=>reviewCounts(rows).subjects)).toEqual([20,20,8]);
  expect(windows[1]![0]!.key).toBe('parent');
  expect(windows[1]![0]!.facts).toEqual([]);
  expect(windows.flatMap(rows=>rows.flatMap(row=>row.facts.map(f=>f.key)))).toEqual(all.flatMap(row=>row.facts.map(f=>f.key)));
});
