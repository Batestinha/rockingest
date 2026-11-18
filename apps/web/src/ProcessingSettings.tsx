import xaiMark from './assets/providers/xai.svg';
import deepseekMark from './assets/providers/deepseek.svg';
import qwenMark from './assets/providers/qwen.svg';
import kimiMark from './assets/providers/kimi.svg';
import cohereMark from './assets/providers/cohere.svg';
import zaiMark from './assets/providers/zai.svg';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {useWorkspacePreferences} from './use-workspace-preferences.js';
import {Alert,App,Button,Card,Collapse,Descriptions,Drawer,Input,InputNumber,List,Select,Space,Switch,Tag,Typography,Tabs,Grid,type TabsProps,Empty,Checkbox,Table} from 'antd';
import {Activity,ArrowDown,ArrowUp,LogOut,Network,Plus,RefreshCw,Trash2,X} from 'lucide-react';
import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {siAnthropic,siGooglegemini,siOpenai,siMeta,siMinimax,siMistralai} from 'simple-icons';
import {PROVIDERS,nativeControls,nativeSettingsError,nativeSettingsLabel,configurationMatchesAccount,TASK_TYPES,type TaskRole,type TaskRouting,type RoutingPreview,
  type ExactConfiguration,type NativeSettings,type ModelSettings as Settings} from '@topomare/rockingest-core';
import {ingestApi,type WorkspaceAccess} from './api.js';
import {availableModels,modelChoiceKey,routingAfterDisconnect,reasoningCapabilities,configurationError,loginInProgress,loginProgressMessage,addAccount,responsivenessCheck,responseState,RESPONSE_PATIENCE_SECONDS,type ResponseState} from './processingSettingsState.js';

const {Title,Text,Paragraph}=Typography;
type Connection=Settings['connections'][number];
type Provider=Connection['provider'];
type LoginStatus=Awaited<ReturnType<typeof ingestApi.agentLoginStatus>>;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('Settings could not be updated.');
const providers=Object.entries(PROVIDERS).map(([value,provider])=>({value:value as Provider,label:provider.name}));
const providerLabel=(provider:string)=>providers.find(item=>item.value===provider)?.label??provider;

function SettingsSections(props:TabsProps){
  const screens=Grid.useBreakpoint();
  if(screens.sm===false)return <><Select className="settings-section-select" aria-label={t('Settings section')} value={props.activeKey??null}
    onChange={key=>props.onChange?.(key)} options={(props.items??[]).map(item=>({value:item.key,label:item.label}))}/>
    {props.items?.find(item=>item.key===props.activeKey)?.children}</>;
  return <Tabs {...props}/>;
}

function ProviderLogo({provider,size=20}:{provider:Provider;size?:number}){
  const icon=({openai:siOpenai,anthropic:siAnthropic,google:siGooglegemini,meta:siMeta,minimax:siMinimax,mistral:siMistralai} as Partial<Record<Provider,typeof siOpenai>>)[provider];
  const mark=({xai:xaiMark,deepseek:deepseekMark,qwen:qwenMark,kimi:kimiMark,cohere:cohereMark,zai:zaiMark} as Partial<Record<Provider,string>>)[provider];
  if(mark)return <span className="provider-logo" role="img" aria-label={providerLabel(provider)} style={{display:'inline-block',width:size,height:size,backgroundColor:'currentColor',maskImage:`url("${mark}")`,WebkitMaskImage:`url("${mark}")`,maskSize:'contain',maskRepeat:'no-repeat',maskPosition:'center'}}/>;
  if(!icon)return <span className="provider-logo compatible"><Network aria-hidden size={size}/></span>;
  return <span className={`provider-logo ${provider}`} title={providerLabel(provider)} role="img" aria-label={providerLabel(provider)}>
    <svg aria-hidden="true" viewBox="0 0 24 24" width={size} height={size} fill="currentColor"><path d={icon.path}/></svg>
  </span>;
}

const accessLabel=(connection:Connection)=>connection.accessType==='subscription'?'Subscription sign-in':
  connection.endpoint?.replace(/\/+$/u,'')==='http://rockingest-local-model:8000/v1'?'Local model':connection.provider==='compatible'?'Compatible API':'API';
const connectionLabel=(connection:Connection)=><span className="account-option"><ProviderLogo provider={connection.provider} size={16}/><span className="account-option-text">
  <span>{connection.name}</span><small>{connection.capabilities.accountIdentity?.email??t('Email unavailable')} · {t(accessLabel(connection))}</small></span></span>;


