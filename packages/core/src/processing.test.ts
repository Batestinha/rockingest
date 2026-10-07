import assert from 'node:assert/strict';
import test from 'node:test';
import {AgentCatalogEntrySchema,AgentConnectionCapabilitiesSchema} from './processing.js';
import {nativeControls,nativeSettingsError} from './nativeReasoning.js';
test('provider catalog values are native strings, including newly introduced efforts',()=>{
  const entry=AgentCatalogEntrySchema.parse({model:'future-model',displayName:'Future',reasoningEfforts:['instant','ultra_2']});
  assert.deepEqual(nativeControls('openai','future-model','subscription',{modelCatalog:{entries:[entry]}})[0]?.options,['instant','ultra_2']);
  assert.equal(nativeSettingsError('openai','future-model','subscription',{modelCatalog:{entries:[entry]}},{'reasoning.effort':'ultra_2'}),null);
  assert.ok(nativeSettingsError('openai','future-model','subscription',{modelCatalog:{entries:[entry]}},{'reasoning.effort':'high'}));
});
test('public capabilities redact credential data and retired categories',()=>{
  const caps=AgentConnectionCapabilitiesSchema.strip().parse({tokens:'secret',modelCategories:{a:'balanced'},
    tierTests:{},accountIdentity:{email:'person@example.org',source:'user'},modelCatalog:{models:[],fetchedAt:null,stale:true,errorCode:null,source:'none'}});
  assert.equal('tokens' in caps,false);assert.equal('modelCategories' in caps,false);assert.equal('tierTests' in caps,false);
  assert.equal(caps.accountIdentity?.email,'person@example.org');
});
test('native budgets and dependent controls retain provider semantics',()=>{
  assert.equal(nativeSettingsError('google','gemini-2.5-pro','api',{}, {'thinkingConfig.thinkingBudget':-1}),null);
  assert.ok(nativeSettingsError('google','gemini-2.5-pro','api',{}, {'thinkingConfig.thinkingBudget':0}));
  assert.equal(nativeSettingsError('google','gemini-2.5-flash-lite','api',{}, {'thinkingConfig.thinkingBudget':0}),null);
  assert.ok(nativeSettingsError('anthropic','claude-opus-4-5','api',{}, {'thinking.budget_tokens':4096}));
  assert.equal(nativeSettingsError('anthropic','claude-opus-4-5','api',{}, {'thinking.type':'enabled','thinking.budget_tokens':4096,'output_config.effort':'high'}),null);
  assert.ok(nativeSettingsError('anthropic','claude-opus-4-5','subscription',{}, {'thinking.type':'enabled'}));
  assert.ok(nativeSettingsError('qwen','qwen3.8-plus','api',{}, {reasoning_effort:'high',thinking_budget:6000}));
  assert.ok(nativeSettingsError('openai','unknown','api',{}, {temperature:1}));
});
