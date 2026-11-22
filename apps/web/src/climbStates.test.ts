import {afterEach,expect,it} from 'vitest';
import {climbCounts,hasClimbs,isHeld} from './climbStates.js';
import {publishPreferences} from './workspace-preferences.js';

afterEach(()=>publishPreferences({language:'pt'}));
const climbs=(reasons:[string,number][],open=reasons.reduce((sum,[,count])=>sum+count,0))=>({listed:0,imported:57,complete:49,open,
  delivering:2,failed:1,awaitingReview:0,reasons:reasons.map(([code,count])=>({code,count}))});

it('counts climbs on their way apart from climbs held, and names each hold once, largest first',()=>{
  publishPreferences({language:'en'});
  const counts=climbCounts(climbs([['source_definition_pending',400],['awaiting_unverified_marking',150],['source_review_held',44],
    ['sector_access_incomplete',16],['running',8]]));
  expect([counts.inRockSuite,counts.incomplete,counts.held,counts.onTheWay,counts.failed]).toEqual([57,8,210,410,1]);
  expect(counts.holds).toEqual([{text:'RockDB and Rockdev showing unverified readings',count:194},{text:"its sector's parking and approach",count:16}]);
  expect([isHeld('identity_unresolved'),isHeld('source_definition_pending'),isHeld('pending')]).toEqual([true,false,false]);
});

it('says nothing about climbs for a source that has none yet, and words its holds in Portuguese',()=>{
  expect(hasClimbs(undefined)).toBe(false);
  expect(hasClimbs({...climbs([]),imported:null,complete:null,delivering:0,failed:0})).toBe(false);
  expect(hasClimbs({...climbs([]),imported:0,complete:0,delivering:0,failed:0,open:3})).toBe(true);
  publishPreferences({language:'pt'});
  expect(climbCounts(climbs([['sector_parking_untied',3]])).holds[0]!.text).toBe('do estacionamento e da aproximação do setor');
});