function NativeReasoning({provider,model,accessType,capabilities,value,onChange,disabled=false,label=''}:{provider:string;model:string;accessType:string;
  capabilities:Record<string,any>;value:NativeSettings;onChange:(value:NativeSettings)=>void;disabled?:boolean;label?:string}){
  const controls=nativeControls(provider,model,accessType,capabilities);
  const error=nativeSettingsError(provider,model,accessType,capabilities,value);
  const change=(key:string,next:string|number|boolean|undefined)=>{const copy={...value};if(next===undefined)delete copy[key];else copy[key]=next;onChange(copy);};
  return <div className="native-reasoning"><Text type="secondary">{t('Provider defaults apply to settings left empty.')}</Text>
    {!controls.length?<Paragraph>{t('This model exposes no supported reasoning controls for this access method.')}</Paragraph>:null}
    <div className="assignment-fields">{controls.map(control=><label key={control.key}><Text>{t(control.label)}</Text><small>{control.key}</small>
      {control.kind==='integer'?<><InputNumber disabled={disabled} className="full-width" aria-label={`${label} ${control.key}`} value={typeof value[control.key]==='number'?value[control.key] as number:null}
        min={Math.min(control.min??0,...control.specialValues??[])} max={control.max??2147483647} precision={0} placeholder={t('Provider default')} onChange={next=>change(control.key,next??undefined)}/>
        <Text type="secondary">{control.min??0}{control.max!==undefined?`–${control.max}`:'+'}{control.specialValues?.length?` · ${t('Special values')}: ${control.specialValues.join(', ')}`:''}</Text></>:
        <Select disabled={disabled} className="full-width" allowClear placeholder={t('Provider default')} aria-label={`${label} ${control.key}`}
          value={value[control.key]===undefined?undefined:String(value[control.key])} options={(control.kind==='boolean'?[true,false]:control.options??[]).map(option=>({value:String(option),label:String(option)}))}
          onChange={next=>change(control.key,next===undefined?undefined:control.kind==='boolean'?next==='true':next)}/>}</label>)}</div>
    {error?<Alert type="warning" message={t(error)} description={<Button size="small" onClick={()=>onChange({})}>{t('Use provider defaults')}</Button>}/>:null}
  </div>;
}
function Assignment({label,value,connections,onChange,onRefresh,busy}:{label:string;value:ExactConfiguration;connections:Connection[];busy:boolean;
  onChange:(value:ExactConfiguration)=>void;onRefresh:()=>void}){
  const choices=useMemo(()=>availableModels(connections,value),[connections,value]);
  const suitable=connections.filter(item=>configurationMatchesAccount(value,item)&&item.enabled&&item.authenticationState==='connected');
  const capabilities=reasoningCapabilities(suitable,value);
  const move=(id:string,direction:number)=>{const current=[...value.accountPreferences],position=current.indexOf(id),next=position+direction;
    if(position<0||next<0||next>=current.length)return;[current[position],current[next]]=[current[next]!,current[position]!];onChange({...value,accountPreferences:current});};
  return <div className="assignment-card"><div className="assignment-heading"><Text strong>{label}</Text></div>
    <div className="assignment-fields"><label><Text type="secondary">{t('Exact model')}</Text><Select disabled={busy} showSearch value={modelChoiceKey(value)} onOpenChange={open=>{if(open)onRefresh();}}
      aria-label={t('{0} exact model',label)} optionFilterProp="search" options={choices.map(choice=>({value:choice.key,search:`${providerLabel(choice.provider)} ${choice.model} ${choice.displayName} ${choice.accessType} ${choice.endpoint??''}`,
        label:`${choice.model} · ${providerLabel(choice.provider)} · ${t(choice.accessType==='subscription'?'Subscription sign-in':'API')}${choice.endpoint&&choice.endpoint!==PROVIDERS[choice.provider].endpoint?' · '+choice.endpoint:''}${!choice.listed?' · '+t('Previously selected or checked'):''}`}))}
      onChange={key=>{const choice=choices.find(item=>item.key===key)!;onChange({provider:choice.provider,model:choice.model,accessType:choice.accessType,endpoint:choice.endpoint,reasoningSettings:{},accountPreferences:[]});}}/></label>
      <label><Text type="secondary">{t('Preferred accounts')}</Text><Select disabled={busy} mode="multiple" value={value.accountPreferences}
        placeholder={t('Any suitable connected account')} aria-label={t('{0} preferred accounts',label)}
        options={suitable.map(connection=>({value:connection.id,label:connectionLabel(connection)}))}
        onChange={accountPreferences=>onChange({...value,accountPreferences})}/></label>
    </div>
    <NativeReasoning provider={value.provider} model={value.model} accessType={value.accessType} capabilities={capabilities} value={value.reasoningSettings}
      onChange={reasoningSettings=>onChange({...value,reasoningSettings})} disabled={busy} label={label}/>
    {value.accountPreferences.length?<div className="preference-order"><Text type="secondary">{t('Preference order')}</Text>
      {value.accountPreferences.map((id,index)=>{const connection=suitable.find(item=>item.id===id);if(!connection)return null;return <div key={id} className="preference-item">
        <Text>{index+1}</Text>{connectionLabel(connection)}<Button size="small" aria-label={t('Move account up')} icon={<ArrowUp size={13}/>} disabled={busy||index===0} onClick={()=>move(id,-1)}/>
        <Button size="small" aria-label={t('Move account down')} icon={<ArrowDown size={13}/>} disabled={busy||index===value.accountPreferences.length-1} onClick={()=>move(id,1)}/>
      </div>;})}</div>:<Text type="secondary">{t('RockIngest may use any connected account that supports this exact configuration.')}</Text>}
  </div>;
}

/** Where someone is in signing in, and what they do next. Used while adding an account and on its card. */
function SignInProgress({connectionId,login,busy,onChange,onError}:{connectionId:string;login:LoginStatus|undefined;busy:boolean;onChange:(next:LoginStatus)=>void;onError:(text:string)=>void}){
  const [code,setCode]=useState('');
  const progress=loginProgressMessage(login?.state);
  const submit=async()=>{try{await ingestApi.agentLoginCode(connectionId,code);setCode('');onChange(await ingestApi.agentLoginStatus(connectionId));}catch(error){onError(errorText(error));}};
  return <>
    {progress?<div role="status" aria-live="polite"><Alert type={login?.state==='connected'?'success':'info'} showIcon message={t(progress)}/></div>:null}
    {login?.verificationUri?<div className="connection-login"><a href={login.verificationUri} target="_blank" rel="noreferrer">{t('Continue on the provider’s login page')}</a>{login.userCode?<Paragraph copyable>{login.userCode}</Paragraph>:null}
      {login.needsCode?<Space><Input.Password aria-label={t('Provider authorization code')} autoComplete="off" value={code} onChange={event=>setCode(event.target.value)}/><Button loading={busy} disabled={!code} onClick={()=>void submit()}>{t('Complete sign-in')}</Button></Space>:null}</div>:null}
  </>;
}

function ConnectionSetup({open,onClose,onSaved}:{open:boolean;onClose:()=>void;onSaved:()=>void}){
  const [name,setName]=useState(''),[provider,setProvider]=useState<Provider>('openai'),[accessType,setAccessType]=useState<Connection['accessType']>('subscription');
  const [email,setEmail]=useState('');
  const [endpoint,setEndpoint]=useState(''),[apiKey,setApiKey]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const [created,setCreated]=useState<string>(),[login,setLogin]=useState<LoginStatus>();
  const close=()=>{setApiKey('');setName('');setEndpoint('');setEmail('');setError(undefined);setCreated(undefined);setLogin(undefined);onClose();};
  const save=async()=>{setBusy(true);setError(undefined);try{
    await addAccount({existingId:created,signIn:accessType==='subscription',
      create:()=>ingestApi.createAgentConnection({name:name||providerLabel(provider),provider,accessType,
        ...(accessType==='api'?{...(apiKey?{apiKey,accountEmail:email.trim()}:{}),...(endpoint?{endpoint}:{})}:{})}),
      onCreated:id=>{setCreated(id);onSaved();},
      login:id=>ingestApi.agentLogin(id),status:id=>ingestApi.agentLoginStatus(id),onLogin:setLogin,onDone:close});
  }catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(!created||!loginInProgress(login?.state))return;let active=true;const timer=setInterval(()=>void ingestApi.agentLoginStatus(created).then(value=>{if(!active)return;setLogin(value);setError(undefined);
    if(value.state==='connected'){onSaved();close();}}).catch(error=>{if(active)setError(errorText(error));}),2000);return()=>{active=false;clearInterval(timer);};},[created,login?.state]);// eslint-disable-line react-hooks/exhaustive-deps
  const signingIn=Boolean(created&&login);
  return <Drawer title={t('Add AI account')} open={open} onClose={close} width={460}
    footer={loginInProgress(login?.state)?<Button onClick={close}>{t('Finish signing in later')}</Button>:<Button type="primary" loading={busy} onClick={()=>void save()}>{accessType==='subscription'?t(created?'Try signing in again':'Add and sign in'):t('Add account')}</Button>}><Space direction="vertical" className="full-width" size="middle">
      {signingIn?<><SignInProgress connectionId={created!} login={login} busy={busy} onChange={setLogin} onError={setError}/>
        {loginInProgress(login?.state)?<Text type="secondary">{t('The account is saved. If you close this, you can sign in from its card.')}</Text>:null}</>:null}
      <div hidden={signingIn}><Space direction="vertical" className="full-width" size="middle">
      <Text>{t('Provider')}</Text><Select aria-label={t('AI provider')} value={provider} options={providers.map(item=>({...item,label:<Space><ProviderLogo provider={item.value as Provider} size={18}/>{item.label}</Space>}))}
        onChange={value=>{setProvider(value);if(!('subscription' in PROVIDERS[value]))setAccessType('api');}}/>
      <Text>{t('Access')}</Text><Select aria-label={t('Provider access')} value={accessType} onChange={setAccessType} options={!('subscription' in PROVIDERS[provider])?[{value:'api',label:'API'}]:[{value:'subscription',label:t('Provider subscription')},{value:'api',label:'API'}]}/>
      <Text>{t('Account name')}</Text><Input aria-label={t('Account name')} placeholder={t('Optional display name')} value={name} onChange={event=>setName(event.target.value)}/>
      {accessType==='api'?<><Text>{t('Account email')}</Text><Input type="email" aria-label={t('Account email')} value={email} onChange={event=>setEmail(event.target.value)}/><Text type="secondary">{t('User supplied. Required when entering an API key; it is not verified by the provider.')}</Text><Text>{t('API credential')}</Text><Input.Password aria-label={t('API credential')} autoComplete="new-password" value={apiKey} onChange={event=>setApiKey(event.target.value)}/>
        <Text>{t('Endpoint')} {provider==='compatible'?'':t('(optional)')}</Text><Input aria-label={t('API endpoint')} placeholder={provider==='compatible'?'https://…/v1':t('Default provider endpoint')} value={endpoint} onChange={event=>setEndpoint(event.target.value)}/></>:
        <Paragraph type="secondary">{t('You sign in on the provider’s own login page next. RockIngest stores its credential privately.')}</Paragraph>}
      </Space></div>
      {error?<Alert type="error" message={error}/>:null}</Space></Drawer>;
}

