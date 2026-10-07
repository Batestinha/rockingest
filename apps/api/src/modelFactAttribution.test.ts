import assert from 'node:assert/strict';
import test from 'node:test';
import {modelProducedFact} from './factWorkspace.js';
test('human quality evidence binds the exact source unit, kind, field and model value',()=>{
  const output={result:{observations:[{sourceUnitKey:'unit-a',kind:'sport_route',fields:{name:'Sea wall',grade:{value:'6a'}}}]}};
  assert.equal(modelProducedFact(output,'unit-a','sport_route','grade','6a'),true);
  assert.equal(modelProducedFact(output,'unit-b','sport_route','grade','6a'),false);
  assert.equal(modelProducedFact(output,'unit-a','sport_route','grade','6b'),false);
  assert.equal(modelProducedFact(output,'unit-a','boulder_problem','grade','6a'),false);
  assert.equal(modelProducedFact(output,'unit-a','sport_route','missing',null),false);
  assert.equal(modelProducedFact({result:{rows:[{fields:{grade:'6a'}}]}},'unit-a','sport_route','grade','6a'),false);
});
