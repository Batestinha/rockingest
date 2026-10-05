import assert from 'node:assert/strict';
import test from 'node:test';
import {assignmentRoutes,configurationVerificationPlan,disconnectAgentConnection} from './processingSettings.js';
import type {EvidenceClient} from './evidenceReviewStore.js';

const first='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const second='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const requestId='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const assignment={provider:'openai' as const,model:'gpt-6.1-sol',reasoningEffort:'high' as const,
  capabilityTier:'balanced' as const,accountPreferences:[first,second]};
const base={requestId,expectedRevision:1,sourceDefaults:{checkIntervalMinutes:60,scope:'website' as const},
  assignments:{default:assignment,overrides:{}}};

function client(connections:Record<string,unknown>[],revision=1):EvidenceClient{
  return {query:async(sql:string)=>sql.startsWith('SELECT revision')?{rows:[{revision}],rowCount:1}:
    ({rows:connections,rowCount:connections.length})};
}
const connection=(id:string,capabilities:Record<string,unknown>={})=>({id,provider:'openai',enabled:true,hasCredential:true,
  health:'ready',lastErrorCode:null,lastCheckedAt:null,capabilities});

test('save preflight selects the first preferred account and deduplicates an exact configuration',async()=>{
  const input={...base,assignments:{default:assignment,overrides:{verification:{...assignment}}}};
  assert.deepEqual(await configurationVerificationPlan(client([connection(first,{modelReasoningEfforts:{'gpt-6.1-sol':['high']}}),
    connection(second,{modelReasoningEfforts:{'gpt-6.1-sol':['high']}})]),input),{
    ready:false,groups:[{model:'gpt-6.1-sol',reasoningEffort:'high',connectionIds:[first,second]}],tests:[
      {connectionId:first,model:'gpt-6.1-sol',reasoningEffort:'high'},
      {connectionId:second,model:'gpt-6.1-sol',reasoningEffort:'high'}]});
});

test('an already verified suitable account avoids a redundant canary',async()=>{
  const verified={verifiedConfigurations:[{model:'gpt-6.1-sol',reasoningEffort:'high',verifiedAt:'2026-10-05T00:00:00Z'}]};
  const supports={modelReasoningEfforts:{'gpt-6.1-sol':['high']}};
  assert.deepEqual(await configurationVerificationPlan(client([connection(first,supports),connection(second,{...supports,...verified})]),base),{
    ready:true,groups:[],tests:[{connectionId:first,model:'gpt-6.1-sol',reasoningEffort:'high'}]});
});

test('without preferences any connected suitable account can verify the configuration',async()=>{
  const input={...base,assignments:{default:{...assignment,accountPreferences:[]},overrides:{}}};
  assert.deepEqual(await configurationVerificationPlan(client([connection(second,{modelReasoningEfforts:{'gpt-6.1-sol':['high']}})]),input),{
    ready:false,groups:[{model:'gpt-6.1-sol',reasoningEffort:'high',connectionIds:[second]}],tests:[
      {connectionId:second,model:'gpt-6.1-sol',reasoningEffort:'high'}]});
});

test('preferences reject accounts from another provider',async()=>{
  const wrong={...connection(first),provider:'anthropic'};
  await assert.rejects(configurationVerificationPlan(client([wrong]),base),{code:'agent_account_provider_mismatch'});
});

test('assigned routes report only explicit account preferences',()=>{
  const settings={assignments:{default:assignment,overrides:{extraction:{...assignment,accountPreferences:[second]}}}};
  assert.deepEqual(assignmentRoutes(settings,first),['default preference']);
  assert.deepEqual(assignmentRoutes(settings,second),['default preference','extraction preference']);
});

function disconnectClient(rows:Record<string,unknown>[],settings:any={revision:1,assignments:{default:{...assignment,accountPreferences:[second]},overrides:{}}},busy=false){
  const calls:string[]=[];
  const parameters:unknown[][]=[];
  const value={query:async(sql:string,params?:unknown[])=>{calls.push(sql);parameters.push(params??[]);
    if(sql.startsWith('SELECT revision,assignments'))return {rows:[settings],rowCount:1};
    if(sql.includes('FROM agent_connections ORDER BY id FOR UPDATE'))return {rows,rowCount:rows.length};
    if(sql.startsWith('SELECT EXISTS'))return {rows:[{busy}],rowCount:1};
    if(sql.startsWith('UPDATE agent_connections')||sql.startsWith('UPDATE processing_settings'))return {rows:[],rowCount:1};
    throw new Error(`Unexpected SQL: ${sql}`);
  }} as EvidenceClient;
  return {value,calls,parameters};
}

test('disconnect removes saved preferences when another verified account can serve them',async()=>{
  const verified={modelReasoningEfforts:{'gpt-6.1-sol':['high']},verifiedConfigurations:[{
    model:'gpt-6.1-sol',reasoningEffort:'high',verifiedAt:'2026-10-05T00:00:00Z'}]};
  const rows=[connection(first,verified),connection(second,verified)];
  const {value,calls,parameters}=disconnectClient(rows,{revision:1,
    assignments:{default:{...assignment,accountPreferences:[first,second]},overrides:{verification:{...assignment,accountPreferences:[first]}}}});
  let deleted=false;
  assert.deepEqual(await disconnectAgentConnection(value,first,1,async()=>{deleted=true;}),{id:first,state:'disconnected',revision:2});
  assert.equal(deleted,true);assert.ok(calls.some(sql=>sql.startsWith('UPDATE agent_connections')));
  const saved=JSON.parse(parameters[calls.findIndex(sql=>sql.startsWith('UPDATE processing_settings'))]![0] as string);
  assert.deepEqual(saved.default.accountPreferences,[second]);assert.deepEqual(saved.overrides.verification.accountPreferences,[]);
});

test('disconnect blocks the last account that has passed an affected configuration',async()=>{
  const verified={modelReasoningEfforts:{'gpt-6.1-sol':['high']},verifiedConfigurations:[{
    model:'gpt-6.1-sol',reasoningEffort:'high',verifiedAt:'2026-10-05T00:00:00Z'}]};
  const {value,calls}=disconnectClient([connection(first,verified)],{revision:1,
    assignments:{default:{...assignment,accountPreferences:[first]},overrides:{}}});let deletions=0;
  await assert.rejects(disconnectAgentConnection(value,first,1,async()=>{deletions++;}),
    {statusCode:409,code:'agent_last_suitable_account',details:{blockingRoutes:['default']}});
  assert.equal(deletions,0);assert.ok(!calls.some(sql=>sql.startsWith('UPDATE agent_connections')));
});

test('disconnect retry is idempotent',async()=>{
  const {value,calls}=disconnectClient([{...connection(first),capabilities:{archivedAt:'2026-10-05T00:00:00Z'}}]);let deletions=0;
  assert.deepEqual(await disconnectAgentConnection(value,first,1,async()=>{deletions++;}),{id:first,state:'disconnected',revision:1});
  assert.equal(deletions,0);assert.equal(calls.length,2);
});
