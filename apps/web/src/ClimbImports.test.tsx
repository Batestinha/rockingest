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
  for(const label of ['0 imported climbs · 0 complete · 0 with missing information','2 awaiting assembly · 1 awaiting delivery',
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
  expect(text).not.toContain('0 escaladas importadas');
});
