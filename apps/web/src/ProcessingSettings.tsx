import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {useWorkspacePreferences} from './use-workspace-preferences.js';
import {Alert,App,Button,Card,Collapse,Descriptions,Drawer,Input,InputNumber,List,Select,Space,Switch,Tag,Typography} from 'antd';
import {ArrowDown,ArrowUp,LogOut,Network,Plus,RefreshCw,X} from 'lucide-react';
import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {siAnthropic,siGooglegemini,siOpenai} from 'simple-icons';
import {inferCapabilityTier,reasoningEffortsForModel,type AgentAssignment,type CapabilityTier,
  type ProcessingSettings as Settings,type ReasoningEffort} from '@topomare/rockingest-core';
import {ingestApi,type WorkspaceAccess} from './api.js';
import {availableModels,configurationError,draftAfterDisconnect} from './processingSettingsState.js';

const {Title,Text,Paragraph}=Typography;
type Connection=Settings['connections'][number];
type Provider=Connection['provider'];
type LoginStatus=Awaited<ReturnType<typeof ingestApi.agentLoginStatus>>;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('Settings could not be updated.');
const providers=[{value:'openai',label:'OpenAI'},{value:'anthropic',label:'Anthropic'},{value:'google',label:'Google'},
  {value:'compatible',get label(){return t('Compatible API or local model');}}];
const tierLabels:Record<CapabilityTier,string>={efficient:'Efficient',balanced:'Balanced',maximum:'Maximum'};
const effortLabels:Record<ReasoningEffort,string>={model_default:'Model default',none:'None',minimal:'Minimal',low:'Low',medium:'Medium',high:'High',xhigh:'Extra high',max:'Maximum'};
const delay=(milliseconds:number)=>new Promise(resolve=>setTimeout(resolve,milliseconds));
const providerLabel=(provider:string)=>providers.find(item=>item.value===provider)?.label??provider;

function ProviderLogo({provider,size=20}:{provider:Provider;size?:number}){
  if(provider==='compatible')return <span className="provider-logo compatible"><Network aria-hidden size={size}/></span>;
  const icon=provider==='openai'?siOpenai:provider==='anthropic'?siAnthropic:siGooglegemini;
  return <span className={`provider-logo ${provider}`} title={providerLabel(provider)} aria-label={providerLabel(provider)}>
    <svg role="img" viewBox="0 0 24 24" width={size} height={size} fill="currentColor"><path d={icon.path}/></svg>
  </span>;
}

const connectionLabel=(connection:Connection)=><Space size={7}><ProviderLogo provider={connection.provider} size={16}/><span>{connection.name}</span>
  {connection.credentialFingerprintSuffix?<Text type="secondary">…{connection.credentialFingerprintSuffix}</Text>:null}</Space>;


