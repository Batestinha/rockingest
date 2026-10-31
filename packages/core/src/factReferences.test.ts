import assert from 'node:assert/strict';
import test from 'node:test';
import {columnLetter,factReference,promptMentions,reviewPageGroups,withSubjectAncestors} from './factReferences.js';
import type {FactWorkspace,SourceFactSubject} from './processing.js';

const row=(key:string,pages:number[],rowNumber:number)=>({key,rowNumber,name:key,facts:pages.map((page,index)=>({key:`${key}/${index}`,
  field:index?'grade':'name',citation:{pageId:`page-${page}`},sourceLocations:[{pageId:`page-${page}`}]}))}) as SourceFactSubject;
const workspace=(subjects:SourceFactSubject[])=>({subjects,columns:[{letter:'a',field:'$subject'},{letter:'b',field:'name'},{letter:'c',field:'grade'}],
  pages:[5,3,1,4,2].map(page=>({id:`page-${page}`,pageNumber:page}))}) as FactWorkspace;
test('page order includes empty pages and merges crossing and overlapping evidence without duplicating rows',()=>{
  const data=workspace([row('first',[2,3],1),row('overlap',[3,4],2),row('last',[5],3)]);
  const groups=reviewPageGroups(data);
  assert.deepEqual(groups.map(group=>group.pageNumbers),[[1],[2,3,4],[5]]);
  assert.deepEqual(groups.map(group=>group.subjects.map(subject=>subject.key)),[[],['first','overlap'],['last']]);
  assert.deepEqual(groups.flatMap(group=>group.subjects.map(subject=>subject.rowNumber)),[1,2,3]);
  const unlocated=row('old',[99],4);data.subjects.push(unlocated);
  assert.equal(reviewPageGroups(data).at(-1)?.key,'unlocated');
  assert.equal(reviewPageGroups(data).at(-1)?.subjects[0],unlocated);
});
test('letters extend after z and mentions distinguish rows, subjects and populated cells',()=>{
  assert.deepEqual([0,25,26,27,51,52].map(columnLetter),['a','z','aa','ab','az','ba']);
  const data=workspace([row('one',[2,2],1),row('two',[3],2)]);
  assert.equal(factReference(data,'@1')?.facts.length,2);
  assert.deepEqual(factReference(data,'@1a')?.facts,[]);
  assert.equal(factReference(data,'@1c')?.facts[0]?.field,'grade');
  assert.equal(factReference(data,'@2c'),null);
  assert.equal(factReference(data,'@9'),null);
  data.subjects[0]!.facts.push({...data.subjects[0]!.facts[1]!,key:'another-grade'});
  assert.equal(factReference(data,'@1c')?.facts.length,2);
  assert.deepEqual(promptMentions('Compare @1, (@2B), @2b and @27aa. Ignore name@3.com and @@4.'),['@1','@2b','@27aa']);
});
test('explicit web place groups use exact page membership without swallowing intervening pages',()=>{
  const data=workspace([{...row('one',[1,5],1),groupKey:'place'}, {...row('two',[3],2),groupKey:'other'}]);
  data.reviewGroups=[{key:'place',title:'Guincho',pageIds:['page-5','page-1'],order:0},
    {key:'other',title:'Other place',pageIds:['page-2','page-3','page-4'],order:1}];
  const groups=reviewPageGroups(data);
  assert.deepEqual(groups.map(g=>g.pageIds),[['page-5','page-1'],['page-2','page-3','page-4']]);
  assert.deepEqual(groups.map(g=>g.subjects.map(s=>s.key)),[['one'],['two']]);
});
test('a problem keeps its boulder context when filtered or shown on a continuation page',()=>{
  const boulder={...row('Boulder S',[1],1),kind:'boulder',parentKey:null};
  const logical={...row('Logical Progression',[2],2),kind:'problem',parentKey:boulder.key};
  const traseiro={...row('Traseiro',[2],3),kind:'problem',parentKey:boulder.key};
  const data=workspace([boulder,logical,traseiro]);
  assert.deepEqual(withSubjectAncestors([logical],data.subjects).map(s=>s.key),['Boulder S','Logical Progression']);
  const second=reviewPageGroups(data).find(group=>group.key==='page-2')!;
  assert.deepEqual(second.subjects.map(s=>s.key),['Boulder S','Logical Progression','Traseiro']);
  assert.deepEqual(second.subjects[0]?.facts,[],'ancestor is context, not a duplicate approval target');
  assert.deepEqual(second.pageNumbers,[2]);
});
test('hierarchical website entries stay with their constructed page and captured components',()=>{
  const boulder={...row('Boulder',[1],1),parentKey:null};
  const problem={...row('Moedinhas',[1,5],2),parentKey:boulder.key};
  const unrelated={...row('Other',[3],3),parentKey:null};
  const data=workspace([boulder,problem,unrelated]);
  data.reviewGroups=[{key:'web',title:'Constructed boulder page',pageIds:['page-1','page-5'],order:1},
    {key:'other',title:'Other page',pageIds:['page-3'],order:2}];
  const groups=reviewPageGroups(data);
  assert.equal(groups.length,2);
  assert.deepEqual(groups[0]?.subjects.map(s=>s.key),['Boulder','Moedinhas']);
  assert.equal(groups[0]?.subjects[1]?.facts.length,2);
  assert.deepEqual(groups[0]?.pageIds,['page-1','page-5']);
  assert.deepEqual(groups[1]?.subjects.map(s=>s.key),['Other']);
});
test('overview and detailed facts for the same climb remain on their own pages',()=>{
  const boulder={...row('S',[1],1),parentKey:null};
  const problem={...row('Logical',[1,5],2),parentKey:boulder.key};
  problem.facts[1]!.supportingCitations=[{pageId:'page-1'} as typeof problem.facts[number]['citation']];
  const groups=reviewPageGroups(workspace([boulder,problem]));
  assert.deepEqual(groups.map(group=>group.pageNumbers),[[1],[2],[3],[4],[5]]);
  assert.deepEqual(groups[4]?.pageIds,['page-5','page-1']);
  assert.equal(groups[4]?.subjects[0]?.facts.length,0);
  assert.equal(groups[4]?.subjects[1]?.facts.length,1);
  assert.equal(groups[4]?.subjects[1]?.facts[0]?.citation.pageId,'page-5');
});
test('ancestor traversal terminates on malformed historical relationships',()=>{
  const a={...row('a',[1],1),parentKey:'b'},b={...row('b',[1],2),parentKey:'a'};
  assert.deepEqual(withSubjectAncestors([a],[a,b]).map(s=>s.key),['a','b']);
});
test('a shared fact is shown on its selected edition page without changing approved primary evidence',()=>{
  const subject={...row('Moedinhas',[5],1),parentKey:null};
  subject.facts[0]!.reviewPageIds=['page-2'];
  subject.facts[0]!.supportingCitations=[{pageId:'page-2'} as typeof subject.facts[number]['citation']];
  const data=workspace([subject]);
  data.pages.find(p=>p.id==='page-2')!.reviewOrder=1;
  data.reviewGroups=[{key:'pt-page',title:'1 · Moedinhas',pageIds:['page-2'],order:1}];
  const [group]=reviewPageGroups(data);
  assert.deepEqual(group?.pageNumbers,[1]);
  assert.equal(group?.subjects[0]?.facts[0]?.citation.pageId,'page-5');
  assert.deepEqual(group?.pageIds,['page-2','page-5']);
});

