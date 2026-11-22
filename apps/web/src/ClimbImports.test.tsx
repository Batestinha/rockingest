import {renderToStaticMarkup} from 'react-dom/server';
import {afterEach,expect,it} from 'vitest';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {ClimbImports} from './ClimbImports.js';
import {publishPreferences} from './workspace-preferences.js';

afterEach(()=>publishPreferences({language:'pt'}));
const summary=():NonNullable<FactWorkspace['climbs']>=>({imported:0,complete:0,incomplete:0,
  pendingAssembly:2,pendingDelivery:1,failedAssembly:0,failedDelivery:0,reconciledAt:null,
  issues:[{climbId:'one',name:'Unnamed climb · 11',state:'pending',reasons:[
    'workflow_stage:blocked','source_parent_conflict:source-id','native:3','photo-preparation:1','omission:name:1','omission:location:2']}]});
const render=(climbs:NonNullable<FactWorkspace['climbs']>)=>renderToStaticMarkup(<ClimbImports climbs={climbs}/>).replace(/<[^>]+>/g,'');

it('keeps source checks and queued deliveries separate from accepted imports',()=>{
  publishPreferences({language:'en'});
  const text=render(summary());
  for(const label of ['0 visible climbs · 0 complete · 0 incomplete','2 awaiting assembly · 1 awaiting delivery',
    'Unnamed climb · 11','Required work is unfinished','Source relationships need reconciliation',
    'Source interpretation checks: 3','Photo cleanup and line verification: 1','Missing information checks: 3',
    'Unfinished checks do not count as missing information.'])expect(text).toContain(label);
  expect(text).not.toContain('source_parent_conflict');
  expect(text).not.toContain('workflow_stage');
});

it('reports unknown import totals honestly and translates the workflow stages',()=>{
  publishPreferences({language:'pt'});
  const data=summary();data.imported=null;data.complete=null;data.incomplete=null;
  data.issues[0]!.reasons=['workflow_stage:running','media-staging:1'];
  const text=render(data);
  expect(text).toContain('À espera de reconciliação com Rockexplorer');
  expect(text).toContain('A organizar a escalada');
  expect(text).toContain('Transferência de conteúdos: 1');
  expect(text).not.toContain('0 escaladas visíveis');
});

it('offers proposal review when climbs await it and names what each climb waits for',()=>{
  publishPreferences({language:'en'});
  const data=summary();data.awaitingReview=2;
  data.issues=[{climbId:'a',name:'Filhos da trovoada',state:'pending',reasons:['awaiting_human_review:facts','workflow_stage:blocked']},
    {climbId:'b',name:'Second',state:'pending',reasons:['sector_access_incomplete:parking_connection:sector-1']},
    {climbId:'c',name:'Third',state:'pending',reasons:['owning_route_not_imported']},
    {climbId:'d',name:'Fourth',state:'pending',reasons:['sector_access_incomplete:approach,parking:sector-2','sector_parking_untied:3:sector-2']},
    {climbId:'e',name:'Fifth',state:'pending',reasons:['guide_outline_unverified:version-1']}];
  const markup=renderToStaticMarkup(<ClimbImports climbs={data} onReview={()=>undefined}/>);
  const text=markup.replace(/<[^>]+>/g,'');
  for(const label of ['2 climbs await your review','Review climb proposals','Waiting for your review of its import proposal',
    "Waiting until its sector's parking and approach are established",'Waiting for its route to be imported first',
    "Waiting for its sector's parking: the guide's map pins several parkings and ties none to its sector",
    "Held: the guide's places could not be verified in any review round"])
    expect(text.replace(/&#x27;/g,"'")).toContain(label);
  expect(text).not.toContain('awaiting_human_review');
  publishPreferences({language:'pt'});
  expect(render(data)).toContain('2 escaladas aguardam a sua revisão');
});

it('shows nonblocking rock-label findings to the source operator',()=>{
  publishPreferences({language:'en'});
  const data=summary();data.issues=[];data.pendingAssembly=0;data.pendingDelivery=0;
  data.findings=[{climbId:'climb-1',recordId:'11111111-1111-4111-8111-111111111111',name:'Pie Face',
    code:'rock_printed_label_conflict',labels:['L','N']}];
  const text=render(data);
  expect(text).toContain('Rock printed label findings');
  expect(text).toContain('Pie Face');
  expect(text).toContain('Source rock printed labels disagree. The printed label was omitted.');
  expect(text).toContain('L / N');
  expect(text).toContain('0 awaiting assembly');
  expect(text).not.toContain('Required work is unfinished');
  publishPreferences({language:'pt'});
  expect(render(data)).toContain('rótulos impressos divergentes');
});
