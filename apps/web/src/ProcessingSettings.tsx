import { t } from "./i18n.js";
import { getPreferences } from "./workspace-preferences.js";
import { useWorkspacePreferences } from "./use-workspace-preferences.js";
import {Alert,App,AutoComplete,Button,Card,Collapse,Descriptions,Drawer,Input,InputNumber,Select,Space,Switch,Table,Tag,Typography} from 'antd';
import {ArrowDown,ArrowUp,Plus,Trash2} from 'lucide-react';
import {useCallback,useEffect,useState} from 'react';
import type {AgentAssignment,ProcessingSettings as Settings} from '@topomare/rockingest-core';
import {ingestApi,type WorkspaceAccess} from './api.js';

const {Title,Text,Paragraph}=Typography;
type Connection=Settings['connections'][number];
const errorText=(error:unknown)=>error instanceof Error?error.message:'Settings could not be updated.';
const providers=[{value:'openai',label:'OpenAI'},{value:'anthropic',label:'Anthropic'},{value:'google',label:'Google'},{value:'compatible',get label() { return t("Compatible API or local model"); }}];
const modelOptions=(connection:Connection|undefined)=>[...new Set([...(connection?.capabilities.models??[]),...(connection?.capabilities.testedModels??[])])].map(value=>({value}));

function Assignment({label,value,connections,onChange}:{label:string;value:AgentAssignment;connections:Connection[];onChange:(value:AgentAssignment)=>void}){
  useWorkspacePreferences();
  return <div className="assignment-row"><Text>{label}</Text><Select aria-label={t("{0} connection", label)} style={{minWidth:200}} value={value.connectionId}
    options={connections.filter(item=>item.enabled).map(item=>({value:item.id,label:item.name}))}
    onChange={connectionId=>onChange({connectionId,model:connections.find(item=>item.id===connectionId)?.capabilities.testedModels?.[0]??''})}/>
    <AutoComplete aria-label={t("{0} model", label)} style={{minWidth:200}} value={value.model} options={modelOptions(connections.find(item=>item.id===value.connectionId))}
      onChange={model=>onChange({...value,model})} placeholder={t("Model identifier")}/>
  </div>;
}