test('large guidebook membership keeps shared facts, empty ancestor headings and stable row order',()=>{
  const parent={...row('parent',[1],1),parentKey:null};
  const children=Array.from({length:600},(_,i)=>({...row(`child-${i}`,[i%5+1],i+2),parentKey:'parent'}));
  const data=workspace([parent,...children]);
  data.reviewGroups=data.pages.map((page,i)=>({key:page.id,title:page.id,pageIds:[page.id],order:i}));
  children[0]!.facts[0]!.reviewPageIds=['page-1','page-3'];
  const groups=reviewPageGroups(data);
  const third=groups.find(group=>group.key==='page-3')!;
  // child-0's main citation is page 1, so page 3 shows it as supporting evidence.
  assert.equal(third.supporting![0]!.key,'parent');assert.deepEqual(third.supporting![0]!.facts,[]);
  assert.equal(third.supporting![1]!.key,'child-0');
  assert.equal(third.supporting![1]!.facts[0],children[0]!.facts[0]);
  assert.ok(!third.subjects.some(subject=>subject.key==='child-0'&&subject.facts.includes(children[0]!.facts[0]!)));
  assert.deepEqual(third.subjects.map(subject=>subject.rowNumber),[...third.subjects.map(subject=>subject.rowNumber)].sort((a,b)=>a!-b!));
  assert.equal(new Set(groups.flatMap(group=>group.subjects.flatMap(subject=>subject.facts.map(fact=>fact.key)))).size,601,'every fact is on its main page');
});

