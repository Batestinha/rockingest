import {describe,expect,it,vi} from 'vitest';
import {agentModel,responsivenessCheck,responseState,RESPONSE_PATIENCE_SECONDS,availableModels,configurationError,routingAfterDisconnect,reasoningCapabilities,loginInProgress,loginProgressMessage,addAccount} from './processingSettingsState.js';

import {defaultRouting} from '@topomare/rockingest-core';
const assignment={provider:'openai' as const,model:'retained-model',accessType:'subscription' as const,endpoint:null,reasoningSettings:{},
  accountPreferences:['aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa']};
const connection=(models:string[],entries?:Array<{model:string;displayName:string}>)=>({
  id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',name:'Account',provider:'openai' as const,accessType:'subscription' as const,
  endpoint:null,enabled:true,health:'ready' as const,authenticationState:'connected' as const,credentialFingerprintSuffix:null,
  assignedRoutes:[],activity:{attempts:0,succeeded:0,failed:0,active:0,inputTokens:null,outputTokens:null,averageDurationMs:null,lastAttemptAt:null},
  providerStatus:{state:'available' as const,source:'observed' as const,observedAt:null,usedPercent:null,resetAt:null,detail:null},
  lastErrorCode:null,lastCheckedAt:null,capabilities:{modelCatalog:{models,entries,
    fetchedAt:'2026-10-05T00:00:00Z',stale:false,errorCode:null,source:'subscription_client' as const}}});

describe('processing settings state',()=>{
  it('tracks every active server sign-in state until a terminal result',()=>{
    for(const state of ['queued','running','starting','awaiting_user','checking']){
      expect(loginInProgress(state)).toBe(true);expect(loginProgressMessage(state)).toBeTruthy();
    }
    for(const state of [undefined,'idle','connected','failed','cancelled'])expect(loginInProgress(state)).toBe(false);
    expect(loginProgressMessage('queued')).toContain('worker');
  });
  it('uses account catalog display names and retains a selected model missing from the latest catalog',()=>{
    const choices=availableModels([connection(['gpt-6.1-sol'],[{model:'gpt-6.1-sol',displayName:'GPT-6.1 Sol'}])],assignment);
    expect(choices.map(item=>[item.model,item.displayName,item.listed])).toEqual([['gpt-6.1-sol','GPT-6.1 Sol',true],['retained-model','retained-model',false]]);
  });
  it('keeps API and subscription variants distinct',()=>{
    const account=connection(['gpt-shared']);const choices=availableModels([account,{...account,accessType:'api'}]);
    expect(choices).toHaveLength(2);expect(new Set(choices.map(item=>item.key)).size).toBe(2);
  });
  it('removes disconnected preferences from every draft configuration',()=>{
    const routing=defaultRouting();routing.preferredAccountId=assignment.accountPreferences[0]!;
    routing.tasks.runtime_review={primary:assignment,fallbacks:[{...assignment,model:'fallback'}]};
    const result=routingAfterDisconnect(routing,assignment.accountPreferences[0]!);
    expect(result.preferredAccountId).toBeNull();expect(result.tasks.runtime_review.primary?.accountPreferences).toEqual([]);
    expect(result.tasks.runtime_review.fallbacks[0]?.accountPreferences).toEqual([]);
    expect(routing.tasks.runtime_review.primary?.accountPreferences).toHaveLength(1);
  });

  it('offers native efforts reported by any suitable account without normalizing them',()=>{
    const first=connection(['retained-model']);first.capabilities.modelCatalog.entries=[{model:'retained-model',displayName:'Model',reasoningEfforts:['instant']}] as never;
    const second=connection(['retained-model']);second.capabilities.modelCatalog.entries=[{model:'retained-model',displayName:'Model',reasoningEfforts:['ultra_2']}] as never;
    expect(reasoningCapabilities([first,second],assignment).modelCatalog?.entries[0]?.reasoningEfforts).toEqual(['instant','ultra_2']);
  });
  it('explains service-side check recording failures',()=>{
    expect(configurationError('agent_test_storage_failed')).toContain('record');
  });
});