function ConnectionSetup({open,onClose,onSaved}:{open:boolean;onClose:()=>void;onSaved:()=>void}){
  useWorkspacePreferences();
  const [name,setName]=useState(''),[provider,setProvider]=useState<Connection['provider']>('openai'),[accessType,setAccessType]=useState<Connection['accessType']>('subscription');
  const [endpoint,setEndpoint]=useState(''),[apiKey,setApiKey]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const save=async()=>{setBusy(true);try{
    await ingestApi.createAgentConnection({name:name||providers.find(item=>item.value===provider)!.label,provider,accessType,
      ...(accessType==='api'?{...(apiKey?{apiKey}:{}),...(endpoint?{endpoint}:{} )}:{})});
    setApiKey('');setName('');setEndpoint('');setError(undefined);onSaved();onClose();
  }catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <Drawer title={t("Add AI connection")} open={open} onClose={()=>{setApiKey('');onClose();}} width={460}
    footer={<Button type="primary" loading={busy} onClick={()=>void save()}>{t("Add connection")}</Button>}>
    <Space direction="vertical" className="full-width" size="middle">
      <Text>{t("Provider")}</Text><Select aria-label={t("AI provider")} value={provider} options={providers} onChange={value=>{setProvider(value);if(value==='compatible')setAccessType('api');}}/>
      <Text>{t("Access")}</Text><Select aria-label={t("Provider access")} value={accessType} onChange={setAccessType}
        options={provider==='compatible'?[{value:'api',label:'API'}]:[{value:'subscription',label:t("Provider subscription")},{value:'api',label:'API'}]}/>
      <Text>{t("Connection name")}</Text><Input aria-label={t("Connection name")} placeholder={t("Optional display name")} value={name} onChange={event=>setName(event.target.value)}/>
      {accessType==='api'?<><Text>{t("API credential")}</Text><Input.Password aria-label={t("API credential")} autoComplete="new-password" value={apiKey} onChange={event=>setApiKey(event.target.value)}/>
        <Text>{t("Endpoint")}{" "}{provider==='compatible'?'':t("(optional)")}</Text><Input aria-label={t("API endpoint")} placeholder={provider==='compatible'?'https://…/v1':t("Default provider endpoint")} value={endpoint} onChange={event=>setEndpoint(event.target.value)}/></>:<Paragraph type="secondary">{t("After adding the connection, sign in through the provider’s own login page. Rockingest stores its credential privately.")}</Paragraph>}
      {error?<Alert type="error" message={error}/>:null}
    </Space>
  </Drawer>;
}

function ConnectionControls({connection,onUpdated}:{connection:Connection;onUpdated:()=>void}){
  useWorkspacePreferences();
  const [model,setModel]=useState(connection.capabilities.testedModels?.[0]??''),[login,setLogin]=useState<Awaited<ReturnType<typeof ingestApi.agentLoginStatus>>>(),[code,setCode]=useState(''),[error,setError]=useState<string>();
  const [busy,setBusy]=useState(false);
  const [inputPrice,setInputPrice]=useState<number>(),[outputPrice,setOutputPrice]=useState<number>();
  useEffect(()=>{setInputPrice(connection.capabilities.pricing?.[model]?.inputPerMillion);setOutputPrice(connection.capabilities.pricing?.[model]?.outputPerMillion);},[connection.capabilities.pricing,model]);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();setError(undefined);onUpdated();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(!login||!['starting','awaiting_user','checking'].includes(login.state))return;
    const timer=setInterval(()=>void ingestApi.agentLoginStatus(connection.id).then(value=>{setLogin(value);if(value.state==='connected')onUpdated();}).catch(error=>setError(errorText(error))),2000);
    return()=>clearInterval(timer);
  },[connection.id,login?.state,onUpdated]);
  return <Space direction="vertical" className="full-width">
    <Space wrap>{connection.accessType==='subscription'?<Button loading={busy} onClick={()=>void action(async()=>{await ingestApi.agentLogin(connection.id);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t("Sign in")}</Button>:null}
      <AutoComplete aria-label={t("Test model for {0}", connection.name)} options={modelOptions(connection)} value={model} onChange={setModel} placeholder={t("Model identifier")} style={{minWidth:200}}/>
      <Button loading={busy} disabled={!model} onClick={()=>void action(()=>ingestApi.testAgentConnection(connection.id,model))}>{t("Test vision and output")}</Button>
      <Switch aria-label={t("Enable {0}", connection.name)} checked={connection.enabled} onChange={enabled=>void action(()=>ingestApi.updateAgentConnection(connection.id,{enabled}))}/></Space>
    {login?.verificationUri?<div className="connection-login"><a href={login.verificationUri} target="_blank" rel="noreferrer">{t("Continue on the provider’s login page")}</a>
      {login.userCode?<Paragraph copyable>{login.userCode}</Paragraph>:null}
      {login.needsCode?<Space><Input.Password aria-label={t("Provider authorization code")} autoComplete="off" value={code} onChange={event=>setCode(event.target.value)}/>
        <Button disabled={!code} onClick={()=>void action(async()=>{await ingestApi.agentLoginCode(connection.id,code);setCode('');setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t("Complete sign-in")}</Button></Space>:null}</div>:null}
    {login?.state==='connected'?<Text type="success">{t("Connected. Test a model before assigning it.")}</Text>:null}
    {connection.accessType==='api'?<Collapse ghost items={[{key:'pricing',label:t("Model cost estimate"),children:<Space direction="vertical">
      <Paragraph type="secondary">{t("Optional USD rates per million tokens for this model. Rockingest uses these estimates for usage and budget reservations. They do not represent your provider’s bill. Use zero for a local model with no API charge.")}</Paragraph>
      <Space wrap><Text>{t("Input")}</Text><InputNumber aria-label={t("Input USD per million tokens")} min={0} max={10000} value={inputPrice??null} onChange={value=>setInputPrice(value??undefined)}/>
        <Text>{t("Output")}</Text><InputNumber aria-label={t("Output USD per million tokens")} min={0} max={10000} value={outputPrice??null} onChange={value=>setOutputPrice(value??undefined)}/>
        <Button disabled={!model||inputPrice===undefined||outputPrice===undefined} loading={busy} onClick={()=>void action(()=>ingestApi.setAgentModelPricing(connection.id,{model,inputPerMillion:inputPrice!,outputPerMillion:outputPrice!}))}>{t("Save estimate")}</Button></Space>
      </Space>}]} />:null}
    {error||login?.errorCode?<Alert type="error" message={error??login?.errorCode}/>:null}
  </Space>;
}

export function ProcessingSettingsScreen({access}:{access:WorkspaceAccess}){
  useWorkspacePreferences();
  const {message}=App.useApp();const [settings,setSettings]=useState<Settings>(),[draft,setDraft]=useState<Settings>(),[error,setError]=useState<string>(),[dirty,setDirty]=useState(false),[busy,setBusy]=useState(false),[adding,setAdding]=useState(false);
  const load=useCallback(async()=>{try{const value=await ingestApi.processingSettings();setSettings(value);setDraft(current=>dirty&&current?{...current,connections:value.connections,usage:value.usage,health:value.health}:value);setError(undefined);}catch(error){setError(errorText(error));}},[dirty]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);return()=>clearInterval(timer);},[load]);
  const update=(change:Partial<Settings>)=>{setDraft(current=>current?{...current,...change}:current);setDirty(true);};
  const save=async()=>{if(!draft)return;setBusy(true);try{
    await ingestApi.saveProcessingSettings({requestId:crypto.randomUUID(),expectedRevision:draft.revision,sourceDefaults:draft.sourceDefaults,
      assignments:draft.assignments,fallbacks:draft.fallbacks,monthlyApiBudgetUsd:draft.monthlyApiBudgetUsd});
    setDirty(false);setDraft(undefined);void message.success('Settings saved. New attempts use these assignments.');
    const next=await ingestApi.processingSettings();setSettings(next);setDraft(next);
  }catch(error){setError(errorText(error));}finally{setBusy(false);}};
  const pause=async()=>{if(!settings)return;setBusy(true);try{const current=await ingestApi.automationControl();await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:current.revision,action:settings.health.paused?'continue':'suspend'});await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <div className="settings-page"><div className="page-heading"><div><Title level={2}>{t("Settings")}</Title><Paragraph type="secondary">{t("Source defaults, AI processing, usage and system health.")}</Paragraph></div>
    <Button type="primary" loading={busy} disabled={!dirty} onClick={()=>void save()}>{t("Save settings")}</Button></div>
    {error?<Alert type="error" message={error}/>:null}
    {draft&&settings?<Space direction="vertical" className="full-width" size="large">
      <Card title={t("Source defaults")}><Paragraph type="secondary">{t("These defaults apply to new URLs. Existing sources keep their own schedule and scope.")}</Paragraph>
        <Space wrap><Text>{t("Check every")}</Text><InputNumber aria-label={t("Default days between checks")} min={5/1440} max={365} value={draft.sourceDefaults.checkIntervalMinutes/1440}
          onChange={days=>{if(days)update({sourceDefaults:{...draft.sourceDefaults,checkIntervalMinutes:Math.round(days*1440)}});}}/><Text>{t("days")}</Text>
          <Select aria-label={t("Default capture scope")} value={draft.sourceDefaults.scope} onChange={scope=>update({sourceDefaults:{...draft.sourceDefaults,scope}})}
            options={[{value:'website',label:t("Same website")},{value:'section',label:t("This section")},{value:'page',label:t("This page")}]}/></Space>
      </Card>
      <Card title={t("AI processing")} extra={<Button icon={<Plus size={16}/>} onClick={()=>setAdding(true)}>{t("Add connection")}</Button>}>
        <Paragraph type="secondary">{t("Native APIs and provider subscriptions can perform the same processing tasks. Running attempts retain their assigned connection and model.")}</Paragraph>
        <Table rowKey="id" size="small" pagination={false} dataSource={settings.connections}
          expandable={{expandedRowRender:connection=><ConnectionControls connection={connection} onUpdated={load}/>}}
          columns={[{title:t("Connection"),dataIndex:'name'},{title:t("Provider"),dataIndex:'provider',render:(provider:string)=>providers.find(item=>item.value===provider)?.label},
            {title:t("Access"),dataIndex:'accessType'},{title:t("Status"),key:'status',render:(_:unknown,connection:Connection)=><Space><Tag color={connection.health==='ready'?'green':connection.health==='waiting'?'gold':'default'}>{connection.health==='ready'?t("Ready"):connection.health==='untested'?t("Not tested"):connection.health==='waiting'?t("Waiting"):t("Needs attention")}</Tag>
              {connection.lastErrorCode?<Text type="secondary">{connection.lastErrorCode.replace(/^agent_/u,'').replaceAll('_',' ')}</Text>:null}</Space>}]}/>
        <Assignment label={t("Default processing")} value={draft.assignments.default} connections={settings.connections} onChange={value=>update({assignments:{...draft.assignments,default:value}})}/>
        <Collapse ghost items={[{key:'roles',label:t("Task assignments and fallback order"),children:<Space direction="vertical" className="full-width" size="middle">
          {(['extraction','verification','recovery'] as const).map(role=><div key={role}><Space><Text>{t(role[0]!.toUpperCase()+role.slice(1))} {t("override")}</Text>
            <Switch aria-label={t("{0} override", role)} checked={Boolean(draft.assignments.overrides[role])} onChange={checked=>{const overrides={...draft.assignments.overrides};if(checked)overrides[role]={...draft.assignments.default};else delete overrides[role];update({assignments:{...draft.assignments,overrides}});}}/></Space>
            {draft.assignments.overrides[role]?<Assignment label={role} value={draft.assignments.overrides[role]!} connections={settings.connections}
              onChange={value=>update({assignments:{...draft.assignments,overrides:{...draft.assignments.overrides,[role]:value}}})}/>:null}</div>)}
          <Paragraph type="secondary">{t("Fallbacks are used in this order when an assigned provider is unavailable. Only the connections you choose are used.")}</Paragraph>
          {draft.fallbacks.map((value,index)=><div key={index}><Assignment label={t("Fallback {0}", index+1)} value={value} connections={settings.connections}
            onChange={next=>update({fallbacks:draft.fallbacks.map((item,position)=>position===index?next:item)})}/>
            <Space><Button aria-label={t("Move fallback up")} icon={<ArrowUp size={14}/>} disabled={index===0} onClick={()=>{const next=[...draft.fallbacks];[next[index-1],next[index]]=[next[index]!,next[index-1]!];update({fallbacks:next});}}/>
              <Button aria-label={t("Move fallback down")} icon={<ArrowDown size={14}/>} disabled={index===draft.fallbacks.length-1} onClick={()=>{const next=[...draft.fallbacks];[next[index],next[index+1]]=[next[index+1]!,next[index]!];update({fallbacks:next});}}/>
              <Button aria-label={t("Remove fallback")} icon={<Trash2 size={14}/>} onClick={()=>update({fallbacks:draft.fallbacks.filter((_,position)=>position!==index)})}/></Space></div>)}
          <Button disabled={draft.fallbacks.length>=3} onClick={()=>update({fallbacks:[...draft.fallbacks,{...draft.assignments.default}]})}>{t("Add fallback")}</Button>
        </Space>}]} />
      </Card>
      <Card title={t("Usage")}><Paragraph type="secondary">{t("Usage recorded by Rockingest for the current month. API cost figures are estimates; provider invoices remain authoritative.")}</Paragraph>
        <Descriptions column={2} items={[{key:'api',label:t("API calls"),children:settings.usage.apiCalls},{key:'subscription',label:t("Subscription calls"),children:settings.usage.subscriptionCalls},
          {key:'cost',label:t("Estimated API cost"),children:`$${settings.usage.estimatedUsd.toFixed(2)}`},{key:'unpriced',label:t("Calls without pricing"),children:settings.usage.unpricedCalls},
          {key:'reserved',label:t("Reserved for running calls"),children:`$${settings.usage.reservedUsd.toFixed(2)}`},{key:'reset',label:t("Month resets"),children:new Date(settings.usage.monthResetsAt).toLocaleString(getPreferences().language === 'pt' ? 'pt-PT' : 'en-GB')}]}/>
        <Space wrap><Text>{t("Monthly API budget")}</Text><InputNumber aria-label={t("Monthly API budget in USD")} prefix="$" placeholder={t("No budget set")} min={0.01} max={1000000} value={draft.monthlyApiBudgetUsd}
          onChange={monthlyApiBudgetUsd=>update({monthlyApiBudgetUsd})}/><Button type="text" onClick={()=>update({monthlyApiBudgetUsd:null})}>{t("Clear")}</Button></Space>
        <Paragraph type="secondary">{t("At the budget or provider limit, processing waits and resumes when capacity is available. Models without pricing wait while an API budget is set.")}</Paragraph>
        {settings.connections.filter(connection=>connection.accessType==='subscription').map(connection=><Paragraph key={connection.id} type="secondary">{connection.name}{t(": subscription allowance is reported only when the provider supplies it.")}</Paragraph>)}
      </Card>
      <Card title={t("System health")}><Descriptions column={2} items={[{key:'processing',label:t("Processing"),children:settings.health.paused?'Paused':'Active'},
        {key:'calls',label:t("Active agent calls"),children:settings.health.activeCalls},{key:'delivery',label:t("Pending deliveries"),children:settings.health.pendingDeliveries},
        {key:'waiting',label:t("Waiting deliveries"),children:settings.health.waitingDeliveries},{key:'backup',label:t("Latest backup"),children:settings.health.backupCompletedAt?new Date(settings.health.backupCompletedAt).toLocaleString(getPreferences().language === 'pt' ? 'pt-PT' : 'en-GB'):t('No completed backup')},
        {key:'fresh',label:t("Backup health"),children:<Tag color={settings.health.backupFresh?'green':'gold'}>{settings.health.backupFresh?t("Current"):t("Needs attention")}</Tag>}]}/>
        {access.operate?<Collapse ghost items={[{key:'admin',label:t("Administration"),children:<Button loading={busy} onClick={()=>void pause()}>{settings.health.paused?t("Resume background processing"):t("Pause background processing")}</Button>}]} />:null}
      </Card>
    </Space>:null}
    <ConnectionSetup open={adding} onClose={()=>setAdding(false)} onSaved={()=>void load()}/>
  </div>;
}
