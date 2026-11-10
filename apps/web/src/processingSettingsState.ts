import {effectiveEndpoint,nativeControls,type ExactConfiguration,type ModelSettings as Settings,type TaskRouting} from '@topomare/rockingest-core';
type Connection=Settings['connections'][number];
export const loginInProgress=(state:string|undefined)=>
  state!==undefined&&['queued','running','starting','awaiting_user','checking'].includes(state);
export const loginProgressMessage=(state:string|undefined)=>{
  if(state==='queued')return 'Sign-in requested. Waiting for an available worker.';
  if(state==='running'||state==='starting')return 'Starting the provider sign-in. The login link will appear here.';
  if(state==='awaiting_user')return 'Continue on the provider’s login page to finish signing in.';
  if(state==='checking')return 'Checking your provider sign-in.';
  if(state==='connected')return 'Account connected.';
  if(state==='cancelled')return 'Sign-in cancelled.';
  return undefined;
};
export const modelChoiceKey=(value:Pick<ExactConfiguration,'provider'|'model'|'accessType'|'endpoint'>)=>
  JSON.stringify([value.provider,value.model,value.accessType,effectiveEndpoint(value.provider,value.accessType,value.endpoint)]);
// OpenAI's model list has no capability fields and includes moderation, embedding, speech, transcription, image,
// realtime, audio and search models; only text models answer agent requests (mirrors the engine's catalog filter,
// and covers catalogs stored before it).
const OPENAI_TEXT_FAMILY=/^(?:ft:)?(?:gpt-|chatgpt-|chat-latest|codex-|o[0-9])/i;
const OPENAI_NOT_AGENT=/moderation|embedding|(?:^|[-_.])tts(?:[-_.]|$)|whisper|transcribe|speech|dall-e|(?:^|[-_.])image|realtime|audio|(?:^|[-_.])live(?:[-_.]|$)|search|sora|computer-use|instruct|(?:^|[-_.])(?:davinci|babbage)(?:[-_.]|$)/i;
export const agentModel=(connection:Pick<Connection,'provider'|'accessType'>,model:string)=>
  connection.provider!=='openai'||connection.accessType!=='api'||(OPENAI_TEXT_FAMILY.test(model)&&!OPENAI_NOT_AGENT.test(model));
export function availableModels(connections:Connection[],selected?:ExactConfiguration){
  const result=new Map<string,{key:string;provider:Connection['provider'];model:string;accessType:Connection['accessType'];endpoint:string|null;displayName:string;listed:boolean}>();
  for(const connection of connections.filter(item=>item.enabled&&item.authenticationState==='connected')){
    const catalog=connection.capabilities.modelCatalog;
    for(const model of [...(catalog?.models??connection.capabilities.models??[]).filter(model=>agentModel(connection,model)),...(connection.capabilities.testedModels??[]),
      ...(connection.capabilities.verifiedConfigurations??[]).map(item=>item.model)]){
      const value={provider:connection.provider,accessType:connection.accessType,endpoint:effectiveEndpoint(connection.provider,connection.accessType,connection.endpoint),model};
      const key=modelChoiceKey(value),prior=result.get(key);
      result.set(key,{key,...value,displayName:catalog?.entries?.find(item=>item.model===model)?.displayName??prior?.displayName??model,
        listed:Boolean(prior?.listed||catalog?.models.includes(model))});
    }
  }
  if(selected){const key=modelChoiceKey(selected);if(!result.has(key))result.set(key,{key,...selected,displayName:selected.model,listed:false});}
  return [...result.values()].sort((a,b)=>a.provider.localeCompare(b.provider)||a.model.localeCompare(b.model,undefined,{numeric:true})||a.accessType.localeCompare(b.accessType));
}
// A choice can run on any suitable account. Keep the union of their reported
// native effort values; the router still validates each account independently.
export function reasoningCapabilities(connections:Connection[],value:ExactConfiguration){
  const efforts=connections.flatMap(account=>nativeControls(value.provider,value.model,value.accessType,account.capabilities))
    .filter(control=>['reasoning.effort','output_config.effort','effort','thinkingConfig.thinkingLevel','reasoning_effort'].includes(control.key))
    .flatMap(control=>control.options??[]).filter((item):item is string=>typeof item==='string');
  return connections.length?{modelCatalog:{entries:[{model:value.model,reasoningEfforts:[...new Set(efforts)]}]}}:{};
}
export function routingAfterDisconnect(value:TaskRouting,id:string):TaskRouting{
  const strip=(config:ExactConfiguration)=>({...config,accountPreferences:config.accountPreferences.filter(value=>value!==id)});
  return {...value,preferredAccountId:value.preferredAccountId===id?null:value.preferredAccountId,
    tasks:Object.fromEntries(Object.entries(value.tasks).map(([task,policy])=>[task,{primary:policy.primary?strip(policy.primary):null,fallbacks:policy.fallbacks.map(strip)}])) as TaskRouting['tasks']};
}