/** Sends a tiny real request through this one account and says whether it answered. */
export function AccountResponse({connection,canConfigure,testAll}:{connection:Connection;canConfigure:boolean;testAll:number}){
  const [result,setResult]=useState<ResponseState>({state:'idle'}),[error,setError]=useState<string>();
  const running=useRef(false),mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const check=responsivenessCheck(connection),usable=connection.authenticationState==='connected'&&Boolean(check);
  const start=useCallback(async()=>{
    if(running.current||!check)return;running.current=true;setError(undefined);setResult({state:'checking',model:check.model});
    const began=Date.now();
    try{
      const {testId}=await ingestApi.checkAgentAccess(connection.id,{...check,needsVision:false});
      for(;;){
        await new Promise(resolve=>setTimeout(resolve,1500));if(!mounted.current)return;
        const next=responseState(check.model,await ingestApi.agentConnectionTest(connection.id,testId),(Date.now()-began)/1000);
        setResult(next);if(next.state!=='checking')return;
      }
    }catch(failure){setResult({state:'idle'});setError(errorText(failure));}
    finally{running.current=false;}
  },[connection.id,check?.model]); // eslint-disable-line react-hooks/exhaustive-deps
  const handled=useRef(testAll);
  useEffect(()=>{if(testAll!==handled.current){handled.current=testAll;if(usable&&canConfigure)void start();}},[testAll,usable,canConfigure,start]);
  return <Space wrap className="account-response">
    <Button icon={<Activity size={14}/>} loading={result.state==='checking'} disabled={!usable||!canConfigure} aria-label={t('Test whether {0} responds',connection.name)} onClick={()=>void start()}>{t('Test response')}</Button>
    {result.state==='checking'?<Text type="secondary">{t('Waiting for {0} to answer…',result.model)}</Text>:null}
    {result.state==='responded'?<Text type="success">{t('Responded in {0} sec · {1}',result.seconds,result.model)}</Text>:null}
    {result.state==='failed'?<Text type="danger">{t('Did not respond · {0}',result.model)}: {t(configurationError(result.code))}</Text>:null}
    {result.state==='no_answer'?<Text type="warning">{t('No answer after {0} min. It may be at its limit or busy, and the check stays queued.',RESPONSE_PATIENCE_SECONDS/60)}</Text>:null}
    {!check&&connection.authenticationState==='connected'?<Text type="secondary">{t('Refresh this account to list its models first.')}</Text>:null}
    {error?<Text type="danger">{error}</Text>:null}</Space>;
}

export function AccountActions({connection,revision,canConfigure,onUpdated,onRemoved}:{connection:Connection;revision:number;canConfigure:boolean;
  onUpdated:()=>Promise<void>;onRemoved:(id:string)=>Promise<void>}){
  const {modal,message}=App.useApp();const [busy,setBusy]=useState(false),[error,setError]=useState<string>();
  const label=connection.capabilities.accountIdentity?.email??connection.name;
  const activate=async(enabled:boolean)=>{setBusy(true);setError(undefined);try{
    await ingestApi.updateAgentConnection(connection.id,{enabled,expectedRevision:revision});await onUpdated();
  }catch(error){setError(errorText(error));await onUpdated();}finally{setBusy(false);}};
  const remove=()=>modal.confirm({title:t('Remove account {0}?',label),
    content:t('The account is removed from RockIngest and its saved sign-in is deleted after active requests finish. Past processing records are kept.'),
    okText:t('Remove account'),cancelText:t('Cancel'),okButtonProps:{danger:true},onOk:async()=>{
      setBusy(true);setError(undefined);try{await onRemoved(connection.id);void message.success(t('Account removed.'));}
      catch(error){setError(errorText(error));await onUpdated();throw error;}finally{setBusy(false);}
    }});
  return <Space direction="vertical"><Space wrap>
    <Switch aria-label={t('Activate account {0}',label)} checked={connection.enabled} checkedChildren={t('Active')} unCheckedChildren={t('Inactive')}
      loading={busy} disabled={!canConfigure||(!connection.enabled&&connection.authenticationState!=='connected')} onChange={value=>void activate(value)}/>
    <Button danger icon={<Trash2 size={14}/>} disabled={!canConfigure||busy} onClick={remove}>{t('Remove account')}</Button>
  </Space>{error?<Alert type="error" message={error}/>:null}</Space>;
}

