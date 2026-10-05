import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {useWorkspacePreferences} from './use-workspace-preferences.js';
import {Alert,App,Button,Card,Collapse,Descriptions,Drawer,Input,InputNumber,List,Select,Space,Switch,Tag,Typography} from 'antd';
import {ArrowDown,ArrowUp,LogOut,Network,Plus,RefreshCw,ShieldCheck,X} from 'lucide-react';
import {useCallback,useEffect,useMemo,useState} from 'react';
import {siAnthropic,siGooglegemini,siOpenai} from 'simple-icons';
import {CAPABILITY_TIERS,inferCapabilityTier,reasoningEffortsForModel,type AgentAssignment,type CapabilityTier,
  type ProcessingSettings as Settings,type ReasoningEffort} from '@topomare/rockingest-core';
import {ingestApi,type WorkspaceAccess} from './api.js';

const {Title,Text,Paragraph}=Typography;
type Connection=Settings['connections'][number];
type Provider=Connection['provider'];
type LoginStatus=Awaited<ReturnType<typeof ingestApi.agentLoginStatus>>;
type TierReadinessState=Connection['capabilityTiers'][CapabilityTier];
const errorText=(error:unknown)=>error instanceof Error?error.message:t('Settings could not be updated.');
const providers=[{value:'openai',label:'OpenAI'},{value:'anthropic',label:'Anthropic'},{value:'google',label:'Google'},
  {value:'compatible',get label(){return t('Compatible API or local model');}}];
const tierLabels:Record<CapabilityTier,string>={efficient:'Efficient',balanced:'Balanced',maximum:'Maximum'};
const effortLabels:Record<ReasoningEffort,string>={model_default:'Model default',none:'None',minimal:'Minimal',low:'Low',medium:'Medium',high:'High',xhigh:'Extra high',max:'Maximum'};
const tierStateLabels:Record<TierReadinessState['state'],string>={unverified:'Not verified',verifying:'Verifying',ready:'Ready',upgrade_available:'Upgrade available',unavailable:'Unavailable'};
const delay=(milliseconds:number)=>new Promise(resolve=>setTimeout(resolve,milliseconds));
const providerLabel=(provider:string)=>providers.find(item=>item.value===provider)?.label??provider;
const tierReadiness=(connection:Connection,tier:CapabilityTier)=>connection.capabilityTiers[tier]!;
const tierModel=(connection:Connection,tier:CapabilityTier)=>tierReadiness(connection,tier).currentModel??tierReadiness(connection,tier).candidateModel??'';

function ProviderLogo({provider,size=20}:{provider:Provider;size?:number}){
  if(provider==='compatible')return <span className="provider-logo compatible"><Network aria-hidden size={size}/></span>;
  const icon=provider==='openai'?siOpenai:provider==='anthropic'?siAnthropic:siGooglegemini;
  return <span className={`provider-logo ${provider}`} title={providerLabel(provider)} aria-label={providerLabel(provider)}>
    <svg role="img" viewBox="0 0 24 24" width={size} height={size} fill="currentColor"><path d={icon.path}/></svg>
  </span>;
}

const connectionLabel=(connection:Connection)=><Space size={7}><ProviderLogo provider={connection.provider} size={16}/><span>{connection.name}</span>
  {connection.credentialFingerprintSuffix?<Text type="secondary">…{connection.credentialFingerprintSuffix}</Text>:null}</Space>;

type ModelChoice={key:string;provider:Provider;model:string;tier?:CapabilityTier};
function modelChoices(connections:Connection[],value:AgentAssignment):ModelChoice[]{
  const choices=new Map<string,ModelChoice>();
  const add=(provider:Provider,model:string,mappings:Connection['capabilities']['capabilityTierMappings'])=>{
    if(!model)return;const key=JSON.stringify([provider,model]);
    const tier=inferCapabilityTier(provider,model,mappings);
    choices.set(key,{key,provider,model,...(tier?{tier}:{})});
  };
  for(const connection of connections.filter(item=>item.enabled&&item.authenticationState==='connected')){
    const models=[...(connection.capabilities.modelCatalog?.models??[]),...(connection.capabilities.models??[]),
      ...(connection.capabilities.testedModels??[]),...(connection.capabilities.verifiedConfigurations??[]).map(item=>item.model),
      ...CAPABILITY_TIERS.flatMap(tier=>[tierReadiness(connection,tier).currentModel,tierReadiness(connection,tier).candidateModel])];
    for(const model of models)if(model)add(connection.provider,model,connection.capabilities.capabilityTierMappings);
  }
  add(value.provider,value.model,connections.find(item=>item.provider===value.provider)?.capabilities.capabilityTierMappings);
  return [...choices.values()].sort((left,right)=>providerLabel(left.provider).localeCompare(providerLabel(right.provider))||left.model.localeCompare(right.model,undefined,{numeric:true}));
}

