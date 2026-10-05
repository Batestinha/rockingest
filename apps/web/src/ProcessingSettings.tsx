import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {useWorkspacePreferences} from './use-workspace-preferences.js';
import {Alert,App,Button,Card,Collapse,Descriptions,Drawer,Input,InputNumber,List,Select,Space,Switch,Tag,Typography} from 'antd';
import {ArrowDown,ArrowUp,LogOut,Plus,RefreshCw,ShieldCheck,Trash2,X} from 'lucide-react';
import {useCallback,useEffect,useMemo,useState} from 'react';
import {CAPABILITY_TIERS,type AgentAssignment,type CapabilityTier,type ProcessingSettings as Settings} from '@topomare/rockingest-core';
import {ingestApi,type WorkspaceAccess} from './api.js';

const {Title,Text,Paragraph}=Typography;
type Connection=Settings['connections'][number];
type LoginStatus=Awaited<ReturnType<typeof ingestApi.agentLoginStatus>>;
type TierReadinessState=NonNullable<Connection['capabilityTiers'][CapabilityTier]>;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('Settings could not be updated.');
const providers=[{value:'openai',label:'OpenAI'},{value:'anthropic',label:'Anthropic'},{value:'google',label:'Google'},
  {value:'compatible',get label(){return t('Compatible API or local model');}}];
const tierLabels:Record<CapabilityTier,string>={efficient:'Efficient',balanced:'Balanced',maximum:'Maximum'};
const tierStateLabels:Record<TierReadinessState['state'],string>={unverified:'Not verified',verifying:'Verifying',
  ready:'Ready',upgrade_available:'Upgrade available',unavailable:'Unavailable'};
const delay=(milliseconds:number)=>new Promise(resolve=>setTimeout(resolve,milliseconds));
const providerLabel=(provider:string)=>providers.find(item=>item.value===provider)?.label??provider;
const connectionLabel=(connection:Connection)=>`${connection.name} — ${providerLabel(connection.provider)}${connection.credentialFingerprintSuffix?` • …${connection.credentialFingerprintSuffix}`:''}`;
const tierReadiness=(connection:Connection,tier:CapabilityTier)=>connection.capabilityTiers[tier]!;
const tierModel=(connection:Connection,tier:CapabilityTier)=>tierReadiness(connection,tier).currentModel??tierReadiness(connection,tier).candidateModel??'';

function Assignment({label,value,connections,onChange}:{label:string;value:AgentAssignment;connections:Connection[];onChange:(value:AgentAssignment)=>void}){
  useWorkspacePreferences();
  const connection=connections.find(item=>item.id===value.connectionId);
  const tier=value.capabilityTier;
  const tierState=tier&&connection?tierReadiness(connection,tier):undefined;
  const options=CAPABILITY_TIERS.filter(item=>connection&&tierReadiness(connection,item).state!=='unavailable').map(item=>({value:item,
    label:`${t(tierLabels[item]!)} — ${t(tierStateLabels[tierReadiness(connection!,item).state])}`}));
  return <div className="assignment-row"><Text>{label}</Text>
    <Select aria-label={t('{0} account',label)} className="routing-account" value={value.connectionId}
      options={connections.filter(item=>item.enabled&&item.authenticationState==='connected').map(item=>({value:item.id,label:connectionLabel(item)}))}
      onChange={connectionId=>{const next=connections.find(item=>item.id===connectionId)!;
        const capabilityTier=CAPABILITY_TIERS.find(item=>tierReadiness(next,item).state!=='unavailable')??'efficient';
        onChange({connectionId,capabilityTier,model:tierModel(next,capabilityTier)});}}/>
    <Select aria-label={t('{0} capability tier',label)} className="routing-tier" value={tier??null} options={options}
      placeholder={t('Legacy exact model')} onChange={(capabilityTier:CapabilityTier)=>connection&&onChange({...value,capabilityTier,model:tierModel(connection,capabilityTier)})}/>
    <Text type="secondary" className="exact-model">{value.model}</Text>
    {tierState?.state==='ready'&&tierState.currentModel&&tierState.currentModel!==value.model?
      <Button size="small" onClick={()=>onChange({...value,model:tierState.currentModel!})}>{t('Use verified upgrade')}</Button>:null}
  </div>;
}

