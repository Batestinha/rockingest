/** Isolated interaction fixtures: every mutation stays in memory. */
import {App,Card,ConfigProvider,Space} from 'antd';
import {createRoot} from 'react-dom/client';
import {useState} from 'react';
import type {ModelSettings} from '@topomare/rockingest-core';
import {AccountActions,AccountResponse} from '../src/ProcessingSettings.js';
import {SourceRemoval} from '../src/SourceRemoval.js';
import {ingestApi} from '../src/api.js';
import {publishPreferences} from '../src/workspace-preferences.js';
import '../src/unattended.css';

const calls:Array<{action:string;id:string;input:unknown}>=[];
Object.assign(window,{controlCalls:calls});
const id='11111111-1111-4111-8111-111111111111';
const query=new URLSearchParams(location.search);
publishPreferences({language:query.get('language')==='pt'?'pt':'en'});
const account={id,name:'Fixture account',enabled:true,authenticationState:'connected',capabilities:{accountIdentity:{email:'fixture@example.org'},modelCatalog:{models:['fixture']}}} as ModelSettings['connections'][number];
function Demo(){
  const [enabled,setEnabled]=useState(true),[removed,setRemoved]=useState(false),[sourceRemoved,setSourceRemoved]=useState(false);
  ingestApi.checkAgentAccess=async(id,input)=>{calls.push({action:'account-check',id,input});return {testId:'11111111-1111-4111-8111-111111111111',state:'queued',model:input.model,errorCode:null} as never;};
  ingestApi.agentConnectionTest=async()=>({testId:'11111111-1111-4111-8111-111111111111',model:'fixture',reasoningSettings:{},state:'succeeded',errorCode:null,createdAt:new Date().toISOString()});
  ingestApi.updateAgentConnection=async(id,input)=>{calls.push({action:'account-update',id,input});setEnabled(input.enabled!);return {id};};
  ingestApi.removeAgentConnection=async(id,revision)=>{calls.push({action:'account-remove',id,input:revision});setRemoved(true);return {id,state:'removed',revision:revision+1};};
  ingestApi.removeSource=async(id,input)=>{calls.push({action:'source-remove',id,input});return {id:input.requestId,sourceId:id};};
  return <Space direction="vertical" style={{display:'flex',padding:16}}>
    {!removed?<Card title="Fixture account"><AccountResponse connection={account} canConfigure={query.get('readOnly')!=='1'} testAll={0}/><AccountActions connection={{...account,enabled}} revision={7} canConfigure={query.get('readOnly')!=='1'}
      onUpdated={async()=>{}} onRemoved={async id=>{await ingestApi.removeAgentConnection(id,7);}}/></Card>:<p>Account no longer listed</p>}
    {!sourceRemoved?<Card title="Fixture source"><SourceRemoval sourceId={id} name="Fixture source" onRemoved={()=>setSourceRemoved(true)}/></Card>:<p>Source no longer listed</p>}
  </Space>;
}
createRoot(document.getElementById('root')!).render(<ConfigProvider><App><Demo/></App></ConfigProvider>);
