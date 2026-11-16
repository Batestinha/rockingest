import assert from 'node:assert/strict';
import test from 'node:test';
import {TASK_TYPES} from '@topomare/rockingest-core';
import {legacyNativeSettings,migrateRoutingSnapshot} from './nativeRoutingMigration.js';
const id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const selected={provider:'openai',model:'gpt-6-luna',reasoningEffort:'model_default',reasoningBudget:null,connectionId:id,basis:'starting_prior'};
function snapshot(){return {expectedRevision:4,routing:{version:2,preferredAccountId:id,tasks:{extraction:{override:null},verification:{override:null},recovery:{override:null}}},
  accounts:[{id,provider:'openai',accessType:'subscription',endpoint:null,enabled:true,configurationRevision:1}],
  previews:Object.keys(TASK_TYPES).map(task=>({task,next:selected,candidates:[selected]}))};}
test('migration pins each task’s actual eligible selection without inventing a new default',()=>{
  const value=snapshot();value.previews[1]!.next={...selected,model:'gpt-6.1-sol',reasoningEffort:'high'};
  const migrated=migrateRoutingSnapshot(value);
  assert.equal(migrated.expectedRevision,4);assert.equal(migrated.routing.version,3);
  assert.equal(migrated.routing.tasks.topo_verification.primary?.model,'gpt-6.1-sol');
  assert.deepEqual(migrated.routing.tasks.topo_verification.primary?.reasoningSettings,{'reasoning.effort':'high'});
  assert.deepEqual(migrated.routing.tasks.runtime_review.primary?.reasoningSettings,{});
  assert.equal(migrated.routing.preferredAccountId,id);
  // Escalation is chosen by a person; a legacy selection never becomes the escalation model.
  assert.deepEqual(migrated.routing.tasks.topo_escalation,{primary:null,fallbacks:[]});
});
test('migration keeps an explicit group override and a different eligible selection as visible fallback',()=>{
  const value:any=snapshot();value.routing.tasks.verification.override={provider:'openai',model:'gpt-6-astra',reasoningEffort:'high',accountPreferences:[id]};
  value.previews.find((item:any)=>item.task==='parser_repair').next=null;
  const migrated=migrateRoutingSnapshot(value).routing;
  for(const task of ['topo_verification','runtime_review','candidate_review','fact_correction'] as const){
    assert.equal(migrated.tasks[task].primary?.model,'gpt-6-astra');assert.equal(migrated.tasks[task].fallbacks[0]?.model,'gpt-6-luna');
  }
  assert.deepEqual(migrated.tasks.parser_repair,{primary:null,fallbacks:[]});
  value.previews.pop();assert.throws(()=>migrateRoutingSnapshot(value),/Missing migration preview/);
});
test('historical decoder reproduces old adapter parameters without normalizing native values',()=>{
  assert.deepEqual(legacyNativeSettings('google','gemini-2.5-pro','api','model_default',8192),{'thinkingConfig.thinkingBudget':8192});
  assert.deepEqual(legacyNativeSettings('anthropic','claude-opus-4-6','api','high',null),{'output_config.effort':'high','thinking.type':'adaptive'});
  assert.deepEqual(legacyNativeSettings('anthropic','claude-opus-4-5','api','high',null),{'output_config.effort':'high'});
  assert.deepEqual(legacyNativeSettings('deepseek','deepseek-v4-flash','api','high',null),{reasoning_effort:'high','thinking.type':'enabled'});
  assert.deepEqual(legacyNativeSettings('qwen','qwen3.8-plus','api','xhigh',null),{reasoning_effort:'xhigh',enable_thinking:true});
});
