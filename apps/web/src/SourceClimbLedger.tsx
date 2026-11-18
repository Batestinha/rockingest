import {useEffect,useState} from 'react';
import {Alert,Button,Empty,List,Pagination,Select,Space,Spin,Typography} from 'antd';
import type {SourceClimbLedger} from '@topomare/rockingest-core';
import {ingestApi} from './api.js';
import {t} from './i18n.js';

const recoveryLabels: Record<string,string> = {
  ambiguous_original:'Multiple source rows match',
  original_not_located:'Source row needs review',
  native_coverage_pending:'Source row awaits verification',
  native_identity_needs_binding:'Climb identity awaits verification',
  native_blocked:'Source processing is blocked',
  native_dependencies_pending:'Waiting for related source evidence',
  native_work_in_progress:'Reading the source row',
  native_coverage_review:'Source row awaits review',
  native_review_requested:'Source review requested',
  translation_review_needed:'Translated source note awaits review',
  native_binding_verified:'Source identity verified',
  binding_recheck_required:'Source identity needs rechecking',
};

function revision(application: string, entry: SourceClimbLedger['entries'][number]) {
  const observed = entry.applications[application];
  if (!observed) return t('Awaiting verification');
  if (!observed.available) return t('Unavailable');
  return t('Revision {0}', observed.revision??'—');
}

export function SourceClimbLedgerPanel({sourceId,versionId}:{sourceId:string;versionId:string}) {
  const [sector,setSector]=useState<string>();
  const [offset,setOffset]=useState(0);
  const [refresh,setRefresh]=useState(0);
  const [data,setData]=useState<SourceClimbLedger>();
  const [error,setError]=useState<string>();
  const [loading,setLoading]=useState(true);
  useEffect(()=>{
    const controller=new AbortController();
    setLoading(true);
    setError(undefined);
    ingestApi.sourceClimbLedger(sourceId,versionId,sector,offset,controller.signal)
      .then(value=>{if (!controller.signal.aborted) setData(value);})
      .catch((reason:unknown)=>{if (!controller.signal.aborted) setError(reason instanceof Error?reason.message:t('Unable to read sector inventory'));})
      .finally(()=>{if (!controller.signal.aborted) setLoading(false);});
    return ()=>controller.abort();
  },[sourceId,versionId,sector,offset,refresh]);
  const selected=data?.sectors.find(item=>item.id===data.sectorId);
  return <Space direction="vertical">
    <Space wrap>
      <Select aria-label={t('Sector inventory')} value={sector??data?.sectorId??undefined} placeholder={t('Sector inventory')}
        style={{minWidth:190}} options={(data?.sectors??[]).map(item=>({value:item.id,label:`${item.name??item.id} (${item.entries})`}))}
        onChange={value=>{setSector(value);setOffset(0);}}/>
      <Button onClick={()=>setRefresh(value=>value+1)}>{t('Refresh')}</Button>
    </Space>
    {error?<Alert type="error" message={error}/>:loading?<Spin/>:data && selected?<>
      <Typography.Text>{t('{0} entries awaiting a reading · {1} unresolved readings',data.unmatchedEntries,data.unresolvedReadings)}</Typography.Text>
      <List dataSource={data.entries} renderItem={entry=><List.Item key={entry.id}><Space direction="vertical" size={2}>
        <Typography.Text strong>{[entry.label,entry.name??t('Unnamed climb')].filter(Boolean).join(' · ')}</Typography.Text>
        {entry.evidence.map((citation,i)=><Typography.Text key={i}>{citation.pageId?<a href={`/api/workspace/v1/pages/${citation.pageId}/text`} target="_blank" rel="noreferrer">{t('Page {0}',citation.pageNumber)}</a>:t('Page {0}',citation.pageNumber)} · {citation.quote}</Typography.Text>)}
        <Typography.Text>{entry.canonicalId??t('Awaiting canonical identity')} · {entry.workState??t('Awaiting source reading')}</Typography.Text>
        {entry.recovery&&<Typography.Text type="secondary">{t(recoveryLabels[entry.recovery.state]??'Source row needs review')} {entry.recovery.anchorId??''}</Typography.Text>}
        {entry.recovery?.citationMatch&&<Typography.Text type="secondary">{t('Name mentioned in the linked translation')}</Typography.Text>}
        {entry.receipt&&<Typography.Text type="secondary">{t('Owner receipt')} {entry.receipt.id}</Typography.Text>}
        <Typography.Text>RockExplorer {entry.ownerRevision??'—'} · RockDev {revision('rockdev',entry)} · RockDB {revision('rockdb',entry)}</Typography.Text>
        {entry.visuals.map(visual=><Typography.Text key={visual.key}>{t(visual.kind==='map'?'Original map':'Photo or topo')} · {t(visual.status==='passed'?'Reviewed in both apps':visual.status==='discrepancy'?'Display discrepancy':'Awaiting visual review')} · {visual.originals[0]?.slice(0,12)}</Typography.Text>)}
        {entry.requirements.length>0&&<Typography.Text type="secondary">{entry.requirements.join(' · ')}</Typography.Text>}
        {entry.blockers.length>0&&<Typography.Text type="secondary">{entry.blockers.join(' · ')}</Typography.Text>}
      </Space></List.Item>}/>
      <Pagination simple current={Math.floor(data.offset/data.limit)+1} total={selected.entries} pageSize={data.limit}
        showSizeChanger={false} onChange={page=>setOffset((page-1)*data.limit)}/>
    </>:<Empty description={t('No verified sector inventories')}/>}
  </Space>;
}