function ConnectionSetup({open,onClose,onSaved}:{open:boolean;onClose:()=>void;onSaved:()=>void}){
  useWorkspacePreferences();
  const [name,setName]=useState(''),[provider,setProvider]=useState<Connection['provider']>('openai'),[accessType,setAccessType]=useState<Connection['accessType']>('subscription');
  const [endpoint,setEndpoint]=useState(''),[apiKey,setApiKey]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const save=async()=>{setBusy(true);try{
    await ingestApi.createAgentConnection({name:name||providerLabel(provider),provider,accessType,
      ...(accessType==='api'?{...(apiKey?{apiKey}:{}),...(endpoint?{endpoint}:{})}:{})});
    setApiKey('');setName('');setEndpoint('');setError(undefined);onSaved();onClose();
  }catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <Drawer title={t('Add AI account')} open={open} onClose={()=>{setApiKey('');onClose();}} width={460}
    footer={<Button type="primary" loading={busy} onClick={()=>void save()}>{t('Add account')}</Button>}>
    <Space direction="vertical" className="full-width" size="middle">
      <Text>{t('Provider')}</Text><Select aria-label={t('AI provider')} value={provider} options={providers} onChange={value=>{setProvider(value);if(value==='compatible')setAccessType('api');}}/>
      <Text>{t('Access')}</Text><Select aria-label={t('Provider access')} value={accessType} onChange={setAccessType}
        options={provider==='compatible'?[{value:'api',label:'API'}]:[{value:'subscription',label:t('Provider subscription')},{value:'api',label:'API'}]}/>
      <Text>{t('Account name')}</Text><Input aria-label={t('Account name')} placeholder={t('Optional display name')} value={name} onChange={event=>setName(event.target.value)}/>
      {accessType==='api'?<><Text>{t('API credential')}</Text><Input.Password aria-label={t('API credential')} autoComplete="new-password" value={apiKey} onChange={event=>setApiKey(event.target.value)}/>
        <Text>{t('Endpoint')} {provider==='compatible'?'':t('(optional)')}</Text><Input aria-label={t('API endpoint')} placeholder={provider==='compatible'?'https://…/v1':t('Default provider endpoint')} value={endpoint} onChange={event=>setEndpoint(event.target.value)}/></>:
        <Paragraph type="secondary">{t('After adding the account, sign in through the provider’s own login page. Rockingest stores its credential privately.')}</Paragraph>}
      {error?<Alert type="error" message={error}/>:null}
    </Space>
  </Drawer>;
}

function TierReadiness({connection,tier,busy,onVerify}:{connection:Connection;tier:CapabilityTier;busy:boolean;onVerify:(tier:CapabilityTier)=>void}){
  const value=tierReadiness(connection,tier);
  const color=value.state==='ready'?'green':value.state==='verifying'?'blue':value.state==='upgrade_available'?'gold':value.state==='unavailable'?'default':'orange';
  return <div className="tier-readiness"><Space wrap><Text strong>{t(tierLabels[tier]!)}</Text><Tag color={color}>{t(tierStateLabels[value.state])}</Tag></Space>
    <Text type="secondary">{value.currentModel??value.candidateModel??t('No model mapped')}</Text>
    {value.state==='upgrade_available'&&value.candidateModel?<Text type="secondary">{t('Candidate: {0}',value.candidateModel)}</Text>:null}
    {value.errorCode?<Text type="danger">{value.errorCode.replace(/^agent_/u,'').replaceAll('_',' ')}</Text>:null}
    {value.state!=='ready'&&value.state!=='verifying'&&value.state!=='unavailable'?<Button size="small" icon={<ShieldCheck size={14}/>} loading={busy} onClick={()=>onVerify(tier)}>
      {value.state==='upgrade_available'?t('Verify upgrade'):t('Verify tier')}</Button>:null}</div>;
}

function ConnectionControls({connection,onUpdated}:{connection:Connection;onUpdated:()=>void}){
  useWorkspacePreferences();
  const [login,setLogin]=useState<LoginStatus>(),[code,setCode]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const [inputPrice,setInputPrice]=useState<number>(),[outputPrice,setOutputPrice]=useState<number>(),[pricingModel,setPricingModel]=useState('');
  const [mappings,setMappings]=useState<Partial<Record<CapabilityTier,string>>>(()=>({...connection.capabilities.capabilityTierMappings}));
  const exactModels=useMemo(()=>[...new Set([...(connection.capabilities.modelCatalog?.models??[]),...(connection.capabilities.testedModels??[]),
    ...CAPABILITY_TIERS.flatMap(tier=>[tierReadiness(connection,tier).currentModel,tierReadiness(connection,tier).candidateModel]).filter((value):value is string=>Boolean(value))])],
    [connection.capabilities,connection.capabilityTiers]);
  useEffect(()=>{setMappings({...connection.capabilities.capabilityTierMappings});},[connection.id,connection.capabilities.capabilityTierMappings]);
  useEffect(()=>{setInputPrice(connection.capabilities.pricing?.[pricingModel]?.inputPerMillion);setOutputPrice(connection.capabilities.pricing?.[pricingModel]?.outputPerMillion);},[connection.capabilities.pricing,pricingModel]);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();setError(undefined);onUpdated();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(!login||!['starting','awaiting_user','checking'].includes(login.state))return;
    const timer=setInterval(()=>void ingestApi.agentLoginStatus(connection.id).then(value=>{setLogin(value);if(value.state==='connected')onUpdated();}).catch(error=>setError(errorText(error))),2000);
    return()=>clearInterval(timer);
  },[connection.id,login?.state,onUpdated]);
  const verify=async(tier:CapabilityTier)=>{const test=await ingestApi.verifyAgentCapabilityTier(connection.id,tier);onUpdated();
    for(let count=0;count<90;count++){const status=await ingestApi.agentConnectionTest(connection.id,test.testId);if(status.state==='succeeded'){onUpdated();return;}
      if(status.state==='failed')throw new Error(status.errorCode??t('Capability verification failed.'));await delay(2000);}
    throw new Error(t('Capability verification is still running.'));};
  return <Space direction="vertical" className="full-width" size="middle">
    <Space wrap>
      {connection.accessType==='subscription'&&connection.authenticationState!=='disconnected'?<Button loading={busy} onClick={()=>void action(async()=>{await ingestApi.agentLogin(connection.id);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Sign in')}</Button>:null}
      <Button icon={<RefreshCw size={14}/>} loading={busy} disabled={connection.authenticationState!=='connected'} onClick={()=>void action(()=>ingestApi.refreshAgentModelCatalog(connection.id))}>{t('Refresh model catalog')}</Button>
      {login?.sessionId&&['starting','awaiting_user','checking'].includes(login.state)?<Button icon={<X size={14}/>} onClick={()=>void action(async()=>{await ingestApi.cancelAgentLogin(connection.id,login.sessionId!);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Cancel sign-in')}</Button>:null}
    </Space>
    {login?.verificationUri?<div className="connection-login"><a href={login.verificationUri} target="_blank" rel="noreferrer">{t('Continue on the provider’s login page')}</a>
      {login.userCode?<Paragraph copyable>{login.userCode}</Paragraph>:null}
      {login.needsCode?<Space><Input.Password aria-label={t('Provider authorization code')} autoComplete="off" value={code} onChange={event=>setCode(event.target.value)}/>
        <Button disabled={!code} onClick={()=>void action(async()=>{await ingestApi.agentLoginCode(connection.id,code);setCode('');setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Complete sign-in')}</Button></Space>:null}</div>:null}
    <div className="tier-grid">{CAPABILITY_TIERS.map(tier=><TierReadiness key={tier} connection={connection} tier={tier} busy={busy} onVerify={tier=>void action(()=>verify(tier))}/>)}</div>
    {connection.provider==='compatible'?<Card size="small" title={t('Capability tier mappings')}><Paragraph type="secondary">{t('Map each optional tier to one exact model exposed by this endpoint.')}</Paragraph>
      <Space direction="vertical" className="full-width">{CAPABILITY_TIERS.map(tier=><Input key={tier} aria-label={t('{0} model',t(tierLabels[tier]!))} addonBefore={t(tierLabels[tier]!)}
        value={mappings[tier]??''} onChange={event=>setMappings(current=>({...current,[tier]:event.target.value||undefined}))}/>) }
        <Button onClick={()=>void action(()=>ingestApi.setAgentCapabilityTierMappings(connection.id,mappings))}>{t('Save mappings')}</Button></Space></Card>:null}
    {connection.accessType==='api'?<Collapse ghost items={[{key:'pricing',label:t('Exact-model cost estimates'),children:<Space direction="vertical" className="full-width">
      <Paragraph type="secondary">{t('Optional USD rates per million tokens. These estimates support budget reservations and do not represent the provider’s bill.')}</Paragraph>
      <Select showSearch aria-label={t('Priced exact model')} value={pricingModel||null} options={exactModels.map(model=>({value:model,label:model}))} onChange={setPricingModel} placeholder={t('Exact model')}/>
      <Space wrap><Text>{t('Input')}</Text><InputNumber aria-label={t('Input USD per million tokens')} min={0} max={10000} value={inputPrice??null} onChange={value=>setInputPrice(value??undefined)}/>
        <Text>{t('Output')}</Text><InputNumber aria-label={t('Output USD per million tokens')} min={0} max={10000} value={outputPrice??null} onChange={value=>setOutputPrice(value??undefined)}/>
        <Button disabled={!pricingModel||inputPrice===undefined||outputPrice===undefined} loading={busy} onClick={()=>void action(()=>ingestApi.setAgentModelPricing(connection.id,{model:pricingModel,inputPerMillion:inputPrice!,outputPerMillion:outputPrice!}))}>{t('Save estimate')}</Button></Space>
    </Space>}]} />:null}
    <Space wrap><Button danger icon={<LogOut size={14}/>} loading={busy} disabled={connection.assignedRoutes.length>0||connection.authenticationState==='disconnected'}
      onClick={()=>void action(()=>ingestApi.disconnectAgentConnection(connection.id))}>{t('Disconnect')}</Button>
      {connection.assignedRoutes.length?<Text type="secondary">{t('Assigned to: {0}',connection.assignedRoutes.join(', '))}</Text>:null}</Space>
    {error||login?.errorCode?<Alert type="error" message={error??login?.errorCode}/>:null}
  </Space>;
}

export function ProcessingSettingsScreen({access}:{access:WorkspaceAccess}){
  useWorkspacePreferences();
  const {message}=App.useApp();const [settings,setSettings]=useState<Settings>(),[draft,setDraft]=useState<Settings>(),[error,setError]=useState<string>(),[dirty,setDirty]=useState(false),[busy,setBusy]=useState(false),[adding,setAdding]=useState(false);
  const load=useCallback(async()=>{try{const value=await ingestApi.processingSettings();setSettings(value);setDraft(current=>dirty&&current?{...current,connections:value.connections,usage:value.usage,health:value.health}:value);setError(undefined);}catch(error){setError(errorText(error));}},[dirty]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);return()=>clearInterval(timer);},[load]);
  const update=(change:Partial<Settings>)=>{setDraft(current=>current?{...current,...change}:current);setDirty(true);};
  const save=async(label:string)=>{if(!draft)return;setBusy(true);try{const input={requestId:crypto.randomUUID(),expectedRevision:draft.revision,sourceDefaults:draft.sourceDefaults,
      assignments:draft.assignments,fallbacks:draft.fallbacks,monthlyApiBudgetUsd:draft.monthlyApiBudgetUsd};
    let result=await ingestApi.saveProcessingSettings(input);
    if(result.state==='verifying'){void message.info(t('Verifying account capability before saving routing.'));
      await Promise.all(result.tests.map(async test=>{for(let count=0;count<90;count++){const status=await ingestApi.agentConnectionTest(test.connectionId,test.testId);
        if(status.state==='succeeded')return;if(status.state==='failed')throw new Error(status.errorCode??t('Capability verification failed.'));
        if(count===89)throw new Error(t('Capability verification is still running.'));await delay(2000);}}));
      result=await ingestApi.saveProcessingSettings(input);
    }
    if(result.state!=='saved')throw new Error(t('Capability verification is still running.'));
    setDirty(false);setDraft(undefined);setError(undefined);void message.success(label);const next=await ingestApi.processingSettings();setSettings(next);setDraft(next);
  }catch(error){setError(errorText(error));}finally{setBusy(false);}};
  const pause=async()=>{if(!settings)return;setBusy(true);try{const current=await ingestApi.automationControl();await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:current.revision,action:settings.health.paused?'continue':'suspend'});await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <div className="settings-page"><div className="page-heading"><div><Title level={2}>{t('Settings')}</Title><Paragraph type="secondary">{t('Source defaults, AI processing, usage and system health.')}</Paragraph></div></div>
    {error?<Alert type="error" message={error}/>:null}
    {draft&&settings?<Space direction="vertical" className="full-width" size="large">
      <Card title={t('Source defaults')} extra={<Button loading={busy} disabled={!dirty} onClick={()=>void save(t('Defaults saved.'))}>{t('Save defaults')}</Button>}><Paragraph type="secondary">{t('These defaults apply to new URLs. Existing sources keep their own schedule and scope.')}</Paragraph>
        <Space wrap><Text>{t('Check every')}</Text><InputNumber aria-label={t('Default days between checks')} min={5/1440} max={365} value={draft.sourceDefaults.checkIntervalMinutes/1440}
          onChange={days=>{if(days)update({sourceDefaults:{...draft.sourceDefaults,checkIntervalMinutes:Math.round(days*1440)}});}}/><Text>{t('days')}</Text>
          <Select aria-label={t('Default capture scope')} value={draft.sourceDefaults.scope} onChange={scope=>update({sourceDefaults:{...draft.sourceDefaults,scope}})}
            options={[{value:'website',label:t('Same website')},{value:'section',label:t('This section')},{value:'page',label:t('This page')}]}/></Space>
      </Card>
      <Card title={t('AI accounts')} extra={<Button icon={<Plus size={16}/>} onClick={()=>setAdding(true)}>{t('Add account')}</Button>}>
        <Paragraph type="secondary">{t('Accounts stay connected and visible when they are not assigned. Exact models remain visible for audit.')}</Paragraph>
        <List className="connection-list" dataSource={settings.connections} renderItem={connection=><List.Item key={connection.id}><Card size="small" className="connection-card"
          title={<Space wrap><Text strong>{connection.name}</Text><Tag>{providerLabel(connection.provider)}</Tag>{connection.credentialFingerprintSuffix?<Text type="secondary">…{connection.credentialFingerprintSuffix}</Text>:null}</Space>}>
          <Descriptions size="small" column={{xs:1,sm:2}} items={[
            {key:'auth',label:t('Authentication'),children:<Tag color={connection.authenticationState==='connected'?'green':'default'}>{t(connection.authenticationState==='connected'?'Connected':connection.authenticationState==='disconnected'?'Disconnected':'Sign-in required')}</Tag>},
            {key:'routes',label:t('Assigned routes'),children:connection.assignedRoutes.length?connection.assignedRoutes.join(', '):t('None')},
            {key:'catalog',label:t('Model catalog'),children:connection.capabilities.modelCatalog?.stale?t('Stale'):connection.capabilities.modelCatalog?.fetchedAt?t('Current'):t('Not available')},
            {key:'models',label:t('Verified exact models'),children:connection.capabilities.testedModels?.join(', ')||t('None')} ]}/>
          <Collapse ghost items={[{key:'manage',label:t('Manage account'),children:<ConnectionControls connection={connection} onUpdated={load}/>}]} />
        </Card></List.Item>}/>
      </Card>
      <Card title={t('Routing')} extra={<Button type="primary" loading={busy} disabled={!dirty} onClick={()=>void save(t('Routing saved. New attempts use these account and tier assignments.'))}>{t('Save routing')}</Button>}>
        <Paragraph type="secondary">{t('Choose a connected account and capability tier. Reasoning effort remains separate. Every attempt pins the resolved exact model.')}</Paragraph>
        <Assignment label={t('Default processing')} value={draft.assignments.default} connections={settings.connections} onChange={value=>update({assignments:{...draft.assignments,default:value}})}/>
        <Collapse ghost items={[{key:'roles',label:t('Task assignments and fallback order'),children:<Space direction="vertical" className="full-width" size="middle">
          {(['extraction','verification','recovery'] as const).map(role=><div key={role}><Space><Text>{t(role[0]!.toUpperCase()+role.slice(1))} {t('override')}</Text>
            <Switch aria-label={t('{0} override',role)} checked={Boolean(draft.assignments.overrides[role])} onChange={checked=>{const overrides={...draft.assignments.overrides};if(checked)overrides[role]={...draft.assignments.default};else delete overrides[role];update({assignments:{...draft.assignments,overrides}});}}/></Space>
            {draft.assignments.overrides[role]?<Assignment label={role} value={draft.assignments.overrides[role]!} connections={settings.connections}
              onChange={value=>update({assignments:{...draft.assignments,overrides:{...draft.assignments.overrides,[role]:value}}})}/>:null}</div>)}
          <Paragraph type="secondary">{t('Fallbacks are used in this order when an assigned provider is unavailable. Only the accounts you choose are used.')}</Paragraph>
          {draft.fallbacks.map((value,index)=><div key={index}><Assignment label={t('Fallback {0}',index+1)} value={value} connections={settings.connections}
            onChange={next=>update({fallbacks:draft.fallbacks.map((item,position)=>position===index?next:item)})}/>
            <Space><Button aria-label={t('Move fallback up')} icon={<ArrowUp size={14}/>} disabled={index===0} onClick={()=>{const next=[...draft.fallbacks];[next[index-1],next[index]]=[next[index]!,next[index-1]!];update({fallbacks:next});}}/>
              <Button aria-label={t('Move fallback down')} icon={<ArrowDown size={14}/>} disabled={index===draft.fallbacks.length-1} onClick={()=>{const next=[...draft.fallbacks];[next[index],next[index+1]]=[next[index+1]!,next[index]!];update({fallbacks:next});}}/>
              <Button aria-label={t('Remove fallback')} icon={<Trash2 size={14}/>} onClick={()=>update({fallbacks:draft.fallbacks.filter((_,position)=>position!==index)})}/></Space></div>)}
          <Button disabled={draft.fallbacks.length>=3} onClick={()=>update({fallbacks:[...draft.fallbacks,{...draft.assignments.default}]})}>{t('Add fallback')}</Button>
        </Space>}]} />
      </Card>
      <Card title={t('Usage')} extra={<Button loading={busy} disabled={!dirty} onClick={()=>void save(t('Budget saved.'))}>{t('Save budget')}</Button>}><Paragraph type="secondary">{t('Usage recorded by Rockingest for the current month. API cost figures are estimates; provider invoices remain authoritative.')}</Paragraph>
        <Descriptions column={{xs:1,sm:2}} items={[{key:'api',label:t('API calls'),children:settings.usage.apiCalls},{key:'subscription',label:t('Subscription calls'),children:settings.usage.subscriptionCalls},
          {key:'cost',label:t('Estimated API cost'),children:`$${settings.usage.estimatedUsd.toFixed(2)}`},{key:'unpriced',label:t('Calls without pricing'),children:settings.usage.unpricedCalls},
          {key:'reserved',label:t('Reserved for running calls'),children:`$${settings.usage.reservedUsd.toFixed(2)}`},{key:'reset',label:t('Month resets'),children:new Date(settings.usage.monthResetsAt).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB')}]}/>
        <Space wrap><Text>{t('Monthly API budget')}</Text><InputNumber aria-label={t('Monthly API budget in USD')} prefix="$" placeholder={t('No budget set')} min={0.01} max={1000000} value={draft.monthlyApiBudgetUsd}
          onChange={monthlyApiBudgetUsd=>update({monthlyApiBudgetUsd})}/><Button type="text" onClick={()=>update({monthlyApiBudgetUsd:null})}>{t('Clear')}</Button></Space>
      </Card>
      <Card title={t('System health')}><Descriptions column={{xs:1,sm:2}} items={[{key:'processing',label:t('Processing'),children:settings.health.paused?t('Paused'):t('Active')},
        {key:'calls',label:t('Active agent calls'),children:settings.health.activeCalls},{key:'delivery',label:t('Pending deliveries'),children:settings.health.pendingDeliveries},
        {key:'waiting',label:t('Waiting deliveries'),children:settings.health.waitingDeliveries},{key:'backup',label:t('Latest backup'),children:settings.health.backupCompletedAt?new Date(settings.health.backupCompletedAt).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB'):t('No completed backup')},
        {key:'fresh',label:t('Backup health'),children:<Tag color={settings.health.backupFresh?'green':'gold'}>{settings.health.backupFresh?t('Current'):t('Needs attention')}</Tag>}]}/>
        {access.operate?<Collapse ghost items={[{key:'admin',label:t('Administration'),children:<Button loading={busy} onClick={()=>void pause()}>{settings.health.paused?t('Resume background processing'):t('Pause background processing')}</Button>}]} />:null}
      </Card>
    </Space>:null}
    <ConnectionSetup open={adding} onClose={()=>setAdding(false)} onSaved={()=>void load()}/>
  </div>;
}