function Assignment({label,value,connections,onChange,onRefresh}:{label:string;value:AgentAssignment;connections:Connection[];
  onChange:(value:AgentAssignment)=>void;onRefresh:()=>void}){
  const choices=useMemo(()=>modelChoices(connections,value),[connections,value]);
  const selected=JSON.stringify([value.provider,value.model]);
  const suitable=connections.filter(item=>item.provider===value.provider&&item.enabled&&item.authenticationState==='connected');
  const efforts=useMemo(()=>{
    const values=new Set<ReasoningEffort>(['model_default']);
    for(const connection of suitable)for(const effort of reasoningEffortsForModel(value.provider,value.model,connection.capabilities))values.add(effort);
    return [...values];
  },[suitable,value.model,value.provider]);
  const move=(id:string,direction:number)=>{
    const current=[...value.accountPreferences],position=current.indexOf(id),next=position+direction;
    if(position<0||next<0||next>=current.length)return;[current[position],current[next]]=[current[next]!,current[position]!];
    onChange({...value,accountPreferences:current});
  };
  return <div className="assignment-card"><div className="assignment-heading"><Text strong>{label}</Text>
    {value.capabilityTier?<Tag>{t(tierLabels[value.capabilityTier])}</Tag>:null}</div>
    <div className="assignment-fields">
      <label><Text type="secondary">{t('Exact model')}</Text><Select showSearch value={selected} onOpenChange={open=>{if(open)onRefresh();}}
        aria-label={t('{0} exact model',label)} optionFilterProp="search" options={choices.map(choice=>({value:choice.key,
          search:`${providerLabel(choice.provider)} ${choice.model}`,
          label:<Space><ProviderLogo provider={choice.provider} size={16}/><span>{choice.model}</span>{choice.tier?<Tag>{t(tierLabels[choice.tier])}</Tag>:null}</Space>}))}
        onChange={key=>{const choice=choices.find(item=>item.key===key)!;onChange({provider:choice.provider,model:choice.model,
          ...(choice.tier?{capabilityTier:choice.tier}:{}),reasoningEffort:'model_default',accountPreferences:[]});}}/></label>
      <label><Text type="secondary">{t('Reasoning effort')}</Text><Select value={value.reasoningEffort??'model_default'}
        aria-label={t('{0} reasoning effort',label)} options={efforts.map(effort=>({value:effort,label:t(effortLabels[effort])}))}
        onChange={(reasoningEffort:ReasoningEffort)=>onChange({...value,reasoningEffort})}/></label>
      <label><Text type="secondary">{t('Preferred accounts')}</Text><Select mode="multiple" value={value.accountPreferences}
        placeholder={t('Any suitable connected account')} aria-label={t('{0} preferred accounts',label)}
        options={suitable.map(connection=>({value:connection.id,label:connectionLabel(connection)}))}
        onChange={accountPreferences=>onChange({...value,accountPreferences})}/></label>
    </div>
    {value.accountPreferences.length?<div className="preference-order"><Text type="secondary">{t('Preference order')}</Text>
      {value.accountPreferences.map((id,index)=>{const connection=suitable.find(item=>item.id===id);if(!connection)return null;return <div key={id} className="preference-item">
        <Text>{index+1}</Text>{connectionLabel(connection)}<Button size="small" aria-label={t('Move account up')} icon={<ArrowUp size={13}/>} disabled={index===0} onClick={()=>move(id,-1)}/>
        <Button size="small" aria-label={t('Move account down')} icon={<ArrowDown size={13}/>} disabled={index===value.accountPreferences.length-1} onClick={()=>move(id,1)}/>
      </div>;})}</div>:<Text type="secondary">{t('Rockingest may use any connected account that supports this exact configuration.')}</Text>}
  </div>;
}