export function configurationError(code:string|null|undefined):string{
  const messages:Record<string,string>={
    agent_model_substituted:'The provider client returned a different model. This attempt was rejected.',
    agent_check_superseded:'This historical check was replaced by the native configuration system.',
    agent_model_unavailable:'This model is not available through this account.',
    agent_reasoning_effort_invalid:'This model does not support the selected reasoning setting.',
    agent_auth_unavailable:'Sign in to this account again.',
    model_access_check_failed:'The account answered, but not with the expected test reply.',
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

/** Adding an account signs it in as one step. A failed sign-in keeps the account, so retrying never adds a second. */
export async function addAccount<Status>(flow:{existingId:string|undefined;signIn:boolean;create:()=>Promise<{id:string}>;onCreated:(id:string)=>void;
  login:(id:string)=>Promise<{state:string;sessionId?:string|null}>;status:(id:string)=>Promise<Status>;onLogin:(status:Status)=>void;onDone:()=>void}){
  const id=flow.existingId??(await flow.create()).id;
  if(!flow.existingId)flow.onCreated(id);
  if(!flow.signIn){flow.onDone();return id;}
  await flow.login(id);
  flow.onLogin(await flow.status(id));
  return id;
}

/** The configuration a responsiveness check uses: the last one proven to work, else the first model listed. */
type Verified=NonNullable<Connection['capabilities']['verifiedConfigurations']>[number];
export function responsivenessCheck(connection:Pick<Connection,'capabilities'>&Partial<Pick<Connection,'provider'|'accessType'>>):{model:string;reasoningSettings:NonNullable<Verified['reasoningSettings']>}|undefined{
  const verified=connection.capabilities.verifiedConfigurations?.at(-1);
  if(verified)return {model:verified.model,reasoningSettings:verified.reasoningSettings??{}};
  // Otherwise the account's newest listed model that can answer an agent request (the engine lists them newest first).
  const kind={provider:connection.provider??'',accessType:connection.accessType??''} as Pick<Connection,'provider'|'accessType'>;
  const model=connection.capabilities.modelCatalog?.models.find(model=>agentModel(kind,model));
  return model?{model,reasoningSettings:{}}:undefined;
}
export const RESPONSE_PATIENCE_SECONDS=180;
export type ResponseState={state:'idle'}|{state:'checking';model:string}|{state:'responded';model:string;seconds:number}|
  {state:'failed';model:string;code:string|null}|{state:'no_answer';model:string};
/** Turns one poll of the check into what the account row shows. */
export function responseState(model:string,status:{state:string;errorCode:string|null},elapsedSeconds:number):ResponseState{
  if(status.state==='succeeded')return {state:'responded',model,seconds:Math.max(1,Math.round(elapsedSeconds))};
  if(status.state==='failed'||status.state==='cancelled')return {state:'failed',model,code:status.errorCode};
  return elapsedSeconds>=RESPONSE_PATIENCE_SECONDS?{state:'no_answer',model}:{state:'checking',model};
}
