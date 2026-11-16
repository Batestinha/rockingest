import {Alert,Spin,Tag,Typography} from 'antd';
import {useEffect,useState} from 'react';
import type {ProcessingActivity} from '@topomare/rockingest-core';
import {ingestApi} from './api.js';
import {t} from './i18n.js';
import {processingDuration} from './SourceProcessing.js';

const tasks:Record<string,string>={topo_extraction:'Extracting source',topo_verification:'Verifying source',topo_escalation:'Verifying source',
  fact_correction:'Correcting source',parser_repair:'Improving parser',parser_verification:'Checking parser',
  parser_evaluation:'Checking parser',ocr_cleanup:'Reading image text',source_understanding:'Interpreting source'};
const work:Record<string,string>={understand:'Extracting source',review_interpretation:'Verifying source',
  inspect_interpretation:'Inspecting source',repair_interpretation:'Correcting source',
  diagnose_interpretation:'Planning source repair',format_interpretation:'Recovering response',
  parser_repair:'Improving parser',parser_review:'Checking parser'};

export function WorkingNow({sourceId}:{sourceId?:string}){
  const [sample,setSample]=useState<{value:ProcessingActivity;received:number}>();
  const [unavailable,setUnavailable]=useState(false),[now,setNow]=useState(Date.now());
  useEffect(()=>{
    let stopped=false,pending=false,controller:AbortController|undefined;
    setSample(undefined);setUnavailable(false);
    const refresh=async()=>{
      if(pending||document.visibilityState!=='visible')return;
      pending=true;controller=new AbortController();
      const timeout=setTimeout(()=>controller?.abort(),8000);
      try{
        const value=await ingestApi.processingActivity(sourceId,controller.signal);
        if(!stopped){setSample({value,received:Date.now()});setUnavailable(false);}
      }catch{if(!stopped){setSample(undefined);setUnavailable(true);}}
      finally{clearTimeout(timeout);pending=false;}
    };
    const visibility=()=>{setNow(Date.now());if(document.visibilityState==='visible')void refresh();};
    void refresh();
    const timer=setInterval(()=>{setNow(Date.now());void refresh();},5000);
    document.addEventListener('visibilitychange',visibility);
    return()=>{stopped=true;controller?.abort();clearInterval(timer);document.removeEventListener('visibilitychange',visibility);};
  },[sourceId]);
  const stale=Boolean(sample&&now-sample.received>15000);
  const value=unavailable||stale?undefined:sample?.value;
  return <section className="working-now" aria-label={t('Working now')}>
    <div className="working-now-heading"><Typography.Text strong>{t('Working now')}</Typography.Text>
      {value?.paused?<Tag>{t(value.calls.length?'Paused · finishing current calls':'Processing paused')}</Tag>:null}</div>
    {unavailable||stale?<Alert type="warning" showIcon message={t('Live activity unavailable. Refreshing…')}/>:!value?<Spin size="small"/>:
      value.calls.length?<ul className="working-now-calls">{value.calls.map(call=><li key={call.id}>
        <div><Typography.Text strong>{call.model}</Typography.Text> <Tag>{call.provider==='openai'?'OpenAI':call.provider==='anthropic'?'Claude':call.provider==='xai'?'Grok':call.provider}</Tag></div>
        <Typography.Text>{call.sourceName??t('Account check')}</Typography.Text>
        <Typography.Text type="secondary">{t(call.sourceId?(work[call.workKind??'']??tasks[call.task]??'Processing source'):'Account check')}</Typography.Text>
        <Typography.Text type="secondary">{t('Running for {0}',processingDuration(call.elapsedSeconds+Math.max(0,Math.floor((now-sample!.received)/1000))))}</Typography.Text>
      </li>)}</ul>:<Typography.Text type="secondary">{t(sourceId?'No model is working on this source right now.':'No model calls are running right now.')}</Typography.Text>}
  </section>;
}