function ConnectionSetup({open,onClose,onSaved}:{open:boolean;onClose:()=>void;onSaved:()=>void}){
  const [name,setName]=useState(''),[provider,setProvider]=useState<Provider>('openai'),[accessType,setAccessType]=useState<Connection['accessType']>('subscription');
  const [endpoint,setEndpoint]=useState(''),[apiKey,setApiKey]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const save=async()=>{setBusy(true);try{await ingestApi.createAgentConnection({name:name||providerLabel(provider),provider,accessType,
    ...(accessType==='api'?{...(apiKey?{apiKey}:{}),...(endpoint?{endpoint}:{})}:{})});setApiKey('');setName('');setEndpoint('');setError(undefined);onSaved();onClose();}
    catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <Drawer title={t('Add AI account')} open={open} onClose={()=>{setApiKey('');onClose();}} width={460}
    footer={<Button type="primary" loading={busy} onClick={()=>void save()}>{t('Add account')}</Button>}><Space direction="vertical" className="full-width" size="middle">
      <Text>{t('Provider')}</Text><Select aria-label={t('AI provider')} value={provider} options={providers.map(item=>({...item,label:<Space><ProviderLogo provider={item.value as Provider} size={18}/>{item.label}</Space>}))}
        onChange={value=>{setProvider(value);if(value==='compatible')setAccessType('api');}}/>
      <Text>{t('Access')}</Text><Select aria-label={t('Provider access')} value={accessType} onChange={setAccessType} options={provider==='compatible'?[{value:'api',label:'API'}]:[{value:'subscription',label:t('Provider subscription')},{value:'api',label:'API'}]}/>
      <Text>{t('Account name')}</Text><Input aria-label={t('Account name')} placeholder={t('Optional display name')} value={name} onChange={event=>setName(event.target.value)}/>
      {accessType==='api'?<><Text>{t('API credential')}</Text><Input.Password aria-label={t('API credential')} autoComplete="new-password" value={apiKey} onChange={event=>setApiKey(event.target.value)}/>
        <Text>{t('Endpoint')} {provider==='compatible'?'':t('(optional)')}</Text><Input aria-label={t('API endpoint')} placeholder={provider==='compatible'?'https://…/v1':t('Default provider endpoint')} value={endpoint} onChange={event=>setEndpoint(event.target.value)}/></>:
        <Paragraph type="secondary">{t('After adding the account, sign in through the provider’s own login page. Rockingest stores its credential privately.')}</Paragraph>}
      {error?<Alert type="error" message={error}/>:null}</Space></Drawer>;
}

function TierReadiness({connection,tier,busy,onVerify}:{connection:Connection;tier:CapabilityTier;busy:boolean;onVerify:(tier:CapabilityTier)=>void}){
  const value=tierReadiness(connection,tier),color=value.state==='ready'?'green':value.state==='verifying'?'blue':value.state==='upgrade_available'?'gold':value.state==='unavailable'?'default':'orange';
  return <div className="tier-readiness"><Space wrap><Text strong>{t(tierLabels[tier])}</Text><Tag color={color}>{t(tierStateLabels[value.state])}</Tag></Space>
    <Text type="secondary">{value.currentModel??value.candidateModel??t('No model mapped')}</Text>{value.errorCode?<Text type="danger">{value.errorCode.replace(/^agent_/u,'').replaceAll('_',' ')}</Text>:null}
    {value.state!=='ready'&&value.state!=='verifying'&&value.state!=='unavailable'?<Button size="small" icon={<ShieldCheck size={14}/>} loading={busy} onClick={()=>onVerify(tier)}>{t('Verify configuration')}</Button>:null}</div>;
}

function ConnectionControls({connection,onUpdated}:{connection:Connection;onUpdated:()=>void}){
  const [login,setLogin]=useState<LoginStatus>(),[code,setCode]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const [mappings,setMappings]=useState<Partial<Record<CapabilityTier,string>>>(()=>({...connection.capabilities.capabilityTierMappings}));
  useEffect(()=>{setMappings({...connection.capabilities.capabilityTierMappings});},[connection.id,connection.capabilities.capabilityTierMappings]);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();setError(undefined);onUpdated();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(!login||!['starting','awaiting_user','checking'].includes(login.state))return;const timer=setInterval(()=>void ingestApi.agentLoginStatus(connection.id).then(value=>{setLogin(value);if(value.state==='connected')onUpdated();}).catch(error=>setError(errorText(error))),2000);return()=>clearInterval(timer);},[connection.id,login?.state,onUpdated]);
  const verify=async(tier:CapabilityTier)=>{const test=await ingestApi.verifyAgentCapabilityTier(connection.id,tier);onUpdated();for(let count=0;count<90;count++){const status=await ingestApi.agentConnectionTest(connection.id,test.testId);if(status.state==='succeeded'){onUpdated();return;}if(status.state==='failed')throw new Error(status.errorCode??t('Capability verification failed.'));await delay(2000);}throw new Error(t('Capability verification is still running.'));};
  return <Space direction="vertical" className="full-width" size="middle"><Space wrap>
    {connection.accessType==='subscription'&&connection.authenticationState!=='disconnected'?<Button loading={busy} onClick={()=>void action(async()=>{await ingestApi.agentLogin(connection.id);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Sign in')}</Button>:null}
    <Button icon={<RefreshCw size={14}/>} loading={busy} disabled={connection.authenticationState!=='connected'} onClick={()=>void action(()=>ingestApi.refreshAgentModelCatalog(connection.id))}>{t('Refresh model catalog')}</Button>
    {login?.sessionId&&['starting','awaiting_user','checking'].includes(login.state)?<Button icon={<X size={14}/>} onClick={()=>void action(async()=>{await ingestApi.cancelAgentLogin(connection.id,login.sessionId!);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Cancel sign-in')}</Button>:null}</Space>
    {login?.verificationUri?<div className="connection-login"><a href={login.verificationUri} target="_blank" rel="noreferrer">{t('Continue on the provider’s login page')}</a>{login.userCode?<Paragraph copyable>{login.userCode}</Paragraph>:null}
      {login.needsCode?<Space><Input.Password aria-label={t('Provider authorization code')} autoComplete="off" value={code} onChange={event=>setCode(event.target.value)}/><Button disabled={!code} onClick={()=>void action(async()=>{await ingestApi.agentLoginCode(connection.id,code);setCode('');setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Complete sign-in')}</Button></Space>:null}</div>:null}
    <div className="tier-grid">{CAPABILITY_TIERS.map(tier=><TierReadiness key={tier} connection={connection} tier={tier} busy={busy} onVerify={tier=>void action(()=>verify(tier))}/>)}</div>
    {connection.provider==='compatible'?<Card size="small" title={t('Capability tier mappings')}><Paragraph type="secondary">{t('Map each optional category to one exact model exposed by this endpoint.')}</Paragraph><Space direction="vertical" className="full-width">{CAPABILITY_TIERS.map(tier=><Input key={tier} aria-label={t('{0} model',t(tierLabels[tier]))} addonBefore={t(tierLabels[tier])} value={mappings[tier]??''} onChange={event=>setMappings(current=>({...current,[tier]:event.target.value||undefined}))}/>)}<Button onClick={()=>void action(()=>ingestApi.setAgentCapabilityTierMappings(connection.id,mappings))}>{t('Save mappings')}</Button></Space></Card>:null}
    <Space wrap><Button danger icon={<LogOut size={14}/>} loading={busy} disabled={connection.assignedRoutes.length>0||connection.authenticationState==='disconnected'} onClick={()=>void action(()=>ingestApi.disconnectAgentConnection(connection.id))}>{t('Disconnect')}</Button>
      {connection.assignedRoutes.length?<Text type="secondary">{t('Preferred for: {0}',connection.assignedRoutes.join(', '))}</Text>:null}</Space>{error||login?.errorCode?<Alert type="error" message={error??login?.errorCode}/>:null}</Space>;
}

const activityItems=(activity:Settings['activity'])=>[
  {key:'attempts',label:t('Attempts'),children:activity.attempts},{key:'success',label:t('Succeeded'),children:activity.succeeded},
  {key:'failed',label:t('Failed'),children:activity.failed},{key:'active',label:t('Active'),children:activity.active},
  {key:'input',label:t('Input tokens'),children:activity.inputTokens?.toLocaleString()??t('Not reported')},
  {key:'output',label:t('Output tokens'),children:activity.outputTokens?.toLocaleString()??t('Not reported')}
];

export function ProcessingSettingsScreen({access}:{access:WorkspaceAccess}){
  useWorkspacePreferences();const {message}=App.useApp();const [settings,setSettings]=useState<Settings>(),[draft,setDraft]=useState<Settings>(),[error,setError]=useState<string>(),[dirty,setDirty]=useState(false),[busy,setBusy]=useState(false),[adding,setAdding]=useState(false);
  const load=useCallback(async()=>{try{const value=await ingestApi.processingSettings();setSettings(value);setDraft(current=>dirty&&current?{...current,connections:value.connections,activity:value.activity,health:value.health}:value);setError(undefined);}catch(error){setError(errorText(error));}},[dirty]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);return()=>clearInterval(timer);},[load]);
  const update=(change:Partial<Settings>)=>{setDraft(current=>current?{...current,...change}:current);setDirty(true);};
  const refreshCatalogs=useCallback(()=>{if(!settings)return;void Promise.all(settings.connections.filter(item=>item.enabled&&item.authenticationState==='connected'&&item.accessType==='api').map(item=>ingestApi.refreshAgentModelCatalog(item.id).catch(()=>undefined))).then(()=>load());},[load,settings]);
  const save=async(label:string)=>{if(!draft)return;setBusy(true);try{const input={requestId:crypto.randomUUID(),expectedRevision:draft.revision,sourceDefaults:draft.sourceDefaults,assignments:draft.assignments};let result=await ingestApi.saveProcessingSettings(input);
    if(result.state==='verifying'){void message.info(t('Verifying the exact model and reasoning setting before saving.'));await Promise.all(result.tests.map(async test=>{for(let count=0;count<90;count++){const status=await ingestApi.agentConnectionTest(test.connectionId,test.testId);if(status.state==='succeeded')return;if(status.state==='failed')throw new Error(status.errorCode??t('Capability verification failed.'));if(count===89)throw new Error(t('Capability verification is still running.'));await delay(2000);}}));result=await ingestApi.saveProcessingSettings(input);}
    if(result.state!=='saved')throw new Error(t('Capability verification is still running.'));setDirty(false);setDraft(undefined);setError(undefined);void message.success(label);const next=await ingestApi.processingSettings();setSettings(next);setDraft(next);
  }catch(error){setError(errorText(error));}finally{setBusy(false);}};
  const pause=async()=>{if(!settings)return;setBusy(true);try{const current=await ingestApi.automationControl();await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:current.revision,action:settings.health.paused?'continue':'suspend'});await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <div className="settings-page"><div className="page-heading"><div><Title level={2}>{t('Settings')}</Title><Paragraph type="secondary">{t('Source defaults, AI assignments, account activity and system health.')}</Paragraph></div></div>{error?<Alert type="error" message={error}/>:null}
    {draft&&settings?<Space direction="vertical" className="full-width" size="large">
      <Card title={t('Source defaults')} extra={<Button loading={busy} disabled={!dirty} onClick={()=>void save(t('Defaults saved.'))}>{t('Save defaults')}</Button>}><Paragraph type="secondary">{t('These defaults apply to new URLs. Existing sources keep their own schedule and scope.')}</Paragraph><Space wrap><Text>{t('Check every')}</Text><InputNumber aria-label={t('Default days between checks')} min={5/1440} max={365} value={draft.sourceDefaults.checkIntervalMinutes/1440} onChange={days=>{if(days)update({sourceDefaults:{...draft.sourceDefaults,checkIntervalMinutes:Math.round(days*1440)}});}}/><Text>{t('days')}</Text><Select aria-label={t('Default capture scope')} value={draft.sourceDefaults.scope} onChange={scope=>update({sourceDefaults:{...draft.sourceDefaults,scope}})} options={[{value:'website',label:t('Same website')},{value:'section',label:t('This section')},{value:'page',label:t('This page')}]}/></Space></Card>
      <Card title={t('Connected accounts')} extra={<Button icon={<Plus size={16}/>} onClick={()=>setAdding(true)}>{t('Add account')}</Button>}><Paragraph type="secondary">{t('Add multiple accounts from each provider. Assignment preferences are optional; accounts stay available when they are not preferred.')}</Paragraph>
        <List className="connection-list" dataSource={settings.connections} renderItem={connection=><List.Item key={connection.id}><Card size="small" className="connection-card" title={<Space wrap><ProviderLogo provider={connection.provider} size={24}/><Text strong>{connection.name}</Text><Tag>{providerLabel(connection.provider)}</Tag>{connection.credentialFingerprintSuffix?<Text type="secondary">…{connection.credentialFingerprintSuffix}</Text>:null}</Space>}>
          <Descriptions size="small" column={{xs:1,sm:2}} items={[{key:'auth',label:t('Authentication'),children:<Tag color={connection.authenticationState==='connected'?'green':'default'}>{t(connection.authenticationState==='connected'?'Connected':connection.authenticationState==='disconnected'?'Disconnected':'Sign-in required')}</Tag>},
            {key:'status',label:t('Provider status'),children:<Tag color={connection.providerStatus.state==='available'?'green':connection.providerStatus.state==='limited'?'gold':connection.providerStatus.state==='unavailable'?'red':'default'}>{t(connection.providerStatus.state)}</Tag>},
            {key:'routes',label:t('Account preference'),children:connection.assignedRoutes.length?connection.assignedRoutes.join(', '):t('Available automatically')},{key:'models',label:t('Verified configurations'),children:connection.capabilities.verifiedConfigurations?.length??connection.capabilities.testedModels?.length??0}]}/>
          <Descriptions size="small" column={{xs:2,sm:4}} items={activityItems(connection.activity).slice(0,4)}/><Collapse ghost items={[{key:'manage',label:t('Manage account'),children:<ConnectionControls connection={connection} onUpdated={load}/>}]} /></Card></List.Item>}/></Card>
      <Card title={t('Assignments')} extra={<Button type="primary" loading={busy} disabled={!dirty} onClick={()=>void save(t('Assignments saved. New attempts use these exact configurations.'))}>{t('Save assignments')}</Button>}>
        <Paragraph type="secondary">{t('Each assignment pins an exact provider model and reasoning setting. Categories indicate the expected capability. Preferred accounts are tried in order, followed by any other suitable account.')}</Paragraph>
        <Assignment label={t('Default processing')} value={draft.assignments.default} connections={settings.connections} onRefresh={refreshCatalogs} onChange={value=>update({assignments:{...draft.assignments,default:value}})}/>
        <Collapse ghost items={[{key:'roles',label:t('Task-specific assignments'),children:<Space direction="vertical" className="full-width" size="middle">{(['extraction','verification','recovery'] as const).map(role=><div key={role}><Space><Text>{t(role[0]!.toUpperCase()+role.slice(1))}</Text><Switch aria-label={t('{0} override',role)} checked={Boolean(draft.assignments.overrides[role])} onChange={checked=>{const overrides={...draft.assignments.overrides};if(checked)overrides[role]={...draft.assignments.default,accountPreferences:[...draft.assignments.default.accountPreferences]};else delete overrides[role];update({assignments:{...draft.assignments,overrides}});}}/></Space>{draft.assignments.overrides[role]?<Assignment label={t('{0} assignment',role)} value={draft.assignments.overrides[role]!} connections={settings.connections} onRefresh={refreshCatalogs} onChange={value=>update({assignments:{...draft.assignments,overrides:{...draft.assignments.overrides,[role]:value}}})}/>:null}</div>)}</Space>}]} /></Card>
      <Card title={t('Activity')}><Paragraph type="secondary">{t('Observed attempts and provider-reported token counts. Provider limits are shown only when a provider reports them.')}</Paragraph><Descriptions column={{xs:1,sm:2,md:3}} items={activityItems(settings.activity)}/></Card>
      <Card title={t('System health')}><Descriptions column={{xs:1,sm:2}} items={[{key:'processing',label:t('Processing'),children:settings.health.paused?t('Paused'):t('Active')},{key:'calls',label:t('Active agent calls'),children:settings.health.activeCalls},{key:'delivery',label:t('Pending deliveries'),children:settings.health.pendingDeliveries},{key:'waiting',label:t('Waiting deliveries'),children:settings.health.waitingDeliveries},{key:'backup',label:t('Latest backup'),children:settings.health.backupCompletedAt?new Date(settings.health.backupCompletedAt).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB'):t('No completed backup')},{key:'fresh',label:t('Backup health'),children:<Tag color={settings.health.backupFresh?'green':'gold'}>{settings.health.backupFresh?t('Current'):t('Needs attention')}</Tag>}]}/>{access.operate?<Collapse ghost items={[{key:'admin',label:t('Administration'),children:<Button loading={busy} onClick={()=>void pause()}>{settings.health.paused?t('Resume background processing'):t('Pause background processing')}</Button>}]} />:null}</Card>
    </Space>:null}<ConnectionSetup open={adding} onClose={()=>setAdding(false)} onSaved={()=>void load()}/></div>;
}
