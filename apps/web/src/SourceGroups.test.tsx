import {renderToStaticMarkup} from 'react-dom/server';
import {afterEach,expect,it,vi} from 'vitest';
import {SourceGroupDecisionInputSchema,SourceOverviewV2Schema,type SourceBook} from '@topomare/rockingest-core';
import {ApiError} from './api.js';
import {BookTag,SourceGroupBar,bookLabel,groupingError,initialOrder,withGrouping} from './SourceGroups.js';
import {publishPreferences} from './workspace-preferences.js';

// The SSR test runner otherwise loads the hoisted CJS icon package's separate React installation.
vi.mock('lucide-react',()=>({ArrowDown:()=>null,ArrowUp:()=>null,BookOpen:()=>null}));
afterEach(()=>publishPreferences({language:'pt'}));

const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`;
const sintra=(part:number):SourceBook=>({groupId:id(100),title:'Sintra Boulder Guide',decidedBy:'detection',part,
  parts:[{sourceId:id(1),part:1,area:'Peninha'},{sourceId:id(2),part:2,area:'Malveira'},{sourceId:id(3),part:3,area:null}]});
const visible=(markup:string)=>markup.replace(/<[^>]+>/g,'');

it.each([
  ['en','Part 2 of 3 · Sintra Boulder Guide · Malveira','Part 3 of 3 · Sintra Boulder Guide'],
  ['pt','Parte 2 de 3 · Sintra Boulder Guide · Malveira','Parte 3 de 3 · Sintra Boulder Guide'],
] as const)('names the guidebook and the part on each source, in %s',(language,second,third)=>{
  publishPreferences({language});
  expect(bookLabel(sintra(2))).toBe(second);
  expect(bookLabel(sintra(3))).toBe(third);
  expect(bookLabel({...sintra(1),parts:[{sourceId:id(1),part:1}]})).toBeNull();
  expect(bookLabel(null)).toBeNull();
  expect(visible(renderToStaticMarkup(<BookTag book={sintra(2)} sourceId={id(2)} names={new Map()} onOpen={()=>{}}/>))).toBe(second);
});

it('a decision moves rows into their group, out of the group they left, and apart when kept separate',()=>{
  const moved={groupId:id(100),title:'Sintra Boulder Guide',decidedBy:'person' as const,parts:[{sourceId:id(1),part:1},{sourceId:id(4),part:2}]};
  const result={groups:[moved],separated:[id(5)]};
  expect(withGrouping({sourceId:id(4),displayName:'Sintra 2.pdf',book:null},result).book).toEqual({...moved,part:2});
  expect(withGrouping({sourceId:id(2),displayName:'Sintra B.pdf',book:sintra(2)},result).book).toBeNull();
  expect(withGrouping({sourceId:id(5),displayName:'Marisa A.pdf',book:sintra(3)},result).book).toBeNull();
  const elsewhere={sourceId:id(6),displayName:'Other.pdf',book:{...sintra(1),groupId:id(200)}};
  expect(withGrouping(elsewhere,result)).toBe(elsewhere);
});

it('starts the part order from the parts a guidebook already has, then by name with numbers in order',()=>{
  const order=initialOrder([{sourceId:id(7),displayName:'Albarracín 10.pdf'},{sourceId:id(3),displayName:'Sintra C.pdf',book:sintra(3)},
    {sourceId:id(8),displayName:'Albarracín 2.pdf'},{sourceId:id(1),displayName:'Sintra A.pdf',book:sintra(1)}]);
  expect(order.map(source=>source.displayName)).toEqual(['Sintra A.pdf','Sintra C.pdf','Albarracín 2.pdf','Albarracín 10.pdf']);
});

it('offers one guidebook only for two or more chosen sources, and says why a decision was refused',()=>{
  publishPreferences({language:'en'});
  const one=renderToStaticMarkup(<SourceGroupBar sources={[{sourceId:id(1),displayName:'Sintra A.pdf'}]} onClear={()=>{}} onDecided={()=>{}}/>);
  expect(visible(one)).toContain('1 source chosen');
  expect(one).toMatch(/<button[^>]*disabled[^>]*><span>Parts of one guidebook/u);
  const two=renderToStaticMarkup(<SourceGroupBar sources={[{sourceId:id(1),displayName:'A'},{sourceId:id(2),displayName:'B'}]} onClear={()=>{}} onDecided={()=>{}}/>);
  expect(visible(two)).toContain('2 sources chosen');expect(two).not.toMatch(/disabled/u);
  expect(groupingError(new ApiError(400,'too_few_sources','x'))).toBe('Choose at least two sources for one guidebook.');
  expect(groupingError(new ApiError(503,'engine_unavailable','The engine is unavailable.'))).toBe('The engine is unavailable.');
});

it('the row and decision schemas hold the agreed contract',()=>{
  const parts=[id(1),id(2)];
  expect(SourceGroupDecisionInputSchema.safeParse({requestId:id(9),sourceIds:parts,decision:'one_guidebook',title:'Sintra',order:[id(2),id(1)]}).success).toBe(true);
  expect(SourceGroupDecisionInputSchema.safeParse({requestId:id(9),sourceIds:parts,decision:'separate'}).success).toBe(true);
  expect(SourceGroupDecisionInputSchema.safeParse({requestId:id(9),sourceIds:[id(1)],decision:'one_guidebook'}).success).toBe(false);
  const row=SourceOverviewV2Schema.shape.items.element.shape.book;
  expect(row.safeParse(sintra(2)).success).toBe(true);
  expect(row.safeParse(null).success).toBe(true);
  expect(row.safeParse({...sintra(2),reason:'x'}).success).toBe(false);
});