test('a guidebook page shows the facts that cite it, not every page its subjects reach',()=>{
  // Cabo 2026-10-31: the engine appends every page cited by subjects anchored on a
  // constructed page; "welcome" listed 74 pages and 2,895 facts while 5 cite it.
  const area={...row('area',[1],1),parentKey:null};
  const route={...row('route',[1,3],2),parentKey:'area'};
  const other={...row('other',[3],3),parentKey:null};
  area.facts[0]!.reviewPageIds=['page-1'];route.facts[0]!.reviewPageIds=['page-1'];route.facts[1]!.reviewPageIds=['page-3'];
  other.facts[0]!.reviewPageIds=['page-3'];
  const data=workspace([area,route,other]);
  data.reviewGroups=[{key:'page-1',title:'1 · welcome',pageIds:['page-1','page-3'],order:1},
    {key:'page-3',title:'2 · sector',pageIds:['page-3'],order:2}];
  const [welcome,sector]=reviewPageGroups(data);
  assert.deepEqual(welcome?.subjects.map(s=>[s.key,s.facts.map(f=>f.key)]),[['area',['area/0']],['route',['route/0']]]);
  assert.deepEqual(welcome?.pageNumbers,[1]);assert.deepEqual(welcome?.pageIds,['page-1']);
  assert.deepEqual(sector?.subjects.map(s=>[s.key,s.facts.map(f=>f.key)]),[['area',[]],['route',['route/1']],['other',['other/0']]]);
  const placed=[welcome,sector].flatMap(g=>g!.subjects.flatMap(s=>s.facts.map(f=>f.key)));
  assert.equal(placed.length,new Set(placed).size,'no fact appears on a page it does not cite');
});
test('a guidebook fact that cites no constructed page keeps its broader page',()=>{
  const subject={...row('lone',[4],1),parentKey:null};subject.facts[0]!.reviewPageIds=['page-4'];
  const data=workspace([subject]);
  data.reviewGroups=[{key:'page-1',title:'1 · welcome',pageIds:['page-1','page-4'],order:1}];
  assert.deepEqual(reviewPageGroups(data)[0]?.subjects.map(s=>s.key),['lone']);
});

test('a guidebook page lists facts that only use it as supporting evidence separately',()=>{
  // Cabo's ethics legend page: route facts cite it to explain symbols; their own page is the sector.
  const route={...row('route',[3,3],1),parentKey:null};
  route.facts[0]!.reviewPageIds=['page-3'];route.facts[1]!.reviewPageIds=['page-3','page-1'];
  const legend={...row('legend',[1],2),parentKey:null};legend.facts[0]!.reviewPageIds=['page-1'];
  const shared={...row('shared',[5],3),parentKey:null};shared.facts[0]!.reviewPageIds=['page-1'];
  const data=workspace([route,legend,shared]);
  data.reviewGroups=[{key:'page-1',title:'38 · ethics',pageIds:['page-1'],order:1},{key:'page-3',title:'601 · sector',pageIds:['page-3'],order:2}];
  const [ethics,sector]=reviewPageGroups(data);
  assert.deepEqual(ethics?.subjects.map(s=>[s.key,s.facts.map(f=>f.key)]),[['legend',['legend/0']],['shared',['shared/0']]],
    'a fact whose main citation is not a guidebook page stays a main fact');
  assert.deepEqual(ethics?.supporting?.map(s=>[s.key,s.facts.map(f=>f.key)]),[['route',['route/1']]]);
  assert.ok(ethics?.pageIds.includes('page-3'),'a supporting fact can show its own page as evidence');
  assert.deepEqual(sector?.subjects.map(s=>[s.key,s.facts.map(f=>f.key)]),[['route',['route/0','route/1']]]);
  assert.deepEqual(sector?.supporting,[]);
});