type NoticeChoice={email:boolean;whatsapp:boolean};
function NoticeChoices({label,load,save}:{label:string;load:()=>Promise<NoticeChoice>;save:(value:NoticeChoice)=>Promise<NoticeChoice>}){
  const [value,setValue]=useState<NoticeChoice>(),[busy,setBusy]=useState(false),[error,setError]=useState<string>();
  useEffect(()=>{let active=true;void load().then(next=>{if(active)setValue(next);}).catch(error=>{if(active)setError(errorText(error));});return()=>{active=false;};},[load]);
  const change=async(next:NoticeChoice)=>{setBusy(true);setError(undefined);
    try{setValue(await save(next));}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <div className="sign-in-notices"><Text>{label}</Text>
    <Space wrap><Checkbox aria-label={t('Notify me by email')} checked={value?.email??false} disabled={!value||busy}
      onChange={event=>void change({email:event.target.checked,whatsapp:value?.whatsapp??false})}>{t('Email')}</Checkbox>
    <Checkbox aria-label={t('Notify me by WhatsApp')} checked={value?.whatsapp??false} disabled={!value||busy}
      onChange={event=>void change({email:value?.email??false,whatsapp:event.target.checked})}>WhatsApp</Checkbox></Space>
    <Paragraph type="secondary">{t('Sent to the verified email address or WhatsApp number in your Topomare account. Each person chooses for themselves.')}</Paragraph>
    {error?<Alert type="error" message={error}/>:null}</div>;
}

export function SignInNotices({connectionId}:{connectionId:string}){
  const load=useCallback(()=>ingestApi.agentNotifications(connectionId),[connectionId]);
  const save=useCallback((value:NoticeChoice)=>ingestApi.setAgentNotifications(connectionId,value),[connectionId]);
  return <NoticeChoices label={t('Tell me when this account needs signing in again')} load={load} save={save}/>;
}

const loadAgentUnavailable=()=>ingestApi.agentUnavailableNotifications();
const saveAgentUnavailable=(value:NoticeChoice)=>ingestApi.setAgentUnavailableNotifications(value);
export function AgentUnavailableNotices(){
  return <Card title={t('Notifications')}><NoticeChoices label={t('Tell me when no AI account can do a task')}
    load={loadAgentUnavailable} save={saveAgentUnavailable}/>
    <Paragraph type="secondary">{t('Sent once per task until the accounts or routing change, when work has to finish without AI verification.')}</Paragraph></Card>;
}

function ConnectionControls({connection,onUpdated,onDisconnect}:{connection:Connection;onUpdated:()=>void;onDisconnect:()=>Promise<void>}){
  const [email,setEmail]=useState(connection.capabilities.accountIdentity?.email??'');
  const [login,setLogin]=useState<LoginStatus>(),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();setError(undefined);onUpdated();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(connection.accessType!=='subscription')return;let active=true;void ingestApi.agentLoginStatus(connection.id).then(value=>{if(active)setLogin(value);}).catch(error=>{if(active)setError(errorText(error));});return()=>{active=false;};},[connection.id,connection.accessType]);
  useEffect(()=>{if(!loginInProgress(login?.state))return;let active=true;const timer=setInterval(()=>void ingestApi.agentLoginStatus(connection.id).then(value=>{if(!active)return;setLogin(value);setError(undefined);if(value.state==='connected')onUpdated();}).catch(error=>{if(active)setError(errorText(error));}),2000);return()=>{active=false;clearInterval(timer);};},[connection.id,login?.state,onUpdated]);
  return <Space direction="vertical" className="full-width" size="middle"><Space wrap>
    {/* A disconnected subscription account signs in again here; hiding the button left no way back (2026-11-12). */}
    {connection.accessType==='subscription'?<Button type={connection.authenticationState==='connected'?'default':'primary'} loading={busy} disabled={loginInProgress(login?.state)} onClick={()=>void action(async()=>{const started=await ingestApi.agentLogin(connection.id);setLogin({state:started.state,sessionId:started.sessionId,verificationUri:null,userCode:null,needsCode:false,errorCode:null});setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Sign in')}</Button>:null}
    <Button icon={<RefreshCw size={14}/>} loading={busy} disabled={connection.authenticationState!=='connected'} onClick={()=>void action(()=>ingestApi.refreshAgentModelCatalog(connection.id))}>{t('Refresh account')}</Button>
    {login?.sessionId&&loginInProgress(login.state)?<Button loading={busy} icon={<X size={14}/>} onClick={()=>void action(async()=>{await ingestApi.cancelAgentLogin(connection.id,login.sessionId!);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Cancel sign-in')}</Button>:null}</Space>
    <SignInProgress connectionId={connection.id} login={login} busy={busy} onChange={setLogin} onError={setError}/>
    <Paragraph type="secondary">{t('Access checks confirm that the selected configuration can complete a small text or image request. They use provider usage and do not measure task quality.')}</Paragraph>
    {connection.capabilities.modelCatalog?<><Space wrap><Tag color={connection.capabilities.modelCatalog.stale?'gold':'default'}>{t(connection.capabilities.modelCatalog.stale?'Catalog needs refresh':'Catalog retrieved')}</Tag>
      <Text type="secondary">{connection.capabilities.modelCatalog.source==='subscription_client'?t('Official provider client'):t('Provider API')}</Text>
      {connection.capabilities.modelCatalog.fetchedAt?<Text type="secondary">{new Date(connection.capabilities.modelCatalog.fetchedAt).toLocaleString()}</Text>:null}</Space>
      {connection.capabilities.modelCatalog.errorCode?<Alert type="warning" message={t(configurationError(connection.capabilities.modelCatalog.errorCode))}/>:null}
      <Space wrap>{connection.capabilities.modelCatalog.models.map(model=><Tag key={model}>{model}</Tag>)}</Space></>:null}
    {connection.accessType==='api'&&connection.authenticationState!=='disconnected'?<div><Text>{t('Account email')} · {t('User supplied')}</Text><Space.Compact className="full-width"><Input aria-label={t('Edit account email')} type="email" value={email} onChange={event=>setEmail(event.target.value)}/><Button disabled={!email||email===connection.capabilities.accountIdentity?.email} onClick={()=>void action(()=>ingestApi.updateAgentConnection(connection.id,{accountEmail:email.trim()}))}>{t('Save email')}</Button></Space.Compact></div>:null}
    {connection.accessType==='subscription'&&connection.authenticationState!=='disconnected'?<SignInNotices connectionId={connection.id}/>:null}
    <Space wrap><Button danger icon={<LogOut size={14}/>} loading={busy} disabled={connection.authenticationState==='disconnected'} onClick={()=>void action(onDisconnect)}>{t('Disconnect')}</Button>
      {connection.assignedRoutes.length?<Text type="secondary">{t('Preferred for: {0}',connection.assignedRoutes.join(', '))}</Text>:null}</Space>{error||login?.errorCode?<Alert type="error" message={error??t(configurationError(login?.errorCode))}/>:null}</Space>;
}

const activityItems=(activity:Settings['activity'])=>[
  {key:'attempts',label:t('Attempts'),children:activity.attempts},{key:'success',label:t('Succeeded'),children:activity.succeeded},
  {key:'failed',label:t('Failed'),children:activity.failed},{key:'active',label:t('Active'),children:activity.active},
  {key:'input',label:t('Input tokens'),children:activity.inputTokens?.toLocaleString()??t('Not reported')},
  {key:'output',label:t('Output tokens'),children:activity.outputTokens?.toLocaleString()??t('Not reported')}
];

const roles=Object.keys(TASK_TYPES) as TaskRole[];
const taskLabels:Record<TaskRole,string>={topo_extraction:'Topo extraction',topo_verification:'Topo verification',topo_escalation:'Topo escalation',runtime_review:'Source review',candidate_review:'Candidate review',fact_correction:'Fact correction',parser_repair:'Parser repair',targeted_repair:'Targeted repair'};
const taskNotes={topo_escalation:'Used after topo verification spends a photo’s repair rounds. Adaptive selection can learn which commissioned models resolve these difficult cases.'};
const tabs=['tasks','accounts','models','system'];
const initialTab=()=>{const key=new URLSearchParams(location.search).get('settingsTab')??'tasks';return tabs.includes(key)?key:'tasks';};
const equal=(a:unknown,b:unknown)=>JSON.stringify(a)===JSON.stringify(b);
const configurationLabel=(candidate:RoutingPreview['candidates'][number])=>candidate.model+' · '+t(nativeSettingsLabel(candidate.reasoningSettings));
function TaskCard({role,value,connections,previews,dirty,busy,onChange,onExplain,onResults,onRefresh}:{role:TaskRole;value:TaskRouting['tasks'][TaskRole];connections:Connection[];
  previews:RoutingPreview[];dirty:boolean;busy:boolean;onChange:(value:TaskRouting['tasks'][TaskRole])=>void;onExplain:(preview:RoutingPreview)=>void;onResults:(task:string)=>void;onRefresh:()=>void}){
  const preview=previews.find(item=>item.task===role),next=preview?.next;
  const choices=availableModels(connections);
  const primaryCount=value.primaryCount??1;
  const learning=value.adaptive??{enabled:false,explorationEvery:10,maxDailyExplorations:12,minIndependentCases:8,minSources:3,halfLifeDays:30,discoverModels:true};
  const add=(key:string)=>{const choice=choices.find(item=>item.key===key)!;
    const config:ExactConfiguration={provider:choice.provider,accessType:choice.accessType,endpoint:choice.endpoint,model:choice.model,reasoningSettings:{},accountPreferences:[]};
    onChange(value.primary?{...value,fallbacks:[...value.fallbacks,config]}:{...value,primary:config,fallbacks:[]});};
  const move=(position:number,direction:number)=>{const list=[value.primary!,...value.fallbacks],next=position+direction;
    [list[position],list[next]]=[list[next]!,list[position]!];onChange({...value,primary:list[0]!,fallbacks:list.slice(1)});};
  const remove=(index:number)=>{const list=[value.primary!,...value.fallbacks].filter((_,i)=>i!==index);
    onChange({...value,primary:list[0]??null,fallbacks:list.slice(1),primaryCount:Math.max(1,primaryCount-(index<primaryCount?1:0))});};
  return <Card className="task-policy-card" title={<Space wrap><Text strong>{t(taskLabels[role])}</Text>{!value.primary&&!learning.enabled?<Tag>{t('Unconfigured')}</Tag>:null}</Space>}>
    {role==='topo_escalation'?<Paragraph type="secondary">{t(taskNotes.topo_escalation)}</Paragraph>:null}
    <Space direction="vertical" className="full-width">
      <Space><Switch checked={learning.enabled} disabled={busy} aria-label={t('Learn model preferences for {0}',taskLabels[role])}
        onChange={enabled=>onChange({...value,adaptive:{...learning,enabled}})}/><Text>{t('Learn model preferences for this task')}</Text></Space>
      {learning.enabled?<><Paragraph type="secondary">{t('Compare commissioned models on ordinary tasks. Independent reviews and human decisions from multiple sources qualify a challenger for a live trial.')}</Paragraph>
        <Space wrap><Text>{t('Explore one in')}</Text><InputNumber min={5} max={100} value={learning.explorationEvery} disabled={busy}
          aria-label={t('Exploration interval for {0}',taskLabels[role])} onChange={n=>n!==null&&onChange({...value,adaptive:{...learning,explorationEvery:n}})}/>
          <Text>{t('tasks, at most per day')}</Text><InputNumber min={0} max={100} value={learning.maxDailyExplorations} disabled={busy}
          aria-label={t('Daily exploration limit for {0}',taskLabels[role])} onChange={n=>n!==null&&onChange({...value,adaptive:{...learning,maxDailyExplorations:n}})}/></Space>
        <Checkbox checked={learning.discoverModels} disabled={busy} onChange={event=>onChange({...value,adaptive:{...learning,discoverModels:event.target.checked}})}>{t('Discover and check new models on connected accounts')}</Checkbox>
        {preview?.learning?<Text type="secondary">{t('Learned order revision {0}',preview.learning.revision)}</Text>:null}</>:null}
    </Space>
    <div className="task-recommendation"><Text strong>{t('Next eligible configuration')}</Text>
      {next?<><div>{configurationLabel(next)}</div><div>{connections.find(connection=>connection.id===next.connectionId)?connectionLabel(connections.find(connection=>connection.id===next.connectionId)!):null}</div><Tag>{t(next.basis==='primary'?'Primary':'Fallback')} {next.position||''}</Tag></>:
        <Paragraph>{t(preview?'Waiting for an eligible configuration':'Loading selection…')}</Paragraph>}
      {dirty?<Paragraph type="secondary">{t('Preview reflects saved policies. Save to apply your draft.')}</Paragraph>:null}
      <Space wrap><Button size="small" disabled={!preview} onClick={()=>preview&&onExplain(preview)}>{t('Explain selection')}</Button><Button size="small" onClick={()=>onResults(role)}>{t('View task results')}</Button></Space>
    </div>
    {value.primary?[value.primary,...value.fallbacks].map((config,index)=><div className="task-configuration" key={index}>
      <Assignment label={`${t(taskLabels[role])} · ${index<primaryCount?t('Primary'):t('Fallback {0}',index-primaryCount+1)}`} value={config} connections={connections} busy={busy} onRefresh={onRefresh}
        onChange={next=>onChange(index?{...value,fallbacks:value.fallbacks.map((item,i)=>i===index-1?next:item)}:{...value,primary:next})}/>
      <Space wrap><Button size="small" disabled={busy||index===0} aria-label={t('Move configuration up')} icon={<ArrowUp size={14}/>} onClick={()=>move(index,-1)}/>
        <Button size="small" disabled={busy||index===value.fallbacks.length} aria-label={t('Move configuration down')} icon={<ArrowDown size={14}/>} onClick={()=>move(index,1)}/>
        {index===primaryCount?<Button size="small" disabled={busy} onClick={()=>onChange({...value,primaryCount:primaryCount+1})}>{t('Use as equal primary')}</Button>:null}
        {index>0&&index===primaryCount-1?<Button size="small" disabled={busy} onClick={()=>onChange({...value,primaryCount:primaryCount-1})}>{t('Use as fallback')}</Button>:null}
        <Button size="small" disabled={busy} onClick={()=>remove(index)}>{t('Remove configuration')}</Button></Space>
    </div>):<Paragraph type="secondary">{t(learning.enabled?'Eligible commissioned models supply this task’s learned order.':'Choose a model to enable this task.')}</Paragraph>}
    {value.fallbacks.length<11?<Select className="full-width" disabled={busy} showSearch value={null} optionFilterProp="label" aria-label={t('{0} add configuration',taskLabels[role])}
      placeholder={t(value.primary?'Add fallback configuration':'Choose primary configuration')} onOpenChange={open=>{if(open)onRefresh();}}
      options={choices.map(choice=>({value:choice.key,label:`${choice.model} · ${providerLabel(choice.provider)} · ${t(choice.accessType==='subscription'?'Subscription sign-in':'API')}${choice.endpoint&&choice.endpoint!==PROVIDERS[choice.provider].endpoint?' · '+choice.endpoint:''}`}))} onChange={add}/>:null}
  </Card>;
}

function SelectionDetails({preview,connections,onClose}:{preview:RoutingPreview|undefined;connections:Connection[];onClose:()=>void}){
  return <Drawer open={Boolean(preview)} title={t('Explain selection')} onClose={onClose} width={650}>
    {preview?<><Paragraph>{t(taskLabels[preview.task]??preview.task)}</Paragraph><Paragraph type="secondary">{t('As of {0}',new Date(preview.asOf).toLocaleString())}</Paragraph>
      <Paragraph>{t(preview.learning?'This order is learned from independent evidence for this task. Bounded experiments test under-used commissioned configurations. Subscriptions have priority. Each selection records its reason and policy revision.':'Subscriptions are always tried before API accounts. Equal primaries rotate per work item before ordered fallbacks. Each tries its preferred accounts, the global preference, then other suitable accounts. Access failures or independently assessed poor results can skip an entry. No other model or reasoning setting is chosen.')}</Paragraph>
      <Paragraph type="secondary">{t('Showing {0} of {1} candidate configurations.',Math.min(40,preview.candidates.length),preview.candidateCount??preview.candidates.length)}</Paragraph>
      <List dataSource={preview.candidates.slice(0,40)} renderItem={item=><List.Item><div className="full-width"><Text strong>{configurationLabel(item)}</Text>
        <div>{connections.find(connection=>connection.id===item.connectionId)?.name}</div><Space><Tag color={item.accessChecked?'green':'gold'}>{t(item.accessChecked?'Access checked':'Access check required')}</Tag><Tag>{t(item.available?'Available':'Temporarily unavailable')}</Tag></Space>
        <Paragraph type="secondary">{t('{0} distinct assessed inputs: {1} passed, {2} failed.',item.assessed,item.passed,item.failed)}</Paragraph></div></List.Item>}/>
      {preview.excluded.length?<Collapse items={[{key:'excluded',label:t('Excluded configurations ({0})',preview.excluded.length),children:<List dataSource={preview.excluded.slice(0,60)} renderItem={item=><List.Item><div><Text>{item.model}</Text><Paragraph type="secondary">{t(item.reason)}</Paragraph></div></List.Item>}/>}]} />:null}</>:null}
  </Drawer>;
}

function ModelExplorer({settings,initialTask,onUpdated,previews}:{settings:Settings;initialTask:string;onUpdated:()=>void;previews:RoutingPreview[]}){
  const [query,setQuery]=useState(''),[provider,setProvider]=useState('all'),[account,setAccount]=useState('all');
  const [task,setTask]=useState(initialTask),[selected,setSelected]=useState<{connection:Connection;model:string}>(),[error,setError]=useState<string>(),[offset,setOffset]=useState(0);
  const [results,setResults]=useState<Awaited<ReturnType<typeof ingestApi.modelResults>>>(),[busy,setBusy]=useState(false);
  const [reasoningSettings,setReasoningSettings]=useState<NativeSettings>({}),[vision,setVision]=useState(true);
  useEffect(()=>{setTask(initialTask);setOffset(0);},[initialTask]);
  useEffect(()=>{let live=true;void ingestApi.modelResults({...task!=='all'?{task}:{},...account!=='all'?{accountId:account}:{},offset}).then(value=>{if(live)setResults(value);}).catch(error=>{if(live)setError(errorText(error));});return()=>{live=false;};},[task,account,offset,settings.revision]);
  const entries=settings.connections.filter(connection=>connection.authenticationState==='connected').flatMap(connection=>[...new Set([...(connection.capabilities.modelCatalog?.models??[]),...(connection.capabilities.testedModels??[])])].map(model=>({key:connection.id+model,connection,model})));
  const filtered=entries.filter(item=>(provider==='all'||item.connection.provider===provider)&&(account==='all'||item.connection.id===account)&&`${item.model} ${item.connection.name} ${item.connection.capabilities.accountIdentity?.email??''}`.toLowerCase().includes(query.toLowerCase())&&
    (task==='all'||previews.find(item=>item.task===task)?.candidates.some(candidate=>candidate.connectionId===item.connection.id&&candidate.model===item.model)));
  const invalid=selected?nativeSettingsError(selected.connection.provider,selected.model,selected.connection.accessType,selected.connection.capabilities,reasoningSettings):null;
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();onUpdated();setError(undefined);}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <Space direction="vertical" className="full-width" size="large">
    <Card title={t('Model catalog')}><Paragraph type="secondary">{t('Models and reasoning controls depend on the account and access method. Browsing this catalog does not run models.')}</Paragraph>
      <div className="model-filters"><Input.Search aria-label={t('Search models')} placeholder={t('Search models or accounts')} value={query} onChange={event=>setQuery(event.target.value)}/>
        <Select aria-label={t('Filter provider')} value={provider} onChange={setProvider} options={[{value:'all',label:t('All providers')},...providers]}/>
        <Select aria-label={t('Filter account')} value={account} onChange={value=>{setAccount(value);setOffset(0);}} options={[{value:'all',label:t('All accounts')},...settings.connections.map(connection=>({value:connection.id,label:connectionLabel(connection)}))]}/>
        <Select aria-label={t('Filter task')} value={task} onChange={value=>{setTask(value);setOffset(0);}} options={[{value:'all',label:t('All tasks')},...Object.entries(taskLabels).map(([value,label])=>({value,label:t(label)}))]}/></div>
      <List pagination={{pageSize:12,hideOnSinglePage:true}} dataSource={filtered} locale={{emptyText:t('No models match these filters.')}} renderItem={item=><List.Item actions={[<Button key="details" onClick={()=>{setSelected(item);setReasoningSettings({});}}>{t('Model details')}</Button>]}>
        <Space direction="vertical"><Space wrap><ProviderLogo provider={item.connection.provider}/><Text strong>{item.model}</Text></Space>
          <div>{connectionLabel(item.connection)}</div><Text type="secondary">{t(item.connection.capabilities.modelCatalog?.entries?.find(entry=>entry.model===item.model)?.suggested?'Suggested by provider documentation':'Discovered on this account')}</Text></Space></List.Item>}/>
    </Card>
    <Card title={t('Task results')}><Paragraph>{t('Completed requests are operational history. Only independent checks and attributable human decisions assess task quality. Unassessed and historical attempts remain pending; model agreement alone does not count as a pass.')}</Paragraph>
      {results?<><Text type="secondary">{t('As of {0}',new Date(results.asOf).toLocaleString())}</Text><Table size="small" rowKey="id" dataSource={results.items} scroll={{x:760}} pagination={{current:offset/30+1,pageSize:30,total:results.total,onChange:page=>setOffset((page-1)*30),showSizeChanger:false}}
        columns={[{title:t('Task'),dataIndex:'task',render:value=>t(taskLabels[value as TaskRole]??value)},{title:t('Configuration'),render:(_,row)=><><Text>{row.model}</Text><div>{row.reasoningSettings!==null?t(nativeSettingsLabel(row.reasoningSettings)):`${t('Historical settings')}: ${row.reasoningEffort}${row.reasoningBudget!==null?' · '+row.reasoningBudget:''}`} </div><Text type="secondary">{row.accountName}</Text></>},
          {title:t('Request'),dataIndex:'state',render:value=>t(value)},{title:t('Quality assessment'),render:(_,row)=>row.assessments.length?<Tag color={row.assessments.some(item=>item.verdict==='failed')?'red':'green'}>{t(row.assessments.some(item=>item.verdict==='failed')?'Failed check':'Passed check')}</Tag>:<Tag>{t('Pending assessment')}</Tag>},
          {title:t('When'),dataIndex:'createdAt',render:value=>new Date(value).toLocaleString()}]}
        expandable={{columnTitle:t('Details'),columnWidth:80,expandedRowRender:row=><div><Text type="secondary">{t('Attempt {0}',row.id)}</Text><Paragraph>{t('Selection basis')}: {t(String(row.selection.basis??'Historical selection'))}</Paragraph>{row.assessments.map(item=><Paragraph key={item.sourceId}>{t(item.kind)} · {item.detail} · {item.sourceId}</Paragraph>)}{row.errorCode?<Text>{t(configurationError(row.errorCode))}</Text>:null}</div>}}/></>:<Empty/>}
    </Card>
    {error?<Alert type="error" message={error}/>:null}
    <Drawer title={selected?.model??t('Model details')} width={560} open={Boolean(selected)} onClose={()=>setSelected(undefined)}>
      {selected?<Space direction="vertical" className="full-width" size="middle">{connectionLabel(selected.connection)}
        <NativeReasoning provider={selected.connection.provider} model={selected.model} accessType={selected.connection.accessType}
          capabilities={selected.connection.capabilities} value={reasoningSettings} onChange={setReasoningSettings} disabled={busy}/>
        <Checkbox checked={vision} onChange={event=>setVision(event.target.checked)}>{t('Include image input in the access check')}</Checkbox>
        <Paragraph type="secondary">{t('Access checks confirm that the selected configuration can complete a small text or image request. They use provider usage and do not measure task quality.')}</Paragraph>
        <Button loading={busy} disabled={Boolean(invalid)} onClick={()=>void action(()=>ingestApi.checkAgentAccess(selected.connection.id,{model:selected.model,reasoningSettings,needsVision:vision}))}>{t('Check access')}</Button>
        <List size="small" dataSource={settings.checks.filter(check=>check.connectionId===selected.connection.id&&check.model===selected.model).slice(0,8)} renderItem={check=><List.Item><div>{t(check.state)} · {check.reasoningSettings===null?t('Historical settings'):t(nativeSettingsLabel(check.reasoningSettings))}{check.errorCode?<Paragraph type="secondary">{t(configurationError(check.errorCode))}</Paragraph>:null}</div></List.Item>}/>
      </Space>:null}
    </Drawer>
  </Space>;
}

export function ProcessingSettingsScreen({access}:{access:WorkspaceAccess}){
  useWorkspacePreferences();const {message}=App.useApp();const [testAll,setTestAll]=useState(0);const [settings,setSettings]=useState<Settings>(),[error,setError]=useState<string>(),[busy,setBusy]=useState(false),[adding,setAdding]=useState(false);
  const [tab,setTab]=useState(initialTab),[resultsTask,setResultsTask]=useState('all'),[previews,setPreviews]=useState<RoutingPreview[]>([]),[explanation,setExplanation]=useState<RoutingPreview>();
  const [taskDraft,setTaskDraft]=useState<{value:TaskRouting;base:TaskRouting}>(),[sourceDraft,setSourceDraft]=useState<{value:Settings['sourceDefaults'];base:Settings['sourceDefaults']}>();
  const refreshing=useRef(new Set<string>()),generation=useRef(0),alive=useRef(true);
  const load=useCallback(async()=>{const current=++generation.current;try{const value=await ingestApi.modelSettings();if(alive.current&&current===generation.current)setSettings(value);
    const preview=await ingestApi.routingPreview();if(alive.current&&current===generation.current){setPreviews(preview.previews);setError(undefined);}
  }catch(error){if(alive.current&&current===generation.current)setError(errorText(error));}},[]);
  useEffect(()=>{alive.current=true;void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);const back=()=>setTab(initialTab());window.addEventListener('popstate',back);return()=>{alive.current=false;clearInterval(timer);window.removeEventListener('popstate',back);};},[load]);
  const changeTab=(key:string)=>{setTab(key);const url=new URL(location.href);url.searchParams.set('settingsTab',key);history.replaceState(history.state,'',url);};
  const refreshCatalogs=useCallback(()=>{if(!settings)return;for(const connection of settings.connections){
    const catalog=connection.capabilities.modelCatalog;if(!connection.enabled||connection.authenticationState!=='connected'||refreshing.current.has(connection.id)||catalog&&!catalog.stale&&catalog.fetchedAt&&Date.now()-Date.parse(catalog.fetchedAt)<3600000)continue;
    refreshing.current.add(connection.id);void ingestApi.refreshAgentModelCatalog(connection.id).then(()=>load()).catch(error=>setError(errorText(error)));
  }},[settings,load]);
  useEffect(()=>{refreshCatalogs();},[refreshCatalogs]);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);setError(undefined);try{await work();await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  const routing=taskDraft?.value??settings?.routing,source=sourceDraft?.value??settings?.sourceDefaults;
  const taskConflict=Boolean(taskDraft&&settings&&!equal(taskDraft.base,settings.routing));
  const sourceConflict=Boolean(sourceDraft&&settings&&!equal(sourceDraft.base,settings.sourceDefaults));
  const changeRouting=(value:TaskRouting)=>setTaskDraft(current=>({value,base:current?.base??settings!.routing}));
  const saveTasks=()=>action(async()=>{if(!settings||!routing||taskConflict)return;const result=await ingestApi.saveTaskRouting({expectedRevision:settings.revision,routing});setTaskDraft(undefined);void message.success(t('Task configurations saved. Access checks run in the background.'));if(!result.checksQueued)setError(t('Configurations are saved. Access checks will be queued when processing resumes.'));});
  const saveSources=()=>action(async()=>{if(!settings||!source||sourceConflict)return;await ingestApi.saveSourceDefaults({expectedRevision:settings.revision,sourceDefaults:source});setSourceDraft(undefined);void message.success(t('Source defaults saved.'));});
  const disconnect=async(id:string)=>{if(!settings)return;await ingestApi.disconnectAgentConnection(id,settings.revision);setTaskDraft(current=>{if(!current)return current;const strip=(value:TaskRouting)=>routingAfterDisconnect(value,id);return {value:strip(current.value),base:strip(current.base)};});await load();};
  const removeAccount=async(id:string)=>{if(!settings)return;await ingestApi.removeAgentConnection(id,settings.revision);setTaskDraft(current=>current?
    {value:routingAfterDisconnect(current.value,id),base:routingAfterDisconnect(current.base,id)}:current);await load();};
  const pause=()=>action(async()=>{if(!settings)return;const current=await ingestApi.automationControl();await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:current.revision,action:settings.health.paused?'continue':'suspend'});});
  return <div className="settings-page adaptive-settings"><div className="page-heading"><div><Title level={1}>{t('Settings')}</Title><Paragraph type="secondary">{t('Task configurations, connected accounts and evidence from actual work.')}</Paragraph></div></div>
    {error?<Alert closable onClose={()=>setError(undefined)} type="error" message={error}/>:null}
    {settings&&routing&&source?<SettingsSections activeKey={tab} onChange={changeTab} items={[
      {key:'tasks',label:<Space>{t('Tasks')}{taskDraft?<Tag color="gold">{t('Unsaved')}</Tag>:null}</Space>,children:<Space direction="vertical" className="full-width" size="large">
        <Card title={t('Task configurations')} extra={<Space>{taskDraft?<Button onClick={()=>setTaskDraft(undefined)}>{t('Discard draft')}</Button>:null}<Button type="primary" loading={busy} disabled={!taskDraft||taskConflict} onClick={()=>void saveTasks()}>{t('Save task configurations')}</Button></Space>}>
          <Paragraph>{t('Choose exact models and provider reasoning settings for each task. Fallbacks run in the order you set. Independent task results can exclude a poor configuration; they never introduce or reorder models.')}</Paragraph>
          {taskConflict?<Alert type="warning" message={t('Saved task configurations changed elsewhere. Your draft is preserved. Discard it to load the saved version.')}/>:null}
          <label className="global-account"><Text strong>{t('Preferred account (optional)')}</Text><Select allowClear placeholder={t('Any suitable connected account')} aria-label={t('Global preferred account')} value={routing.preferredAccountId??undefined}
            options={settings.connections.filter(connection=>connection.authenticationState==='connected'&&connection.enabled).map(connection=>({value:connection.id,label:connectionLabel(connection)}))} onChange={value=>changeRouting({...routing,preferredAccountId:value??null})}/></label>
          <Text type="secondary">{t('This preference applies when the account supports the selected configuration. Other suitable accounts remain available.')}</Text>
        </Card>
        {roles.map(role=><TaskCard key={role} role={role} value={routing.tasks[role]} connections={settings.connections} previews={previews} busy={busy} dirty={Boolean(taskDraft)} onRefresh={refreshCatalogs}
          onChange={value=>changeRouting({...routing,tasks:{...routing.tasks,[role]:value}})} onExplain={setExplanation} onResults={task=>{setResultsTask(task);changeTab('models');}}/>)}
        <Alert type="info" message={t('Configurations are saved independently of access checks. Pending configurations cannot run tasks; eligible fallbacks continue processing.')}/>
      </Space>},
      {key:'accounts',label:t('Accounts'),children:<Card title={t('Connected accounts')} extra={<Space wrap><Button icon={<Activity size={16}/>} disabled={!access.configure} onClick={()=>setTestAll(count=>count+1)}>{t('Test all accounts')}</Button><Button icon={<Plus size={16}/>} onClick={()=>setAdding(true)}>{t('Add account')}</Button></Space>}>
        <Paragraph type="secondary">{t('Add multiple accounts from each provider. Assignment preferences are optional; accounts stay available when they are not preferred.')}</Paragraph>
        <List className="connection-list" dataSource={settings.connections} renderItem={connection=><List.Item key={connection.id}><Card size="small" className="connection-card" title={<Space wrap><ProviderLogo provider={connection.provider} size={24}/><Text strong>{connection.name}</Text><Tag>{providerLabel(connection.provider)}</Tag><Tag>{t(accessLabel(connection))}</Tag></Space>}>
          <div className="account-identity"><Text strong>{connection.capabilities.accountIdentity?.email??t('Email unavailable')}</Text>{connection.capabilities.accountIdentity?.source==='user'?<Tag>{t('User supplied')}</Tag>:null}{connection.capabilities.accountIdentity?.plan?<Tag>{connection.capabilities.accountIdentity.plan}</Tag>:null}</div>
          <AccountActions connection={connection} revision={settings.revision} canConfigure={access.configure} onUpdated={load} onRemoved={removeAccount}/>
          <AccountResponse connection={connection} canConfigure={access.configure} testAll={testAll}/>
          <Descriptions size="small" column={{xs:1,sm:2}} items={[{key:'auth',label:t('Authentication'),children:<Tag color={connection.authenticationState==='connected'?'green':'default'}>{t(connection.authenticationState==='connected'?'Connected':connection.authenticationState==='disconnected'?'Disconnected':'Sign-in required')}</Tag>},
            {key:'status',label:t('Provider status'),children:t(connection.providerStatus.state)},{key:'routes',label:t('Account preference'),children:connection.assignedRoutes.length?connection.assignedRoutes.map(route=>t(route)).join(', '):t(connection.enabled&&connection.authenticationState==='connected'?'Available automatically':'Not available')},
            {key:'models',label:t('Models in catalog'),children:connection.capabilities.modelCatalog?.models.length??0}]}/>
          <Collapse ghost items={[{key:'manage',label:t('Manage account'),children:<ConnectionControls connection={connection} onUpdated={load} onDisconnect={()=>disconnect(connection.id)}/>}]} /></Card></List.Item>}/>
      </Card>},
      {key:'models',label:t('Models & results'),children:<ModelExplorer settings={settings} initialTask={resultsTask} onUpdated={load} previews={previews}/>},
      {key:'system',label:<Space>{t('Sources & system')}{sourceDraft?<Tag color="gold">{t('Unsaved')}</Tag>:null}</Space>,children:<Space direction="vertical" className="full-width" size="large">
        <Card title={t('Source defaults')} extra={<Space>{sourceDraft?<Button onClick={()=>setSourceDraft(undefined)}>{t('Discard draft')}</Button>:null}<Button loading={busy} disabled={!sourceDraft||sourceConflict} onClick={()=>void saveSources()}>{t('Save defaults')}</Button></Space>}>
          {sourceConflict?<Alert type="warning" message={t('Saved source defaults changed elsewhere. Your draft is preserved.')}/>:null}<Paragraph type="secondary">{t('These defaults apply to new URLs. Existing sources keep their own schedule and scope.')}</Paragraph>
          <Space wrap><Text>{t('Check every')}</Text><InputNumber aria-label={t('Default days between checks')} min={5/1440} max={365} value={source.checkIntervalMinutes/1440} onChange={days=>{if(days)setSourceDraft(current=>({base:current?.base??settings.sourceDefaults,value:{...source,checkIntervalMinutes:Math.round(days*1440)}}));}}/><Text>{t('days')}</Text>
            <Select aria-label={t('Default capture scope')} value={source.scope} options={[{value:'website',label:t('Same website')},{value:'section',label:t('This section')},{value:'page',label:t('This page')}]} onChange={scope=>setSourceDraft(current=>({base:current?.base??settings.sourceDefaults,value:{...source,scope}}))}/></Space>
        </Card>
        <Card title={t('Activity')}><Paragraph type="secondary">{t('Observed requests and token counts reported by providers. Provider limits are not estimated across different access methods.')}</Paragraph><Descriptions column={{xs:1,sm:2,md:3}} items={activityItems(settings.activity)}/></Card>
        <AgentUnavailableNotices/>
        <Card title={t('System health')}><Descriptions column={{xs:1,sm:2}} items={[{key:'processing',label:t('Processing'),children:t(settings.health.paused?'Paused':'Enabled')},{key:'calls',label:t('Active agent calls'),children:settings.health.activeCalls},{key:'delivery',label:t('Pending deliveries'),children:settings.health.pendingDeliveries},
          {key:'backup',label:t('Latest backup'),children:settings.health.backupCompletedAt?new Date(settings.health.backupCompletedAt).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB'):t('No completed backup')},{key:'fresh',label:t('Backup health'),children:<Tag color={settings.health.backupFresh?'green':'gold'}>{t(settings.health.backupFresh?'Current':'Needs attention')}</Tag>}]}/>
          {access.operate?<Button loading={busy} onClick={()=>void pause()}>{t(settings.health.paused?'Resume background processing':'Pause background processing')}</Button>:null}</Card>
      </Space>}
    ]}/>:null}
    <ConnectionSetup open={adding} onClose={()=>setAdding(false)} onSaved={()=>void load()}/><SelectionDetails preview={explanation} connections={settings?.connections??[]} onClose={()=>setExplanation(undefined)}/>
  </div>;
}
