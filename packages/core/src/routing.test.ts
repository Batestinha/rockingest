import assert from 'node:assert/strict';
import test from 'node:test';
import {AgentConnectionInputSchema} from './processing.js';
import {defaultRouting,TaskRoutingSchema,modelCategory,reasoningControls,PROVIDERS} from './routing.js';

test('API email is required with a key; local endpoints and subscriptions keep their own identity rules',()=>{
  const api={name:'Work',provider:'openai',accessType:'api',apiKey:'fixture-only'};
  assert.equal(AgentConnectionInputSchema.safeParse(api).success,false);
  assert.equal(AgentConnectionInputSchema.safeParse({...api,accountEmail:'invalid'}).success,false);
  assert.equal(AgentConnectionInputSchema.parse({...api,accountEmail:' person@example.org '}).accountEmail,'person@example.org');
  assert.equal(AgentConnectionInputSchema.safeParse({name:'Local',provider:'compatible',accessType:'api',endpoint:'http://rockingest-local-model:8000/v1'}).success,true);
  assert.equal(AgentConnectionInputSchema.safeParse({name:'Personal',provider:'openai',accessType:'subscription',accountEmail:'spoof@example.org'}).success,false);
  for(const provider of Object.keys(PROVIDERS).filter(value=>!['openai','anthropic','google','compatible'].includes(value)))
    assert.equal(AgentConnectionInputSchema.safeParse({name:provider,provider,accessType:'subscription'}).success,false);
});
test('task defaults have no global model and allow evidence to cross category boundaries',()=>{
  const routing=defaultRouting();
  assert.equal(routing.preferredAccountId,null);
  assert.deepEqual(Object.values(routing.tasks).map(task=>[task.startingCategory,task.startingEffort]),[['efficient','medium'],['balanced','high'],['frontier','high']]);
  assert.equal(TaskRoutingSchema.safeParse({...routing,defaultModel:'invented'}).success,false);
  assert.equal(TaskRoutingSchema.safeParse({...routing,tasks:{...routing.tasks,extraction:{...routing.tasks.extraction,allowedCategories:['frontier']}}}).success,false);
});
test('unknown models remain unclassified and native metadata takes precedence over registry suggestions',()=>{
  assert.equal(modelCategory('openai','unknown-future-model',{}).category,null);
  assert.equal(modelCategory('compatible','local-model',{modelCategories:{'local-model':'balanced'}}).source,'user');
  const native=reasoningControls('openai','gpt-6-luna',{modelCatalog:{entries:[{model:'gpt-6-luna',reasoningEfforts:['low','high']}]}});
  assert.deepEqual(native.efforts,['model_default','low','high']);
  assert.equal(reasoningControls('minimax','MiniMax-M2.7',{}).adjustable,false);
  assert.ok(reasoningControls('google','gemini-2.5-flash',{}).budget);
});
