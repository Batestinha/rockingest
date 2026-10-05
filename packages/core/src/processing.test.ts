import assert from 'node:assert/strict';
import test from 'node:test';
import {AgentAssignmentSchema,capabilityTierStates,inferCapabilityTier,reasoningEffortsForModel,recommendedCapabilityModel} from './processing.js';

test('provider model families resolve to the three stable capability tiers',()=>{
  assert.equal(inferCapabilityTier('openai','gpt-6-luna'),'efficient');
  assert.equal(inferCapabilityTier('openai','gpt-6.1-sol'),'balanced');
  assert.equal(inferCapabilityTier('openai','gpt-6-astra'),'maximum');
  assert.equal(inferCapabilityTier('anthropic','claude-haiku-4-5'),'efficient');
  assert.equal(inferCapabilityTier('anthropic','claude-sonnet-4-5'),'balanced');
  assert.equal(inferCapabilityTier('anthropic','claude-fable-4-5'),'maximum');
  assert.equal(inferCapabilityTier('anthropic','claude-opus-4-1'),'maximum');
  assert.equal(inferCapabilityTier('google','models/gemini-2.5-flash-lite'),'efficient');
  assert.equal(inferCapabilityTier('google','gemini-2.5-flash'),'balanced');
  assert.equal(inferCapabilityTier('google','gemini-2.5-pro'),'maximum');
});

test('compatible endpoints resolve only administrator exact-model mappings',()=>{
  const capabilities={capabilityTierMappings:{efficient:'local-small'}};
  assert.equal(inferCapabilityTier('compatible','local-small',capabilities.capabilityTierMappings),'efficient');
  assert.equal(inferCapabilityTier('compatible','provider-guess',capabilities.capabilityTierMappings),undefined);
  assert.equal(recommendedCapabilityModel('compatible','maximum',capabilities),undefined);
  assert.equal(capabilityTierStates('compatible',capabilities).maximum.state,'unavailable');
});

test('account catalog selects the newest matching model and reports a verified upgrade without changing its pin',()=>{
  const capabilities={modelCatalog:{models:['gpt-6-luna','gpt-6.1-luna'],fetchedAt:'2026-10-05T00:00:00Z',stale:false,errorCode:null,source:'provider_api' as const},
    tierVerifications:{efficient:{model:'gpt-6-luna',verifiedAt:'2026-10-04T00:00:00Z',registryVersion:'old'}}};
  assert.equal(recommendedCapabilityModel('openai','efficient',capabilities),'gpt-6.1-luna');
  assert.deepEqual(capabilityTierStates('openai',capabilities).efficient,{
    state:'upgrade_available',currentModel:'gpt-6-luna',candidateModel:'gpt-6.1-luna',verifiedAt:'2026-10-04T00:00:00Z',errorCode:null});
});

test('exact assignments keep account preferences separate from model selection',()=>{
  assert.deepEqual(AgentAssignmentSchema.parse({provider:'openai',model:'gpt-5.6-luna',reasoningEffort:'high'}),
    {provider:'openai',model:'gpt-5.6-luna',reasoningEffort:'high',accountPreferences:[]});
  assert.throws(()=>AgentAssignmentSchema.parse({provider:'openai',model:'gpt-5.6-luna',
    accountPreferences:['aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa','aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa']}));
});

test('reasoning choices come from account metadata and retained successful checks',()=>{
  assert.deepEqual(reasoningEffortsForModel('openai','gpt-6.1-sol',{}),['model_default']);
  assert.deepEqual(reasoningEffortsForModel('openai','gpt-6.1-sol',{modelCatalog:{models:['gpt-6.1-sol'],entries:[{
    model:'gpt-6.1-sol',displayName:'GPT-6.1 Sol',reasoningEfforts:['low','medium','high'],defaultReasoningEffort:'medium'}],
    fetchedAt:'2026-10-05T00:00:00Z',stale:false,errorCode:null,source:'subscription_client'}}),
    ['model_default','low','medium','high']);
  assert.deepEqual(reasoningEffortsForModel('anthropic','claude-sonnet-4-5',{verifiedConfigurations:[{
    model:'claude-sonnet-4-5',reasoningEffort:'high',verifiedAt:'2026-10-05T00:00:00Z'}]}),['model_default','high']);
});