function Assignment({label,value,connections,onChange,onRefresh,busy}:{label:string;value:AgentAssignment;connections:Connection[];busy:boolean;
  onChange:(value:AgentAssignment)=>void;onRefresh:()=>void}){
  const choices=useMemo(()=>availableModels(connections,value),[connections,value]);
  const selected=JSON.stringify([value.provider,value.model]);
  const suitable=connections.filter(item=>item.provider===value.provider&&item.enabled&&item.authenticationState==='connected');
  const efforts=useMemo(()=>{
    const values=new Set<ReasoningEffort>(['model_default']);
    for(const connection of suitable)for(const effort of reasoningEffortsForModel(value.provider,value.model,connection.capabilities))values.add(effort);
    if(value.reasoningEffort)values.add(value.reasoningEffort);return [...values];
  },[suitable,value.model,value.provider,value.reasoningEffort]);
  const move=(id:string,direction:number)=>{
    const current=[...value.accountPreferences],position=current.indexOf(id),next=position+direction;
    if(position<0||next<0||next>=current.length)return;[current[position],current[next]]=[current[next]!,current[position]!];
    onChange({...value,accountPreferences:current});
  };
  return <div className="assignment-card"><div className="assignment-heading"><Text strong>{label}</Text>
    {value.capabilityTier?<Tag>{t(tierLabels[value.capabilityTier])}</Tag>:null}</div>
    <div className="assignment-fields">
      <label><Text type="secondary">{t('Exact model')}</Text><Select disabled={busy} showSearch value={selected} onOpenChange={open=>{if(open)onRefresh();}}
        aria-label={t('{0} exact model',label)} optionFilterProp="search" options={choices.map(choice=>({value:choice.key,
          search:`${providerLabel(choice.provider)} ${choice.model} ${choice.displayName}`,
          label:<Space><ProviderLogo provider={choice.provider} size={16}/><span>{choice.displayName}</span>{!choice.listed?<Tag>{t('Previously selected or checked')}</Tag>:null}</Space>}))}
        onChange={key=>{const choice=choices.find(item=>item.key===key)!;onChange({provider:choice.provider,model:choice.model,
          ...(inferCapabilityTier(choice.provider,choice.model)?{capabilityTier:inferCapabilityTier(choice.provider,choice.model)!}:{}),reasoningEffort:'model_default',accountPreferences:[]});}}/></label>
      <label><Text type="secondary">{t('Reasoning effort')}</Text><Select disabled={busy} value={value.reasoningEffort??'model_default'}
        aria-label={t('{0} reasoning effort',label)} options={efforts.map(effort=>({value:effort,label:t(effortLabels[effort])}))}
        onChange={(reasoningEffort:ReasoningEffort)=>onChange({...value,reasoningEffort})}/></label>
      <label><Text type="secondary">{t('Preferred accounts')}</Text><Select disabled={busy} mode="multiple" value={value.accountPreferences}
        placeholder={t('Any suitable connected account')} aria-label={t('{0} preferred accounts',label)}
        options={suitable.map(connection=>({value:connection.id,label:connectionLabel(connection)}))}
        onChange={accountPreferences=>onChange({...value,accountPreferences})}/></label>
    </div>
    {value.accountPreferences.length?<div className="preference-order"><Text type="secondary">{t('Preference order')}</Text>
      {value.accountPreferences.map((id,index)=>{const connection=suitable.find(item=>item.id===id);if(!connection)return null;return <div key={id} className="preference-item">
        <Text>{index+1}</Text>{connectionLabel(connection)}<Button size="small" aria-label={t('Move account up')} icon={<ArrowUp size={13}/>} disabled={busy||index===0} onClick={()=>move(id,-1)}/>
        <Button size="small" aria-label={t('Move account down')} icon={<ArrowDown size={13}/>} disabled={busy||index===value.accountPreferences.length-1} onClick={()=>move(id,1)}/>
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

function ConnectionControls({connection,onUpdated,onDisconnect}:{connection:Connection;onUpdated:()=>void;onDisconnect:()=>Promise<void>}){
  const [login,setLogin]=useState<LoginStatus>(),[code,setCode]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();setError(undefined);onUpdated();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(!login||!['starting','awaiting_user','checking'].includes(login.state))return;const timer=setInterval(()=>void ingestApi.agentLoginStatus(connection.id).then(value=>{setLogin(value);if(value.state==='connected')onUpdated();}).catch(error=>setError(errorText(error))),2000);return()=>clearInterval(timer);},[connection.id,login?.state,onUpdated]);
  return <Space direction="vertical" className="full-width" size="middle"><Space wrap>
    {connection.accessType==='subscription'&&connection.authenticationState!=='disconnected'?<Button loading={busy} onClick={()=>void action(async()=>{await ingestApi.agentLogin(connection.id);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Sign in')}</Button>:null}
    <Button icon={<RefreshCw size={14}/>} loading={busy} disabled={connection.authenticationState!=='connected'} onClick={()=>void action(()=>ingestApi.refreshAgentModelCatalog(connection.id))}>{t('Refresh model catalog')}</Button>
    {login?.sessionId&&['starting','awaiting_user','checking'].includes(login.state)?<Button icon={<X size={14}/>} onClick={()=>void action(async()=>{await ingestApi.cancelAgentLogin(connection.id,login.sessionId!);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Cancel sign-in')}</Button>:null}</Space>
    {login?.verificationUri?<div className="connection-login"><a href={login.verificationUri} target="_blank" rel="noreferrer">{t('Continue on the provider’s login page')}</a>{login.userCode?<Paragraph copyable>{login.userCode}</Paragraph>:null}
      {login.needsCode?<Space><Input.Password aria-label={t('Provider authorization code')} autoComplete="off" value={code} onChange={event=>setCode(event.target.value)}/><Button disabled={!code} onClick={()=>void action(async()=>{await ingestApi.agentLoginCode(connection.id,code);setCode('');setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Complete sign-in')}</Button></Space>:null}</div>:null}
    <Paragraph type="secondary">{t('Model access is checked automatically when you save assignments. The check reads a small test image and returns structured output; it uses a small amount of provider usage.')}</Paragraph>
    {connection.capabilities.modelCatalog?<><Space wrap><Tag color={connection.capabilities.modelCatalog.stale?'gold':'default'}>{t(connection.capabilities.modelCatalog.stale?'Catalog needs refresh':'Catalog retrieved')}</Tag>
      <Text type="secondary">{connection.capabilities.modelCatalog.source==='subscription_client'?t('Official provider client'):t('Provider API')}</Text>
      {connection.capabilities.modelCatalog.fetchedAt?<Text type="secondary">{new Date(connection.capabilities.modelCatalog.fetchedAt).toLocaleString()}</Text>:null}</Space>
      {connection.capabilities.modelCatalog.errorCode?<Alert type="warning" message={t(configurationError(connection.capabilities.modelCatalog.errorCode))}/>:null}
      <Space wrap>{connection.capabilities.modelCatalog.models.map(model=><Tag key={model}>{model}</Tag>)}</Space></>:null}
    <Space wrap><Button danger icon={<LogOut size={14}/>} loading={busy} disabled={connection.authenticationState==='disconnected'} onClick={()=>void action(onDisconnect)}>{t('Disconnect')}</Button>
      {connection.assignedRoutes.length?<Text type="secondary">{t('Preferred for: {0}',connection.assignedRoutes.join(', '))}</Text>:null}</Space>{error||login?.errorCode?<Alert type="error" message={error??t(configurationError(login?.errorCode))}/>:null}</Space>;
}

const activityItems=(activity:Settings['activity'])=>[
  {key:'attempts',label:t('Attempts'),children:activity.attempts},{key:'success',label:t('Succeeded'),children:activity.succeeded},
  {key:'failed',label:t('Failed'),children:activity.failed},{key:'active',label:t('Active'),children:activity.active},
  {key:'input',label:t('Input tokens'),children:activity.inputTokens?.toLocaleString()??t('Not reported')},
  {key:'output',label:t('Output tokens'),children:activity.outputTokens?.toLocaleString()??t('Not reported')}
];

export function ProcessingSettingsScreen({access}:{access:WorkspaceAccess}){
  useWorkspacePreferences();const {message}=App.useApp();const [settings,setSettings]=useState<Settings>(),[draft,setDraft]=useState<Settings>(),[error,setError]=useState<string>(),[dirty,setDirty]=useState(false),[busy,setBusy]=useState(false),[adding,setAdding]=useState(false),[refreshing,setRefreshing]=useState(false);
  const catalogRefresh=useRef(false),mounted=useRef(true);
  type Check=Extract<Awaited<ReturnType<typeof ingestApi.saveProcessingSettings>>,{state:'verifying'}>['tests'][number];
  const [checks,setChecks]=useState<Check[]>([]);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const load=useCallback(async()=>{try{const value=await ingestApi.processingSettings();setSettings(value);setDraft(current=>dirty&&current?{...current,connections:value.connections,activity:value.activity,health:value.health}:value);}catch(error){setError(current=>current??errorText(error));}},[dirty]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);return()=>clearInterval(timer);},[load]);
  const update=(change:Partial<Settings>)=>{setDraft(current=>current?{...current,...change}:current);setDirty(true);};
  const refreshCatalogs=useCallback(()=>{if(!settings||catalogRefresh.current)return;catalogRefresh.current=true;setRefreshing(true);
    void (async()=>{try{for(const connection of settings.connections.filter(item=>item.enabled&&item.authenticationState==='connected')){
      await ingestApi.refreshAgentModelCatalog(connection.id).catch(error=>setError(errorText(error)));
    }await load();}finally{catalogRefresh.current=false;if(mounted.current)setRefreshing(false);}})();},[load,settings]);
  const disconnect=async(id:string)=>{if(!settings)return;await ingestApi.disconnectAgentConnection(id,settings.revision);
    const next=await ingestApi.processingSettings();setSettings(next);setDraft(current=>dirty&&current?draftAfterDisconnect(current,next,id):next);};
  const save=async(label:string)=>{if(!draft)return;setBusy(true);setError(undefined);setChecks([]);
    const input={requestId:crypto.randomUUID(),expectedRevision:draft.revision,sourceDefaults:draft.sourceDefaults,assignments:draft.assignments};
    try{for(let attempt=0;attempt<150&&mounted.current;attempt++){
      const result=await ingestApi.saveProcessingSettings(input);
      if(result.state==='saved'){setDirty(false);setError(undefined);setChecks([]);void message.success(label);
        const next=await ingestApi.processingSettings();setSettings(next);setDraft(next);return;}
      setChecks(result.tests);await delay(2000);
      const latest=await Promise.all(result.tests.map(async test=>({...test,...await ingestApi.agentConnectionTest(test.connectionId,test.testId)})));
      if(mounted.current)setChecks(latest);
    }if(mounted.current)throw new Error(t('Checks are still running. Your changes have not been saved yet.'));}
    catch(error){if(mounted.current)setError(errorText(error));}finally{if(mounted.current)setBusy(false);}};
  const pause=async()=>{if(!settings)return;setBusy(true);try{const current=await ingestApi.automationControl();await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:current.revision,action:settings.health.paused?'continue':'suspend'});await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <div className="settings-page"><div className="page-heading"><div><Title level={2}>{t('Settings')}</Title><Paragraph type="secondary">{t('Source defaults, AI assignments, account activity and system health.')}</Paragraph></div></div>{error?<Alert type="error" message={error}/>:null}
    {draft&&settings?<Space direction="vertical" className="full-width" size="large">
      <Card title={t('Source defaults')} extra={<Button loading={busy} disabled={!dirty} onClick={()=>void save(t('Defaults saved.'))}>{t('Save defaults')}</Button>}><Paragraph type="secondary">{t('These defaults apply to new URLs. Existing sources keep their own schedule and scope.')}</Paragraph><Space wrap><Text>{t('Check every')}</Text><InputNumber aria-label={t('Default days between checks')} min={5/1440} max={365} value={draft.sourceDefaults.checkIntervalMinutes/1440} onChange={days=>{if(days)update({sourceDefaults:{...draft.sourceDefaults,checkIntervalMinutes:Math.round(days*1440)}});}}/><Text>{t('days')}</Text><Select aria-label={t('Default capture scope')} value={draft.sourceDefaults.scope} onChange={scope=>update({sourceDefaults:{...draft.sourceDefaults,scope}})} options={[{value:'website',label:t('Same website')},{value:'section',label:t('This section')},{value:'page',label:t('This page')}]}/></Space></Card>
      <Card title={t('Connected accounts')} extra={<Button icon={<Plus size={16}/>} onClick={()=>setAdding(true)}>{t('Add account')}</Button>}><Paragraph type="secondary">{t('Add multiple accounts from each provider. Assignment preferences are optional; accounts stay available when they are not preferred.')}</Paragraph>
        <List className="connection-list" dataSource={settings.connections} renderItem={connection=><List.Item key={connection.id}><Card size="small" className="connection-card" title={<Space wrap><ProviderLogo provider={connection.provider} size={24}/><Text strong>{connection.name}</Text><Tag>{providerLabel(connection.provider)}</Tag>{connection.credentialFingerprintSuffix?<Text type="secondary">…{connection.credentialFingerprintSuffix}</Text>:null}</Space>}>
          <Descriptions size="small" column={{xs:1,sm:2}} items={[{key:'auth',label:t('Authentication'),children:<Tag color={connection.authenticationState==='connected'?'green':'default'}>{t(connection.authenticationState==='connected'?'Connected':connection.authenticationState==='disconnected'?'Disconnected':'Sign-in required')}</Tag>},
            {key:'status',label:t('Provider status'),children:<Tag color={connection.providerStatus.state==='available'?'green':connection.providerStatus.state==='limited'?'gold':connection.providerStatus.state==='unavailable'?'red':'default'}>{t(connection.providerStatus.state)}</Tag>},
            {key:'routes',label:t('Account preference'),children:connection.assignedRoutes.length?connection.assignedRoutes.join(', '):t('Available automatically')},{key:'models',label:t('Verified configurations'),children:connection.capabilities.verifiedConfigurations?.length??connection.capabilities.testedModels?.length??0}]}/>
          <Descriptions size="small" column={{xs:2,sm:4}} items={activityItems(connection.activity).slice(0,4)}/><Collapse ghost items={[{key:'manage',label:t('Manage account'),children:<ConnectionControls connection={connection} onUpdated={load} onDisconnect={()=>disconnect(connection.id)}/>}]} /></Card></List.Item>}/></Card>
      <Card title={<Space>{t('Assignments')}{dirty?<Tag color="gold">{t('Unsaved changes')}</Tag>:null}</Space>} extra={<Button type="primary" loading={busy} disabled={!dirty} onClick={()=>void save(t('Assignments saved. New attempts use these exact configurations.'))}>{t('Save assignments')}</Button>}>
        <Paragraph type="secondary">{t('Each assignment uses an exact model and reasoning setting. Categories describe the expected reasoning for defaults. Preferred accounts are tried in order, followed by any other suitable account.')}</Paragraph>
        {refreshing?<Text type="secondary">{t('Refreshing account model catalogs…')}</Text>:null}
        {checks.length?<Alert type="info" message={t('Checking the selected configurations before saving.')} description={<Space direction="vertical">{checks.map(check=><Text key={check.testId}>
          {settings.connections.find(item=>item.id===check.connectionId)?.name}: {check.model} · {check.reasoningEffort} — {t(check.state)}
          {check.errorCode?`: ${t(configurationError(check.errorCode))}`:''}</Text>)}</Space>}/>:null}
        <Assignment label={t('Default processing')} value={draft.assignments.default} connections={settings.connections} busy={busy} onRefresh={refreshCatalogs} onChange={value=>update({assignments:{...draft.assignments,default:value}})}/>
        <Collapse ghost items={[{key:'roles',label:t('Task-specific assignments'),children:<Space direction="vertical" className="full-width" size="middle">{(['extraction','verification','recovery'] as const).map(role=><div key={role}><Space><Text>{t(role[0]!.toUpperCase()+role.slice(1))}</Text><Switch disabled={busy} aria-label={t('{0} override',role)} checked={Boolean(draft.assignments.overrides[role])} onChange={checked=>{const overrides={...draft.assignments.overrides};if(checked)overrides[role]={...draft.assignments.default,accountPreferences:[...draft.assignments.default.accountPreferences]};else delete overrides[role];update({assignments:{...draft.assignments,overrides}});}}/></Space>{draft.assignments.overrides[role]?<Assignment label={t('{0} assignment',role)} value={draft.assignments.overrides[role]!} connections={settings.connections} busy={busy} onRefresh={refreshCatalogs} onChange={value=>update({assignments:{...draft.assignments,overrides:{...draft.assignments.overrides,[role]:value}}})}/>:null}</div>)}</Space>}]} /></Card>
      <Card title={t('Activity')}><Paragraph type="secondary">{t('Observed attempts and provider-reported token counts. Provider limits are shown only when a provider reports them.')}</Paragraph><Descriptions column={{xs:1,sm:2,md:3}} items={activityItems(settings.activity)}/></Card>
      <Card title={t('System health')}><Descriptions column={{xs:1,sm:2}} items={[{key:'processing',label:t('Processing'),children:settings.health.paused?t('Paused'):t('Active')},{key:'calls',label:t('Active agent calls'),children:settings.health.activeCalls},{key:'delivery',label:t('Pending deliveries'),children:settings.health.pendingDeliveries},{key:'waiting',label:t('Waiting deliveries'),children:settings.health.waitingDeliveries},{key:'backup',label:t('Latest backup'),children:settings.health.backupCompletedAt?new Date(settings.health.backupCompletedAt).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB'):t('No completed backup')},{key:'fresh',label:t('Backup health'),children:<Tag color={settings.health.backupFresh?'green':'gold'}>{settings.health.backupFresh?t('Current'):t('Needs attention')}</Tag>}]}/>{access.operate?<Collapse ghost items={[{key:'admin',label:t('Administration'),children:<Button loading={busy} onClick={()=>void pause()}>{settings.health.paused?t('Resume background processing'):t('Pause background processing')}</Button>}]} />:null}</Card>
    </Space>:null}<ConnectionSetup open={adding} onClose={()=>setAdding(false)} onSaved={()=>void load()}/></div>;
}
