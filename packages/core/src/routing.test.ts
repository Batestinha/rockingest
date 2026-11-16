import assert from 'node:assert/strict';
import test from 'node:test';
import {AgentConnectionInputSchema} from './processing.js';
import {defaultRouting,TaskRoutingSchema,TaskPolicySchema,configurationMatchesAccount,PROVIDERS} from './routing.js';

test('equal primary count is opt-in and cannot consume an absent fallback',()=>{
  const primary={provider:'openai',accessType:'subscription',endpoint:null,model:'gpt-6.1-sol',reasoningSettings:{},accountPreferences:[]};
  const policy={primary,fallbacks:[{...primary,provider:'anthropic',model:'claude-opus-5-5'},{...primary,provider:'xai',model:'grok-4.7'}]};
  assert.equal(TaskPolicySchema.parse(policy).primaryCount,undefined);
  assert.equal(TaskPolicySchema.parse({...policy,primaryCount:2}).primaryCount,2);
  assert.equal(TaskPolicySchema.safeParse({...policy,primaryCount:4}).success,false);
});

test('routing saved before topo escalation existed reads it as unconfigured, so spent photos keep waiting',()=>{
  const {topo_escalation,...saved}=defaultRouting().tasks;
  assert.deepEqual(topo_escalation,{primary:null,fallbacks:[]});
  const routing=TaskRoutingSchema.parse({version:3,preferredAccountId:null,tasks:saved});
  assert.deepEqual(routing.tasks.topo_escalation,{primary:null,fallbacks:[]});
  const fable={provider:'anthropic',accessType:'subscription',endpoint:null,model:'claude-fable-5-2',reasoningSettings:{},accountPreferences:[]};
  assert.equal(TaskRoutingSchema.parse({...routing,tasks:{...routing.tasks,topo_escalation:{primary:fable,fallbacks:[]}}}).tasks.topo_escalation.primary?.model,'claude-fable-5-2');
});

test('API email is required with a key; local endpoints and subscriptions keep their own identity rules',()=>{
  const api={name:'Work',provider:'openai',accessType:'api',apiKey:'fixture-only'};
  assert.equal(AgentConnectionInputSchema.safeParse(api).success,false);
  assert.equal(AgentConnectionInputSchema.safeParse({...api,accountEmail:'invalid'}).success,false);
  assert.equal(AgentConnectionInputSchema.parse({...api,accountEmail:' person@example.org '}).accountEmail,'person@example.org');
  assert.equal(AgentConnectionInputSchema.safeParse({name:'Local',provider:'compatible',accessType:'api',endpoint:'http://rockingest-local-model:8000/v1'}).success,true);
  assert.equal(AgentConnectionInputSchema.safeParse({name:'Personal',provider:'openai',accessType:'subscription',accountEmail:'spoof@example.org'}).success,false);
  assert.equal(AgentConnectionInputSchema.safeParse({name:'Grok',provider:'xai',accessType:'subscription'}).success,true);
  for(const provider of Object.keys(PROVIDERS).filter(value=>!['openai','anthropic','google','xai','compatible'].includes(value)))
    assert.equal(AgentConnectionInputSchema.safeParse({name:provider,provider,accessType:'subscription'}).success,false);
});
test('all eight tasks start unconfigured and reject retired automatic settings',()=>{
  const routing=defaultRouting();assert.equal(routing.preferredAccountId,null);assert.equal(Object.keys(routing.tasks).length,8);
  assert.ok(Object.values(routing.tasks).every(task=>task.primary===null&&task.fallbacks.length===0));
  assert.equal(TaskRoutingSchema.safeParse({...routing,defaultModel:'invented'}).success,false);
  assert.equal(TaskRoutingSchema.safeParse({...routing,tasks:{...routing.tasks,topo_extraction:{primary:null,fallbacks:[],startingCategory:'efficient'}}}).success,false);
});
test('account eligibility respects provider, endpoint and access method',()=>{
  const config={provider:'openai' as const,accessType:'api' as const,endpoint:null,model:'test',reasoningSettings:{},accountPreferences:[]};
  assert.equal(configurationMatchesAccount(config,{provider:'openai',accessType:'api',endpoint:'https://api.openai.com/v1/'}),true);
  assert.equal(configurationMatchesAccount(config,{provider:'openai',accessType:'subscription'}),false);
  assert.equal(configurationMatchesAccount(config,{provider:'openai',accessType:'api',endpoint:'https://proxy.example/v1'}),false);
});
