import {describe,expect,it} from 'vitest';
import {availableModels,configurationError,draftAfterDisconnect} from './processingSettingsState.js';

const assignment={provider:'openai' as const,model:'retained-model',reasoningEffort:'model_default' as const,
  accountPreferences:['aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa']};
const connection=(models:string[],entries?:Array<{model:string;displayName:string}>)=>({
  id:'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',name:'Account',provider:'openai' as const,accessType:'subscription' as const,
  endpoint:null,enabled:true,health:'ready' as const,authenticationState:'connected' as const,credentialFingerprintSuffix:null,
  assignedRoutes:[],activity:{attempts:0,succeeded:0,failed:0,active:0,inputTokens:null,outputTokens:null,averageDurationMs:null,lastAttemptAt:null},
  providerStatus:{state:'available' as const,source:'observed' as const,observedAt:null,usedPercent:null,resetAt:null,detail:null},
  lastErrorCode:null,lastCheckedAt:null,capabilityTiers:{} as never,capabilities:{modelCatalog:{models,entries,
    fetchedAt:'2026-10-05T00:00:00Z',stale:false,errorCode:null,source:'subscription_client' as const}}});

describe('processing settings state',()=>{
  it('uses account catalog display names and retains a selected model missing from the latest catalog',()=>{
    expect(availableModels([connection(['gpt-6.1-sol'],[{model:'gpt-6.1-sol',displayName:'GPT-6.1 Sol'}])],assignment))
      .toEqual([{key:'[\"openai\",\"gpt-6.1-sol\"]',provider:'openai',model:'gpt-6.1-sol',displayName:'GPT-6.1 Sol',listed:true},
        {key:'[\"openai\",\"retained-model\"]',provider:'openai',model:'retained-model',displayName:'retained-model',listed:false}]);
  });

  it('removes only the disconnected preference from unsaved assignments',()=>{
    const server={revision:2,sourceDefaults:{checkIntervalMinutes:60,scope:'website' as const},assignments:{default:{...assignment,accountPreferences:[]},overrides:{}},
      connections:[],activity:{attempts:0,succeeded:0,failed:0,active:0,inputTokens:null,outputTokens:null,averageDurationMs:null,lastAttemptAt:null},
      health:{paused:false,backupCompletedAt:null,backupFresh:true,pendingDeliveries:0,waitingDeliveries:0,activeCalls:0}};
    const draft={...server,revision:1,assignments:{default:assignment,overrides:{verification:{...assignment,accountPreferences:[assignment.accountPreferences[0]!]}}}};
    const result=draftAfterDisconnect(draft,server,assignment.accountPreferences[0]!);
    expect(result.revision).toBe(2);expect(result.assignments.default.accountPreferences).toEqual([]);
    expect(result.assignments.overrides.verification?.accountPreferences).toEqual([]);
  });

  it('explains service-side check recording failures',()=>{
    expect(configurationError('agent_test_storage_failed')).toContain('record');
  });
});
