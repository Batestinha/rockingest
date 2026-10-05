import xaiMark from './assets/providers/xai.svg';
import deepseekMark from './assets/providers/deepseek.svg';
import qwenMark from './assets/providers/qwen.svg';
import kimiMark from './assets/providers/kimi.svg';
import cohereMark from './assets/providers/cohere.svg';
import zaiMark from './assets/providers/zai.svg';
import {t} from './i18n.js';
import {getPreferences} from './workspace-preferences.js';
import {useWorkspacePreferences} from './use-workspace-preferences.js';
import {Alert,App,Button,Card,Collapse,Descriptions,Drawer,Input,InputNumber,List,Select,Space,Switch,Tag,Typography,Tabs,Empty,Checkbox,Table} from 'antd';
import {ArrowDown,ArrowUp,LogOut,Network,Plus,RefreshCw,X} from 'lucide-react';
import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {siAnthropic,siGooglegemini,siOpenai,siMeta,siMinimax,siMistralai} from 'simple-icons';
import {PROVIDERS,modelCategory,reasoningControls,TASK_TYPES,type TaskRole,type TaskRouting,type ModelCategory,type RoutingPreview,
  type AgentAssignment,type ModelSettings as Settings,type ReasoningEffort} from '@topomare/rockingest-core';
import {ingestApi,type WorkspaceAccess} from './api.js';
import {availableModels,configurationError} from './processingSettingsState.js';

const {Title,Text,Paragraph}=Typography;
type Connection=Settings['connections'][number];
type Provider=Connection['provider'];
type LoginStatus=Awaited<ReturnType<typeof ingestApi.agentLoginStatus>>;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('Settings could not be updated.');
const providers=Object.entries(PROVIDERS).map(([value,provider])=>({value:value as Provider,label:provider.name}));
const categoryLabels:Record<ModelCategory,string>={efficient:'Efficient',balanced:'Balanced',frontier:'Frontier'};
const effortLabels:Record<ReasoningEffort,string>={model_default:'Model default',none:'None',minimal:'Minimal',low:'Low',medium:'Medium',high:'High',xhigh:'Extra high',max:'Maximum'};
const providerLabel=(provider:string)=>providers.find(item=>item.value===provider)?.label??provider;

function ProviderLogo({provider,size=20}:{provider:Provider;size?:number}){
  const icon=({openai:siOpenai,anthropic:siAnthropic,google:siGooglegemini,meta:siMeta,minimax:siMinimax,mistral:siMistralai} as Partial<Record<Provider,typeof siOpenai>>)[provider];
  const mark=({xai:xaiMark,deepseek:deepseekMark,qwen:qwenMark,kimi:kimiMark,cohere:cohereMark,zai:zaiMark} as Partial<Record<Provider,string>>)[provider];
  if(mark)return <span className="provider-logo" role="img" aria-label={providerLabel(provider)} style={{display:'inline-block',width:size,height:size,backgroundColor:'currentColor',maskImage:`url("${mark}")`,WebkitMaskImage:`url("${mark}")`,maskSize:'contain',maskRepeat:'no-repeat',maskPosition:'center'}}/>;
  if(!icon)return <span className="provider-logo compatible"><Network aria-hidden size={size}/></span>;
  return <span className={`provider-logo ${provider}`} title={providerLabel(provider)} aria-label={providerLabel(provider)}>
    <svg role="img" viewBox="0 0 24 24" width={size} height={size} fill="currentColor"><path d={icon.path}/></svg>
  </span>;
}

const accessLabel=(connection:Connection)=>connection.accessType==='subscription'?'Subscription sign-in':
  connection.endpoint?.replace(/\/+$/u,'')==='http://rockingest-local-model:8000/v1'?'Local model':connection.provider==='compatible'?'Compatible API':'API';
const connectionLabel=(connection:Connection)=><span className="account-option"><ProviderLogo provider={connection.provider} size={16}/><span className="account-option-text">
  <span>{connection.name}</span><small>{connection.capabilities.accountIdentity?.email??t('Email unavailable')} · {t(accessLabel(connection))}</small></span></span>;