describe('adding an account',()=>{
  const flow=(over={})=>({existingId:undefined as string|undefined,signIn:true,create:vi.fn(async()=>({id:'new'})),onCreated:vi.fn(),
    login:vi.fn(async()=>({state:'starting'})),status:vi.fn(async()=>'waiting'),onLogin:vi.fn(),onDone:vi.fn(),...over});
  it('signs in straight after adding',async()=>{
    const f=flow();await addAccount(f);
    expect(f.create).toHaveBeenCalledOnce();expect(f.login).toHaveBeenCalledWith('new');expect(f.onLogin).toHaveBeenCalledWith('waiting');expect(f.onDone).not.toHaveBeenCalled();
  });
  it('a failed sign-in leaves the account for a retry that adds nothing new',async()=>{
    const f=flow({login:vi.fn().mockRejectedValueOnce(new Error('no')).mockResolvedValue({state:'starting'})});
    await expect(addAccount(f)).rejects.toThrow('no');expect(f.onCreated).toHaveBeenCalledWith('new');
    await addAccount({...f,existingId:'new'});
    expect(f.create).toHaveBeenCalledOnce();expect(f.login).toHaveBeenLastCalledWith('new');
  });
  it('an account that needs no sign-in finishes at once',async()=>{
    const f=flow({signIn:false});await addAccount(f);
    expect(f.login).not.toHaveBeenCalled();expect(f.onDone).toHaveBeenCalledOnce();
  });
});

describe('account responsiveness check',()=>{
  const capabilities=(value:object)=>({capabilities:value}) as never;
  it('uses the last configuration proven to work, then the first listed model',()=>{
    expect(responsivenessCheck(capabilities({verifiedConfigurations:[{model:'old',reasoningSettings:{}},{model:'new',reasoningSettings:{effort:'high'}}],modelCatalog:{models:['listed']}})))
      .toEqual({model:'new',reasoningSettings:{effort:'high'}});
    expect(responsivenessCheck(capabilities({modelCatalog:{models:['listed']}}))).toEqual({model:'listed',reasoningSettings:{}});
    expect(responsivenessCheck(capabilities({}))).toBeUndefined();
  });
  it('never tests an OpenAI API account with a moderation, embedding or other non-text model',()=>{
    const openai=(models:string[])=>({provider:'openai',accessType:'api',capabilities:{modelCatalog:{models}}}) as never;
    expect(responsivenessCheck(openai(['omni-moderation-2024-09-26','text-embedding-3-large','gpt-image-2','gpt-6.1-sol','gpt-5.5'])))
      .toEqual({model:'gpt-6.1-sol',reasoningSettings:{}});
    expect(responsivenessCheck(openai(['omni-moderation-latest','whisper-1','tts-1']))).toBeUndefined();
    // Other providers and subscriptions keep their listing as it is.
    expect(responsivenessCheck({provider:'openai',accessType:'subscription',capabilities:{modelCatalog:{models:['codex-thing']}}} as never))
      .toEqual({model:'codex-thing',reasoningSettings:{}});
  });
  it('the routing picker offers no OpenAI API non-text models',()=>{
    const connection={enabled:true,authenticationState:'connected',provider:'openai',accessType:'api',endpoint:null,
      capabilities:{modelCatalog:{models:['gpt-5.5','omni-moderation-latest','gpt-realtime-2','text-embedding-3-small','gpt-live-1','chat-latest']}}} as never;
    expect(availableModels([connection]).map(item=>item.model)).toEqual(['chat-latest','gpt-5.5']);
    expect(agentModel({provider:'anthropic',accessType:'api'} as never,'omni-moderation-latest')).toBe(true);
  });
  it('reports a response, a failure, and an account that never answers',()=>{
    expect(responseState('m',{state:'succeeded',errorCode:null},3.4)).toEqual({state:'responded',model:'m',seconds:3});
    expect(responseState('m',{state:'failed',errorCode:'x'},3)).toEqual({state:'failed',model:'m',code:'x'});
    expect(responseState('m',{state:'running',errorCode:null},20)).toEqual({state:'checking',model:'m'});
    expect(responseState('m',{state:'running',errorCode:null},RESPONSE_PATIENCE_SECONDS)).toEqual({state:'no_answer',model:'m'});
  });
});
