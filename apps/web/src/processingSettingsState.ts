import {type AgentAssignment,type ProcessingSettings as Settings} from '@topomare/rockingest-core';

type Connection=Settings['connections'][number];
export function availableModels(connections:Connection[],selected:AgentAssignment){
  const result=new Map<string,{key:string;provider:Connection['provider'];model:string;displayName:string;listed:boolean}>();
  for(const connection of connections.filter(item=>item.enabled&&item.authenticationState==='connected')){
    const catalog=connection.capabilities.modelCatalog;
    for(const model of [...(catalog?.models??connection.capabilities.models??[]),...(connection.capabilities.testedModels??[]),
      ...(connection.capabilities.verifiedConfigurations??[]).map(item=>item.model)]){
      const key=JSON.stringify([connection.provider,model]),prior=result.get(key);
      result.set(key,{key,provider:connection.provider,model,
        displayName:catalog?.entries?.find(item=>item.model===model)?.displayName??prior?.displayName??model,
        listed:Boolean(prior?.listed||catalog?.models.includes(model))});
    }
  }
  const key=JSON.stringify([selected.provider,selected.model]);
  if(!result.has(key))result.set(key,{key,provider:selected.provider,model:selected.model,displayName:selected.model,listed:false});
  return [...result.values()].sort((a,b)=>a.provider.localeCompare(b.provider)||a.displayName.localeCompare(b.displayName,undefined,{numeric:true}));
}

export function draftAfterDisconnect(draft:Settings,server:Settings,id:string):Settings{
  const remove=(assignment:AgentAssignment)=>({...assignment,accountPreferences:assignment.accountPreferences.filter(value=>value!==id)});
  return {...server,sourceDefaults:draft.sourceDefaults,assignments:{default:remove(draft.assignments.default),
    overrides:Object.fromEntries(Object.entries(draft.assignments.overrides).map(([role,assignment])=>[role,remove(assignment!)]))}};
}

export function configurationError(code:string|null|undefined):string{
  const messages:Record<string,string>={
    agent_model_unavailable:'This model is not available through this account.',
    agent_reasoning_effort_invalid:'This model does not support the selected reasoning setting.',
    agent_auth_unavailable:'Sign in to this account again.',
    subscription_rate_limited:'The provider has temporarily limited this account. Another suitable account will be tried.',
    agent_test_waiting:'Waiting for the processing service to become available.',
    agent_workspace_paused:'Background processing is paused. Resume it to complete the check.',
    agent_catalog_busy:'The provider client is busy. Refresh the catalog after its current operation finishes.',
    agent_catalog_unsupported:'This sign-in method does not expose a model catalog.',
    agent_catalog_unavailable:'The model catalog could not be refreshed. Previously retrieved models remain visible.',
    agent_catalog_timeout:'The provider took too long to return its model catalog.',
    agent_catalog_empty:'The provider client returned an empty model catalog.',
    agent_vision_test_failed:'The model did not correctly read the test image.',
    agent_schema_mismatch:'The model did not return the required structured output.',
    agent_test_storage_failed:'Rockingest could not record the check result. This is a service error.',
    agent_test_failed:'Rockingest could not complete the configuration check.',
    agent_execution_failed:'Rockingest could not complete the model request.',
    agent_subscription_unavailable:'The provider client could not complete the request.',
    agent_connection_disabled:'This account was disconnected.'
  };
  return code?messages[code]??`The configuration check could not complete (${code}).`:'Waiting for the configuration check.';
}
