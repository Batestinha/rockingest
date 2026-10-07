import assert from 'node:assert/strict';
import test from 'node:test';
import {defaultRouting} from '@topomare/rockingest-core';
import {assignmentRoutes,saveTaskRouting,disconnectAgentConnection} from './processingSettings.js';
import type {EvidenceClient} from './evidenceReviewStore.js';
const first='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',second='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const config={provider:'openai' as const,accessType:'subscription' as const,endpoint:null,model:'gpt-6-luna',reasoningSettings:{},accountPreferences:[first,second]};
function fixture(busy=false){
  const routing=defaultRouting();routing.preferredAccountId=first;routing.tasks.topo_extraction={primary:structuredClone(config),fallbacks:[{...config,model:'gpt-6.1-sol'}]};
  let saved:any,removed=0;
  const rows=[{id:first,provider:'openai',accessType:'subscription',endpoint:null,enabled:true,hasCredential:true,capabilities:{}}];
  const client:EvidenceClient={query:async(sql,params)=>{
    if(sql.startsWith('SELECT revision'))return {rows:[{revision:4,routing}],rowCount:1};
    if(sql.includes('FROM agent_connections'))return {rows,rowCount:1};
    if(sql.startsWith('SELECT EXISTS'))return {rows:[{busy}],rowCount:1};
    if(sql.startsWith('UPDATE processing_settings'))saved=JSON.parse(params![0] as string);
    return {rows:[],rowCount:1};
  }};
  return {routing,client,rows,saved:()=>saved,removed:()=>removed,remove:async()=>{removed++;}};
}
test('disconnect removes global, primary and fallback preferences and preserves exact configurations',async()=>{
  const f=fixture();assert.deepEqual(assignmentRoutes(f.routing,first),['global preference','topo_extraction']);
  await disconnectAgentConnection(f.client,first,4,f.remove);assert.equal(f.removed(),1);
  const saved=f.saved();assert.equal(saved.preferredAccountId,null);
  assert.deepEqual(saved.tasks.topo_extraction.primary.accountPreferences,[second]);
  assert.deepEqual(saved.tasks.topo_extraction.fallbacks[0].accountPreferences,[second]);
  assert.equal(saved.tasks.topo_extraction.fallbacks[0].model,'gpt-6.1-sol');
});
test('disconnect blocks active work, honors revisions and is idempotent',async()=>{
  const f=fixture(true);await assert.rejects(disconnectAgentConnection(f.client,first,4,f.remove),{code:'agent_account_busy'});assert.equal(f.removed(),0);
  await assert.rejects(disconnectAgentConnection(f.client,first,3,f.remove),{code:'stale_settings'});
  f.rows[0]!.capabilities={archivedAt:'2026-10-06T00:00:00Z'};
  assert.equal((await disconnectAgentConnection(f.client,first,3,f.remove)).state,'disconnected');assert.equal(f.removed(),0);
});
test('save validates native controls and account scopes without requiring an inference check',async()=>{
  const f=fixture();f.routing.tasks.topo_extraction.primary!.accountPreferences=[first];f.routing.tasks.topo_extraction.fallbacks=[];
  assert.equal((await saveTaskRouting(f.client,{expectedRevision:4,routing:f.routing})).revision,5);
  f.routing.tasks.topo_extraction.primary!.reasoningSettings={'reasoning.effort':'invented'};
  await assert.rejects(saveTaskRouting(f.client,{expectedRevision:4,routing:f.routing}),{code:'agent_reasoning_effort_invalid'});
  f.routing.tasks.topo_extraction.primary!.reasoningSettings={};f.routing.tasks.topo_extraction.primary!.accessType='api';
  await assert.rejects(saveTaskRouting(f.client,{expectedRevision:4,routing:f.routing}),{code:'agent_account_provider_mismatch'});
});