function Assignment({label,value,connections,onChange,onRefresh,busy}:{label:string;value:AgentAssignment;connections:Connection[];busy:boolean;
  onChange:(value:AgentAssignment)=>void;onRefresh:()=>void}){
  const choices=useMemo(()=>availableModels(connections,value),[connections,value]);
  const selected=JSON.stringify([value.provider,value.model]);
  const suitable=connections.filter(item=>item.provider===value.provider&&item.enabled&&item.authenticationState==='connected');
  const native=suitable.map(connection=>reasoningControls(value.provider,value.model,connection.capabilities));
  const efforts=[...new Set<ReasoningEffort>(['model_default',...native.flatMap(item=>item.efforts),...(value.reasoningEffort?[value.reasoningEffort]:[])])];
  const budget=native.find(item=>item.budget)?.budget;
  const move=(id:string,direction:number)=>{
    const current=[...value.accountPreferences],position=current.indexOf(id),next=position+direction;
    if(position<0||next<0||next>=current.length)return;[current[position],current[next]]=[current[next]!,current[position]!];
    onChange({...value,accountPreferences:current});
  };
  return <div className="assignment-card"><div className="assignment-heading"><Text strong>{label}</Text>
</div>
    <div className="assignment-fields">
      <label><Text type="secondary">{t('Exact model')}</Text><Select disabled={busy} showSearch value={selected} onOpenChange={open=>{if(open)onRefresh();}}
        aria-label={t('{0} exact model',label)} optionFilterProp="search" options={choices.map(choice=>({value:choice.key,
          search:`${providerLabel(choice.provider)} ${choice.model} ${choice.displayName}`,
          label:<Space><ProviderLogo provider={choice.provider} size={16}/><span>{choice.displayName}</span>{!choice.listed?<Tag>{t('Previously selected or checked')}</Tag>:null}</Space>}))}
        onChange={key=>{const choice=choices.find(item=>item.key===key)!;onChange({provider:choice.provider,model:choice.model,
          reasoningEffort:'model_default',accountPreferences:[]});}}/></label>
      <label><Text type="secondary">{t('Reasoning effort')}</Text><Select disabled={busy} value={value.reasoningEffort??'model_default'}
        aria-label={t('{0} reasoning effort',label)} options={efforts.map(effort=>({value:effort,label:t(effort==='model_default'&&efforts.length===1&&!budget?'Provider controlled':effortLabels[effort])}))}
        onChange={(reasoningEffort:ReasoningEffort)=>{const {reasoningBudget,...rest}=value;onChange({...rest,reasoningEffort});}}/></label>
      {budget?<label><Text type="secondary">{t('Thinking budget (tokens)')}</Text><InputNumber aria-label={t('{0} thinking budget',label)} min={budget.min} max={Math.min(64512,budget.max)} value={value.reasoningBudget??null} placeholder={t('Provider default')} onChange={number=>{const {reasoningBudget,...rest}=value;onChange({...rest,reasoningEffort:'model_default',...(number!==null?{reasoningBudget:number}:{})});}}/></label>:null}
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
  const [email,setEmail]=useState('');
  const [endpoint,setEndpoint]=useState(''),[apiKey,setApiKey]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const save=async()=>{setBusy(true);try{await ingestApi.createAgentConnection({name:name||providerLabel(provider),provider,accessType,
    ...(accessType==='api'?{...(apiKey?{apiKey,accountEmail:email.trim()}:{}),...(endpoint?{endpoint}:{})}:{})});setApiKey('');setName('');setEndpoint('');setError(undefined);onSaved();onClose();}
    catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <Drawer title={t('Add AI account')} open={open} onClose={()=>{setApiKey('');onClose();}} width={460}
    footer={<Button type="primary" loading={busy} onClick={()=>void save()}>{t('Add account')}</Button>}><Space direction="vertical" className="full-width" size="middle">
      <Text>{t('Provider')}</Text><Select aria-label={t('AI provider')} value={provider} options={providers.map(item=>({...item,label:<Space><ProviderLogo provider={item.value as Provider} size={18}/>{item.label}</Space>}))}
        onChange={value=>{setProvider(value);if(!('subscription' in PROVIDERS[value]))setAccessType('api');}}/>
      <Text>{t('Access')}</Text><Select aria-label={t('Provider access')} value={accessType} onChange={setAccessType} options={!('subscription' in PROVIDERS[provider])?[{value:'api',label:'API'}]:[{value:'subscription',label:t('Provider subscription')},{value:'api',label:'API'}]}/>
      <Text>{t('Account name')}</Text><Input aria-label={t('Account name')} placeholder={t('Optional display name')} value={name} onChange={event=>setName(event.target.value)}/>
      {accessType==='api'?<><Text>{t('Account email')}</Text><Input type="email" aria-label={t('Account email')} value={email} onChange={event=>setEmail(event.target.value)}/><Text type="secondary">{t('User supplied. Required when entering an API key; it is not verified by the provider.')}</Text><Text>{t('API credential')}</Text><Input.Password aria-label={t('API credential')} autoComplete="new-password" value={apiKey} onChange={event=>setApiKey(event.target.value)}/>
        <Text>{t('Endpoint')} {provider==='compatible'?'':t('(optional)')}</Text><Input aria-label={t('API endpoint')} placeholder={provider==='compatible'?'https://…/v1':t('Default provider endpoint')} value={endpoint} onChange={event=>setEndpoint(event.target.value)}/></>:
        <Paragraph type="secondary">{t('After adding the account, sign in through the provider’s own login page. Rockingest stores its credential privately.')}</Paragraph>}
      {error?<Alert type="error" message={error}/>:null}</Space></Drawer>;
}

function ConnectionControls({connection,onUpdated,onDisconnect}:{connection:Connection;onUpdated:()=>void;onDisconnect:()=>Promise<void>}){
  const [email,setEmail]=useState(connection.capabilities.accountIdentity?.email??'');
  const [login,setLogin]=useState<LoginStatus>(),[code,setCode]=useState(''),[error,setError]=useState<string>(),[busy,setBusy]=useState(false);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();setError(undefined);onUpdated();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  useEffect(()=>{if(!login||!['starting','awaiting_user','checking'].includes(login.state))return;const timer=setInterval(()=>void ingestApi.agentLoginStatus(connection.id).then(value=>{setLogin(value);if(value.state==='connected')onUpdated();}).catch(error=>setError(errorText(error))),2000);return()=>clearInterval(timer);},[connection.id,login?.state,onUpdated]);
  return <Space direction="vertical" className="full-width" size="middle"><Space wrap>
    {connection.accessType==='subscription'&&connection.authenticationState!=='disconnected'?<Button loading={busy} onClick={()=>void action(async()=>{await ingestApi.agentLogin(connection.id);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Sign in')}</Button>:null}
    <Button icon={<RefreshCw size={14}/>} loading={busy} disabled={connection.authenticationState!=='connected'} onClick={()=>void action(()=>ingestApi.refreshAgentModelCatalog(connection.id))}>{t('Refresh account')}</Button>
    {login?.sessionId&&['starting','awaiting_user','checking'].includes(login.state)?<Button icon={<X size={14}/>} onClick={()=>void action(async()=>{await ingestApi.cancelAgentLogin(connection.id,login.sessionId!);setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Cancel sign-in')}</Button>:null}</Space>
    {login?.verificationUri?<div className="connection-login"><a href={login.verificationUri} target="_blank" rel="noreferrer">{t('Continue on the provider’s login page')}</a>{login.userCode?<Paragraph copyable>{login.userCode}</Paragraph>:null}
      {login.needsCode?<Space><Input.Password aria-label={t('Provider authorization code')} autoComplete="off" value={code} onChange={event=>setCode(event.target.value)}/><Button disabled={!code} onClick={()=>void action(async()=>{await ingestApi.agentLoginCode(connection.id,code);setCode('');setLogin(await ingestApi.agentLoginStatus(connection.id));})}>{t('Complete sign-in')}</Button></Space>:null}</div>:null}
    <Paragraph type="secondary">{t('Access checks confirm that the selected configuration can complete a small text or image request. They use provider usage and do not measure task quality.')}</Paragraph>
    {connection.capabilities.modelCatalog?<><Space wrap><Tag color={connection.capabilities.modelCatalog.stale?'gold':'default'}>{t(connection.capabilities.modelCatalog.stale?'Catalog needs refresh':'Catalog retrieved')}</Tag>
      <Text type="secondary">{connection.capabilities.modelCatalog.source==='subscription_client'?t('Official provider client'):t('Provider API')}</Text>
      {connection.capabilities.modelCatalog.fetchedAt?<Text type="secondary">{new Date(connection.capabilities.modelCatalog.fetchedAt).toLocaleString()}</Text>:null}</Space>
      {connection.capabilities.modelCatalog.errorCode?<Alert type="warning" message={t(configurationError(connection.capabilities.modelCatalog.errorCode))}/>:null}
      <Space wrap>{connection.capabilities.modelCatalog.models.map(model=><Tag key={model}>{model}</Tag>)}</Space></>:null}
    {connection.accessType==='api'&&connection.authenticationState!=='disconnected'?<div><Text>{t('Account email')} · {t('User supplied')}</Text><Space.Compact className="full-width"><Input aria-label={t('Edit account email')} type="email" value={email} onChange={event=>setEmail(event.target.value)}/><Button disabled={!email||email===connection.capabilities.accountIdentity?.email} onClick={()=>void action(()=>ingestApi.updateAgentConnection(connection.id,{accountEmail:email.trim()}))}>{t('Save email')}</Button></Space.Compact></div>:null}
    <Space wrap><Button danger icon={<LogOut size={14}/>} loading={busy} disabled={connection.authenticationState==='disconnected'} onClick={()=>void action(onDisconnect)}>{t('Disconnect')}</Button>
      {connection.assignedRoutes.length?<Text type="secondary">{t('Preferred for: {0}',connection.assignedRoutes.join(', '))}</Text>:null}</Space>{error||login?.errorCode?<Alert type="error" message={error??t(configurationError(login?.errorCode))}/>:null}</Space>;
}

const activityItems=(activity:Settings['activity'])=>[
  {key:'attempts',label:t('Attempts'),children:activity.attempts},{key:'success',label:t('Succeeded'),children:activity.succeeded},
  {key:'failed',label:t('Failed'),children:activity.failed},{key:'active',label:t('Active'),children:activity.active},
  {key:'input',label:t('Input tokens'),children:activity.inputTokens?.toLocaleString()??t('Not reported')},
  {key:'output',label:t('Output tokens'),children:activity.outputTokens?.toLocaleString()??t('Not reported')}
];

const roles:TaskRole[]=['extraction','verification','recovery'];
const roleLabels:Record<TaskRole,string>={extraction:'Extraction',verification:'Verification',recovery:'Recovery'};
const taskLabels:Record<string,string>={topo_extraction:'Topo extraction',topo_verification:'Topo verification',runtime_review:'Source review',candidate_review:'Candidate review',fact_correction:'Fact correction',parser_repair:'Parser repair',targeted_repair:'Targeted repair'};
const roleCopy:Record<TaskRole,string>={extraction:'Read source material and extract candidate facts.',verification:'Check candidate facts, citations and source coverage.',recovery:'Investigate processing failures and repair parsers.'};
const tabs=['tasks','accounts','models','system'];
const initialTab=()=>{const key=new URLSearchParams(location.search).get('settingsTab')??'tasks';return tabs.includes(key)?key:'tasks';};
const equal=(a:unknown,b:unknown)=>JSON.stringify(a)===JSON.stringify(b);
const configurationLabel=(candidate:RoutingPreview['candidates'][number])=>candidate.model+' · '+(candidate.reasoningBudget!==null?t('{0} thinking tokens',candidate.reasoningBudget):t(effortLabels[candidate.reasoningEffort]));

function TaskCard({role,value,connections,previews,dirty,busy,onChange,onExplain,onResults,onRefresh}:{role:TaskRole;value:TaskRouting['tasks'][TaskRole];connections:Connection[];
  previews:RoutingPreview[];dirty:boolean;busy:boolean;onChange:(value:TaskRouting['tasks'][TaskRole])=>void;onExplain:(preview:RoutingPreview)=>void;onResults:(task:string)=>void;onRefresh:()=>void}){
  const [task,setTask]=useState(Object.keys(TASK_TYPES).find(key=>TASK_TYPES[key as keyof typeof TASK_TYPES]===role)!);
  const preview=previews.find(item=>item.task===task),next=preview?.next,recommendation=preview?.candidates[0];
  const seed=connections.find(connection=>connection.enabled&&connection.authenticationState==='connected'&&connection.capabilities.modelCatalog?.models.length);
  const options=Object.entries(TASK_TYPES).filter(([,type])=>type===role).map(([value])=>({value,label:t(taskLabels[value]!)}));
  return <Card className="task-policy-card" title={<Space><Text strong>{t(roleLabels[role])}</Text><Tag>{t(value.override?'Specific configuration':'Automatic')}</Tag></Space>}>
    <Paragraph type="secondary">{t(roleCopy[role])}</Paragraph>
    <div className="task-policy-fields">
      <label><Text>{t('Starting category')}</Text><Select aria-label={t('{0} starting category',roleLabels[role])} value={value.startingCategory} options={Object.entries(categoryLabels).map(([value,label])=>({value,label:t(label)}))}
        onChange={startingCategory=>onChange({...value,startingCategory,allowedCategories:[...new Set([...value.allowedCategories,startingCategory])]})}/></label>
      <label><Text>{t('Starting effort')}</Text><Select aria-label={t('{0} starting effort',roleLabels[role])} value={value.startingEffort} options={['model_default','low','medium','high'].map(value=>({value,label:t(effortLabels[value as ReasoningEffort])}))}
        onChange={startingEffort=>onChange({...value,startingEffort})}/></label>
    </div>
    <div className="task-recommendation"><div className="task-recommendation-heading"><Text strong>{t('Next eligible configuration')}</Text><Select size="small" aria-label={t('{0} task subtype',roleLabels[role])} value={task} options={options} onChange={setTask}/></div>
      {next?<><Text strong>{configurationLabel(next)}</Text><div>{connectionLabel(connections.find(connection=>connection.id===next.connectionId)!)}</div><Tag color={next.basis==='observed_results'?'blue':'default'}>{t(next.basis==='observed_results'?'Observed task results':next.basis==='override'?'Specific configuration':'Starting recommendation')}</Tag></>:
        <Text>{t(preview?'Waiting for an eligible configuration':'Loading selection…')}</Text>}
      {recommendation&&!recommendation.accessChecked?<Paragraph type="secondary">{t('Recommended after access check: {0}',configurationLabel(recommendation))}</Paragraph>:null}
      {dirty?<Text type="secondary">{t('Preview reflects saved policies. Save to apply your draft.')}</Text>:null}
      <Space wrap><Button size="small" disabled={!preview} onClick={()=>preview&&onExplain(preview)}>{t('Explain selection')}</Button><Button size="small" onClick={()=>onResults(task)}>{t('View task results')}</Button></Space>
    </div>
    <Space wrap className="task-override-toggle"><Switch checked={Boolean(value.override)} disabled={busy||!seed&&!value.override} aria-label={t('{0} specific configuration',roleLabels[role])}
      onChange={checked=>onChange({...value,override:checked&&seed?{provider:seed.provider,model:seed.capabilities.modelCatalog!.models[0]!,reasoningEffort:'model_default',accountPreferences:[]}:null})}/><Text>{t('Prefer a specific configuration')}</Text></Space>
    {value.override?<Assignment label={t(roleLabels[role])} value={value.override} connections={connections} busy={busy} onRefresh={onRefresh} onChange={override=>onChange({...value,override})}/>:null}
    <Collapse ghost items={[{key:'advanced',label:t('Automatic eligibility'),children:<><Paragraph type="secondary">{t('The starting category is a prior. Independent task results can favor a configuration in any allowed category. Unknown models need a category before automatic use.')}</Paragraph>
      <Checkbox.Group value={value.allowedCategories} options={Object.entries(categoryLabels).map(([category,label])=>({value:category,label:t(label),disabled:category===value.startingCategory}))} onChange={values=>onChange({...value,allowedCategories:values as ModelCategory[]})}/></>}]} />
  </Card>;
}

function SelectionDetails({preview,connections,onClose}:{preview:RoutingPreview|undefined;connections:Connection[];onClose:()=>void}){
  return <Drawer open={Boolean(preview)} title={t('Explain selection')} onClose={onClose} width={650}>
    {preview?<><Paragraph>{t(taskLabels[preview.task]??preview.task)}</Paragraph><Paragraph type="secondary">{t('As of {0}',new Date(preview.asOf).toLocaleString())}</Paragraph>
      <Paragraph>{t('A specific configuration takes priority across its preferred accounts, then other suitable accounts. Automatic selection follows when that configuration is unavailable. Without an eligible configuration, processing waits and retries.')}</Paragraph>
      <Paragraph type="secondary">{t('Showing {0} of {1} candidate configurations.',Math.min(40,preview.candidates.length),preview.candidateCount??preview.candidates.length)}</Paragraph>
      <List dataSource={preview.candidates.slice(0,40)} renderItem={item=><List.Item><div className="full-width"><Text strong>{configurationLabel(item)}</Text>
        <div>{connections.find(connection=>connection.id===item.connectionId)?.name}</div><Space><Tag color={item.accessChecked?'green':'gold'}>{t(item.accessChecked?'Access checked':'Access check required')}</Tag><Tag>{t(item.available?'Available':'Temporarily unavailable')}</Tag></Space>
        <Paragraph type="secondary">{item.basis==='observed_results'?t('{0} distinct assessed inputs: {1} passed, {2} failed.',item.assessed,item.passed,item.failed):t(item.basis==='override'?'Specific configuration preferred by this task.':'Starting recommendation; task quality has not yet been established.')}</Paragraph></div></List.Item>}/>
      {preview.excluded.length?<Collapse items={[{key:'excluded',label:t('Excluded configurations ({0})',preview.excluded.length),children:<List dataSource={preview.excluded.slice(0,60)} renderItem={item=><List.Item><div><Text>{item.model}</Text><Paragraph type="secondary">{t(item.reason)}</Paragraph></div></List.Item>}/>}]} />:null}</>:null}
  </Drawer>;
}

function ModelExplorer({settings,initialTask,onUpdated,previews}:{settings:Settings;initialTask:string;onUpdated:()=>void;previews:RoutingPreview[]}){
  const [query,setQuery]=useState(''),[provider,setProvider]=useState('all'),[account,setAccount]=useState('all'),[category,setCategory]=useState('all');
  const [task,setTask]=useState(initialTask),[selected,setSelected]=useState<{connection:Connection;model:string}>(),[error,setError]=useState<string>(),[offset,setOffset]=useState(0);
  const [results,setResults]=useState<Awaited<ReturnType<typeof ingestApi.modelResults>>>(),[busy,setBusy]=useState(false);
  const [effort,setEffort]=useState<ReasoningEffort>('model_default'),[budget,setBudget]=useState<number|null>(null),[vision,setVision]=useState(true);
  useEffect(()=>{setTask(initialTask);setOffset(0);},[initialTask]);
  useEffect(()=>{let live=true;void ingestApi.modelResults({...task!=='all'?{task}:{},...account!=='all'?{accountId:account}:{},offset}).then(value=>{if(live)setResults(value);}).catch(error=>{if(live)setError(errorText(error));});return()=>{live=false;};},[task,account,offset,settings.revision]);
  const entries=settings.connections.filter(connection=>connection.authenticationState==='connected').flatMap(connection=>[...new Set([...(connection.capabilities.modelCatalog?.models??[]),...(connection.capabilities.testedModels??[])])].map(model=>({key:connection.id+model,connection,model,...modelCategory(connection.provider,model,connection.capabilities)})));
  const filtered=entries.filter(item=>(provider==='all'||item.connection.provider===provider)&&(account==='all'||item.connection.id===account)&&(category==='all'||(item.category??'unknown')===category)&&`${item.model} ${item.connection.name} ${item.connection.capabilities.accountIdentity?.email??''}`.toLowerCase().includes(query.toLowerCase())&&
    (task==='all'||previews.find(item=>item.task===task)?.candidates.some(candidate=>candidate.connectionId===item.connection.id&&candidate.model===item.model)));
  const native=selected?reasoningControls(selected.connection.provider,selected.model,selected.connection.capabilities):null;
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);try{await work();onUpdated();setError(undefined);}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  return <Space direction="vertical" className="full-width" size="large">
    <Card title={t('Model catalog')}><Paragraph type="secondary">{t('Models and reasoning controls depend on the account and access method. Browsing this catalog does not run models.')}</Paragraph>
      <div className="model-filters"><Input.Search aria-label={t('Search models')} placeholder={t('Search models or accounts')} value={query} onChange={event=>setQuery(event.target.value)}/>
        <Select aria-label={t('Filter provider')} value={provider} onChange={setProvider} options={[{value:'all',label:t('All providers')},...providers]}/>
        <Select aria-label={t('Filter account')} value={account} onChange={value=>{setAccount(value);setOffset(0);}} options={[{value:'all',label:t('All accounts')},...settings.connections.map(connection=>({value:connection.id,label:connectionLabel(connection)}))]}/>
        <Select aria-label={t('Filter category')} value={category} onChange={setCategory} options={[{value:'all',label:t('All categories')},...Object.entries(categoryLabels).map(([value,label])=>({value,label:t(label)})),{value:'unknown',label:t('Unclassified')}]}/>
        <Select aria-label={t('Filter task')} value={task} onChange={value=>{setTask(value);setOffset(0);}} options={[{value:'all',label:t('All tasks')},...Object.entries(taskLabels).map(([value,label])=>({value,label:t(label)}))]}/></div>
      <List pagination={{pageSize:12,hideOnSinglePage:true}} dataSource={filtered} locale={{emptyText:t('No models match these filters.')}} renderItem={item=><List.Item actions={[<Button key="details" onClick={()=>{setSelected(item);setEffort('model_default');setBudget(null);}}>{t('Model details')}</Button>]}>
        <List.Item.Meta title={<Space wrap><ProviderLogo provider={item.connection.provider}/><Text strong>{item.model}</Text><Tag>{item.category?t(categoryLabels[item.category]):t('Unclassified')}</Tag></Space>}
          description={<><div>{connectionLabel(item.connection)}</div><Text type="secondary">{t(item.connection.capabilities.modelCatalog?.entries?.find(entry=>entry.model===item.model)?.suggested?'Suggested by provider documentation':'Discovered on this account')} · {t(item.source==='user'?'User category':item.source==='built_in'?'Registry category':'Automatic routing unavailable')}</Text></>}/></List.Item>}/>
    </Card>
    <Card title={t('Task results')}><Paragraph>{t('Completed requests are operational history. Only independent checks and attributable human decisions assess task quality. Unassessed and historical attempts remain pending; model agreement alone does not count as a pass.')}</Paragraph>
      {results?<><Text type="secondary">{t('As of {0}',new Date(results.asOf).toLocaleString())}</Text><Table size="small" rowKey="id" dataSource={results.items} scroll={{x:760}} pagination={{current:offset/30+1,pageSize:30,total:results.total,onChange:page=>setOffset((page-1)*30),showSizeChanger:false}}
        columns={[{title:t('Task'),dataIndex:'task',render:value=>t(taskLabels[value]??value)},{title:t('Configuration'),render:(_,row)=><><Text>{row.model}</Text><div>{t(effortLabels[row.reasoningEffort as ReasoningEffort]??row.reasoningEffort)}{row.reasoningBudget!==null?' · '+t('{0} thinking tokens',row.reasoningBudget):''}</div><Text type="secondary">{row.accountName}</Text></>},
          {title:t('Request'),dataIndex:'state',render:value=>t(value)},{title:t('Quality assessment'),render:(_,row)=>row.assessments.length?<Tag color={row.assessments.some(item=>item.verdict==='failed')?'red':'green'}>{t(row.assessments.some(item=>item.verdict==='failed')?'Failed check':'Passed check')}</Tag>:<Tag>{t('Pending assessment')}</Tag>},
          {title:t('When'),dataIndex:'createdAt',render:value=>new Date(value).toLocaleString()}]}
        expandable={{expandedRowRender:row=><div><Text type="secondary">{t('Attempt {0}',row.id)}</Text><Paragraph>{t('Selection basis')}: {t(String(row.selection.basis??'Historical selection'))}</Paragraph>{row.assessments.map(item=><Paragraph key={item.sourceId}>{t(item.kind)} · {item.detail} · {item.sourceId}</Paragraph>)}{row.errorCode?<Text>{t(configurationError(row.errorCode))}</Text>:null}</div>}}/></>:<Empty/>}
    </Card>
    {error?<Alert type="error" message={error}/>:null}
    <Drawer title={selected?.model??t('Model details')} width={560} open={Boolean(selected)} onClose={()=>setSelected(undefined)}>
      {selected&&native?<Space direction="vertical" className="full-width" size="middle">{connectionLabel(selected.connection)}
        <label><Text>{t('Category for this account')}</Text><Select className="full-width" aria-label={t('Model category')} value={modelCategory(selected.connection.provider,selected.model,selected.connection.capabilities).category} placeholder={t('Unclassified')}
          options={Object.entries(categoryLabels).map(([value,label])=>({value,label:t(label)}))} onChange={(value:ModelCategory)=>void action(async()=>{const connection={...selected.connection,capabilities:{...selected.connection.capabilities,modelCategories:{...selected.connection.capabilities.modelCategories,[selected.model]:value}}};await ingestApi.updateAgentConnection(connection.id,{modelCategories:connection.capabilities.modelCategories});setSelected({...selected,connection});})}/></label>
        <Text type="secondary">{t('A category supplies a starting recommendation, not proof of task quality.')}</Text>
        <label><Text>{t('Native reasoning effort')}</Text><Select className="full-width" aria-label={t('Native reasoning effort')} value={effort} onChange={value=>{setEffort(value);setBudget(null);}} options={native.efforts.map(value=>({value,label:t(!native.adjustable?'Provider controlled':effortLabels[value])}))}/></label>
        {native.budget?<label><Text>{t('Thinking budget (tokens)')}</Text><InputNumber className="full-width" min={native.budget.min} max={Math.min(native.budget.max,64512)} value={budget} onChange={value=>{setBudget(value);setEffort('model_default');}}/></label>:null}
        <Checkbox checked={vision} onChange={event=>setVision(event.target.checked)}>{t('Include image input in the access check')}</Checkbox>
        <Paragraph type="secondary">{t('Access checks confirm that the selected configuration can complete a small text or image request. They use provider usage and do not measure task quality.')}</Paragraph>
        <Button loading={busy} onClick={()=>void action(()=>ingestApi.checkAgentAccess(selected.connection.id,{model:selected.model,reasoningEffort:effort,...budget!==null?{reasoningBudget:budget}:{},needsVision:vision}))}>{t('Check access')}</Button>
        <List size="small" dataSource={settings.checks.filter(check=>check.connectionId===selected.connection.id&&check.model===selected.model).slice(0,8)} renderItem={check=><List.Item><div>{t(check.state)} · {t(effortLabels[check.reasoningEffort as ReasoningEffort])}{check.reasoningBudget!==null?' · '+check.reasoningBudget:''}{check.errorCode?<Paragraph type="secondary">{t(configurationError(check.errorCode))}</Paragraph>:null}</div></List.Item>}/>
      </Space>:null}
    </Drawer>
  </Space>;
}

export function ProcessingSettingsScreen({access}:{access:WorkspaceAccess}){
  useWorkspacePreferences();const {message}=App.useApp();const [settings,setSettings]=useState<Settings>(),[error,setError]=useState<string>(),[busy,setBusy]=useState(false),[adding,setAdding]=useState(false);
  const [tab,setTab]=useState(initialTab),[resultsTask,setResultsTask]=useState('all'),[previews,setPreviews]=useState<RoutingPreview[]>([]),[explanation,setExplanation]=useState<RoutingPreview>();
  const [taskDraft,setTaskDraft]=useState<{value:TaskRouting;base:TaskRouting}>(),[sourceDraft,setSourceDraft]=useState<{value:Settings['sourceDefaults'];base:Settings['sourceDefaults']}>();
  const refreshing=useRef(new Set<string>()),loading=useRef(false),alive=useRef(true);
  const load=useCallback(async()=>{if(loading.current)return;loading.current=true;try{const value=await ingestApi.modelSettings();if(alive.current)setSettings(value);
    const preview=await ingestApi.routingPreview();if(alive.current)setPreviews(preview.previews);
  }catch(error){if(alive.current)setError(errorText(error));}finally{loading.current=false;}},[]);
  useEffect(()=>{alive.current=true;void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},10000);const back=()=>setTab(initialTab());window.addEventListener('popstate',back);return()=>{alive.current=false;clearInterval(timer);window.removeEventListener('popstate',back);};},[load]);
  const changeTab=(key:string)=>{setTab(key);const url=new URL(location.href);url.searchParams.set('settingsTab',key);history.replaceState(history.state,'',url);};
  const refreshCatalogs=useCallback(()=>{if(!settings)return;for(const connection of settings.connections){
    const catalog=connection.capabilities.modelCatalog;if(connection.authenticationState!=='connected'||refreshing.current.has(connection.id)||catalog&&!catalog.stale&&catalog.fetchedAt&&Date.now()-Date.parse(catalog.fetchedAt)<3600000)continue;
    refreshing.current.add(connection.id);void ingestApi.refreshAgentModelCatalog(connection.id).then(()=>load()).catch(error=>setError(errorText(error)));
  }},[settings,load]);
  useEffect(()=>{refreshCatalogs();},[refreshCatalogs]);
  const action=async(work:()=>Promise<unknown>)=>{setBusy(true);setError(undefined);try{await work();await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}};
  const routing=taskDraft?.value??settings?.routing,source=sourceDraft?.value??settings?.sourceDefaults;
  const taskConflict=Boolean(taskDraft&&settings&&!equal(taskDraft.base,settings.routing));
  const sourceConflict=Boolean(sourceDraft&&settings&&!equal(sourceDraft.base,settings.sourceDefaults));
  const changeRouting=(value:TaskRouting)=>setTaskDraft(current=>({value,base:current?.base??settings!.routing}));
  const saveTasks=()=>action(async()=>{if(!settings||!routing||taskConflict)return;const result=await ingestApi.saveTaskRouting({expectedRevision:settings.revision,routing});setTaskDraft(undefined);void message.success(t('Task policies saved. Access checks run in the background.'));if(!result.checksQueued)setError(t('Policies are saved. Access checks will be queued when processing resumes.'));});
  const saveSources=()=>action(async()=>{if(!settings||!source||sourceConflict)return;await ingestApi.saveSourceDefaults({expectedRevision:settings.revision,sourceDefaults:source});setSourceDraft(undefined);void message.success(t('Source defaults saved.'));});
  const disconnect=async(id:string)=>{if(!settings)return;await ingestApi.disconnectAgentConnection(id,settings.revision);setTaskDraft(current=>{if(!current)return current;const strip=(value:TaskRouting):TaskRouting=>({...value,preferredAccountId:value.preferredAccountId===id?null:value.preferredAccountId,tasks:Object.fromEntries(Object.entries(value.tasks).map(([key,policy])=>[key,{...policy,override:policy.override?{...policy.override,accountPreferences:policy.override.accountPreferences.filter(value=>value!==id)}:null}])) as TaskRouting['tasks']});return {value:strip(current.value),base:strip(current.base)};});await load();};
  const pause=()=>action(async()=>{if(!settings)return;const current=await ingestApi.automationControl();await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:current.revision,action:settings.health.paused?'continue':'suspend'});});
  return <div className="settings-page adaptive-settings"><div className="page-heading"><div><Title level={2}>{t('Settings')}</Title><Paragraph type="secondary">{t('Task policies, connected accounts and evidence from actual work.')}</Paragraph></div></div>
    {error?<Alert closable onClose={()=>setError(undefined)} type="error" message={error}/>:null}
    {settings&&routing&&source?<Tabs activeKey={tab} onChange={changeTab} items={[
      {key:'tasks',label:<Space>{t('Tasks')}{taskDraft?<Tag color="gold">{t('Unsaved')}</Tag>:null}</Space>,children:<Space direction="vertical" className="full-width" size="large">
        <Card title={t('Task policies')} extra={<Space>{taskDraft?<Button onClick={()=>setTaskDraft(undefined)}>{t('Discard draft')}</Button>:null}<Button type="primary" loading={busy} disabled={!taskDraft||taskConflict} onClick={()=>void saveTasks()}>{t('Save task policies')}</Button></Space>}>
          <Paragraph>{t('Start with a category and reasoning preference for each task. Rockingest checks access, uses suitable accounts and learns from independent task results.')}</Paragraph>
          {taskConflict?<Alert type="warning" message={t('Saved task policies changed elsewhere. Your draft is preserved. Discard it to load the saved version.')}/>:null}
          <label className="global-account"><Text strong>{t('Preferred account (optional)')}</Text><Select allowClear placeholder={t('Any suitable connected account')} aria-label={t('Global preferred account')} value={routing.preferredAccountId??undefined}
            options={settings.connections.filter(connection=>connection.authenticationState==='connected'&&connection.enabled).map(connection=>({value:connection.id,label:connectionLabel(connection)}))} onChange={value=>changeRouting({...routing,preferredAccountId:value??null})}/></label>
          <Text type="secondary">{t('This preference applies when the account supports the selected configuration. Other suitable accounts remain available.')}</Text>
        </Card>
        {roles.map(role=><TaskCard key={role} role={role} value={routing.tasks[role]} connections={settings.connections} previews={previews} busy={busy} dirty={Boolean(taskDraft)} onRefresh={refreshCatalogs}
          onChange={value=>changeRouting({...routing,tasks:{...routing.tasks,[role]:value}})} onExplain={setExplanation} onResults={task=>{setResultsTask(task);changeTab('models');}}/>)}
        <Alert type="info" message={t('Policies are saved independently of access checks. Pending configurations cannot run tasks; eligible fallbacks continue processing.')}/>
      </Space>},
      {key:'accounts',label:t('Accounts'),children:<Card title={t('Connected accounts')} extra={<Button icon={<Plus size={16}/>} onClick={()=>setAdding(true)}>{t('Add account')}</Button>}>
        <Paragraph type="secondary">{t('Add multiple accounts from each provider. Assignment preferences are optional; accounts stay available when they are not preferred.')}</Paragraph>
        <List className="connection-list" dataSource={settings.connections} renderItem={connection=><List.Item key={connection.id}><Card size="small" className="connection-card" title={<Space wrap><ProviderLogo provider={connection.provider} size={24}/><Text strong>{connection.name}</Text><Tag>{providerLabel(connection.provider)}</Tag><Tag>{t(accessLabel(connection))}</Tag></Space>}>
          <div className="account-identity"><Text strong>{connection.capabilities.accountIdentity?.email??t('Email unavailable')}</Text>{connection.capabilities.accountIdentity?.source==='user'?<Tag>{t('User supplied')}</Tag>:null}{connection.capabilities.accountIdentity?.plan?<Tag>{connection.capabilities.accountIdentity.plan}</Tag>:null}</div>
          <Descriptions size="small" column={{xs:1,sm:2}} items={[{key:'auth',label:t('Authentication'),children:<Tag color={connection.authenticationState==='connected'?'green':'default'}>{t(connection.authenticationState==='connected'?'Connected':connection.authenticationState==='disconnected'?'Disconnected':'Sign-in required')}</Tag>},
            {key:'status',label:t('Provider status'),children:t(connection.providerStatus.state)},{key:'routes',label:t('Account preference'),children:connection.assignedRoutes.length?connection.assignedRoutes.map(route=>t(route)).join(', '):t('Available automatically')},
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
        <Card title={t('System health')}><Descriptions column={{xs:1,sm:2}} items={[{key:'processing',label:t('Processing'),children:t(settings.health.paused?'Paused':'Active')},{key:'calls',label:t('Active agent calls'),children:settings.health.activeCalls},{key:'delivery',label:t('Pending deliveries'),children:settings.health.pendingDeliveries},
          {key:'backup',label:t('Latest backup'),children:settings.health.backupCompletedAt?new Date(settings.health.backupCompletedAt).toLocaleString(getPreferences().language==='pt'?'pt-PT':'en-GB'):t('No completed backup')},{key:'fresh',label:t('Backup health'),children:<Tag color={settings.health.backupFresh?'green':'gold'}>{t(settings.health.backupFresh?'Current':'Needs attention')}</Tag>}]}/>
          {access.operate?<Button loading={busy} onClick={()=>void pause()}>{t(settings.health.paused?'Resume background processing':'Pause background processing')}</Button>:null}</Card>
      </Space>}
    ]}/>:null}
    <ConnectionSetup open={adding} onClose={()=>setAdding(false)} onSaved={()=>void load()}/><SelectionDetails preview={explanation} connections={settings?.connections??[]} onClose={()=>setExplanation(undefined)}/>
  </div>;
}
