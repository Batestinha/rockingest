import {Alert,Button,Checkbox,Collapse,Empty,Input,InputNumber,Modal,Pagination,Space,Spin,Tag,Typography} from 'antd';
import {useCallback,useEffect,useState} from 'react';
import {ingestApi} from './api.js';

type Pages=Awaited<ReturnType<typeof ingestApi.capturedPages>>;
type Pdfs=Awaited<ReturnType<typeof ingestApi.discoveredPdfs>>;
const {Text,Paragraph}=Typography;

export function CapturedSource({sourceId,canChoose}:{sourceId:string;canChoose:boolean}){
  const [pages,setPages]=useState<Pages>(),[pdfs,setPdfs]=useState<Pdfs>(),[query,setQuery]=useState(''),[offset,setOffset]=useState(0);
  const [error,setError]=useState<string>(),[busy,setBusy]=useState<string>(),[monitor,setMonitor]=useState(false),[days,setDays]=useState(90);
  const [sourceMonitoring,setSourceMonitoring]=useState<Awaited<ReturnType<typeof ingestApi.sourceMonitoring>>>();
  const [sourceDays,setSourceDays]=useState(30);
  useEffect(()=>{void ingestApi.sourceMonitoring(sourceId).then(value=>{setSourceMonitoring(value);setSourceDays((value.minutes??43200)/1440);}).catch(()=>undefined);},[sourceId]);
  const saveMonitoring=async(minutes:number|null)=>{try{await ingestApi.saveSourceMonitoring(sourceId,minutes);setSourceMonitoring(await ingestApi.sourceMonitoring(sourceId));}catch(error){setError(String(error));}};
  const load=useCallback(async()=>{
    try{const [captured,links]=await Promise.all([ingestApi.capturedPages(sourceId,query,offset),ingestApi.discoveredPdfs(sourceId)]);
      setPages(captured);setPdfs(links);setError(undefined);}
    catch(error){setError(error instanceof Error?error.message:'Captured content is unavailable.');}
  },[sourceId,query,offset]);
  useEffect(()=>{void load();const timer=setInterval(()=>{if(document.visibilityState==='visible')void load();},5000);return()=>clearInterval(timer);},[load]);
  const choose=async(id:string,decision:'ingest'|'ignore')=>{
    setBusy(id);
    try{await ingestApi.choosePdf(id,decision,decision==='ingest'&&monitor?Math.round(days*1440):null);await load();}
    catch(error){setError(error instanceof Error?error.message:'The choice could not be saved.');}
    finally{setBusy(undefined);}
  };
  return <Space direction="vertical" className="full-width">
    {error?<Alert type="error" message={error}/>:null}
    <Paragraph>Captured pages are available here as soon as they are saved. Facts appear in Review as extraction finishes.</Paragraph>
    {canChoose&&sourceMonitoring&&!sourceMonitoring.retired?<Space wrap>
      {sourceMonitoring.url?<><Text>Monitoring: {sourceMonitoring.minutes?'active':'off'}</Text>
        <InputNumber aria-label="Website monitoring interval in days" min={5/1440} max={365} value={sourceDays} onChange={value=>setSourceDays(value??30)}/><Text>days</Text>
        <Button onClick={()=>void saveMonitoring(Math.round(sourceDays*1440))}>Save monitoring</Button>
        {sourceMonitoring.minutes?<Button onClick={()=>Modal.confirm({title:'Stop monitoring this source?',content:'Captured versions and review history remain available.',onOk:()=>saveMonitoring(null)})}>Stop monitoring</Button>:null}</>:null}
      <Button danger onClick={()=>Modal.confirm({title:'Remove this source from the active workspace?',content:'Capture and monitoring stop. Saved evidence, decisions and submitted receipts remain in its history.',okText:'Remove source',okButtonProps:{danger:true},onOk:async()=>{
        await ingestApi.removeSource(sourceId,{requestId:crypto.randomUUID(),expectedRevision:'engine-v1',confirmSourceId:sourceId});window.location.assign('?view=sources');
      }})}>Remove source</Button>
    </Space>:null}
    <Input.Search aria-label="Search captured content" placeholder="Search pages, for example Moedinhas" allowClear
      onSearch={value=>{setQuery(value);setOffset(0);}}/>
    {!pages&&!error?<Spin/>:null}
    {pages?.items.length===0?<Empty description={query?'No captured pages match this search.':'Pages will appear as capture progresses.'}/>:null}
    {pages?<Text>{pages.total} captured pages{query?' matching this search':''}</Text>:null}
    <Collapse items={pages?.items.map(page=>({key:page.id,label:<Space wrap><Text strong>{page.pageNumber}. {page.title}</Text></Space>,children:<Space direction="vertical" className="full-width">
      {page.sourceUrl?<a href={page.sourceUrl} target="_blank" rel="noreferrer">{page.sourceUrl}</a>:null}
      <Text type="secondary">Captured {new Date(page.capturedAt).toLocaleString()}</Text>
      <a href={`/api/workspace/v1/pages/${page.id}/text`} target="_blank" rel="noreferrer">Open the complete saved text</a>
      {page.imageUrl?<img src={page.imageUrl} alt={`Captured page ${page.pageNumber}`} style={{maxWidth:'100%',maxHeight:800,objectFit:'contain'}}/>:null}
      <pre style={{whiteSpace:'pre-wrap',maxHeight:600,overflow:'auto'}}>{page.text||'No text has been recorded for this image.'}</pre>
    </Space>}))??[]}/>
    {pages&&pages.total>30?<Pagination current={offset/30+1} pageSize={30} total={pages.total} showSizeChanger={false} onChange={value=>setOffset((value-1)*30)}/>:null}
    {pdfs&&pdfs.items.length>0?<>
      <Typography.Title level={4}>PDFs found on this website</Typography.Title>
      <Paragraph>Choose which documents to ingest. Pending and ignored documents do not prevent the website from finishing.</Paragraph>
      {canChoose?<Space wrap><Checkbox checked={monitor} onChange={event=>setMonitor(event.target.checked)}>Monitor PDFs I choose to ingest</Checkbox>
        {monitor?<><Text>Every</Text><InputNumber aria-label="PDF monitoring interval in days" min={1} max={365} value={days} onChange={value=>setDays(value??90)}/><Text>days</Text></>:null}</Space>:null}
      {pdfs.items.map(pdf=><div key={pdf.id} style={{padding:'16px 0',borderBottom:'1px solid var(--ant-color-border)'}}>
        <Space wrap><Text strong>{pdf.label}</Text><Tag>{pdf.decision==='pending'?'Awaiting your choice':pdf.decision==='ignore'?'Ignored':'Ingested'}</Tag></Space>
        <Paragraph><a href={pdf.url} target="_blank" rel="noreferrer">{pdf.url}</a></Paragraph>
        <Paragraph type="secondary">Found on: {pdf.referrers.map((ref,index)=><span key={ref.url+index}>{index?', ':''}<a href={ref.url} target="_blank" rel="noreferrer">{ref.url}</a></span>)}</Paragraph>
        {pdf.sourceId?<Button href={`?view=source&source=${pdf.sourceId}`}>Open ingested PDF</Button>:canChoose?<Space>
          <Button type="primary" loading={busy===pdf.id} disabled={Boolean(busy)} onClick={()=>void choose(pdf.id,'ingest')}>Ingest</Button>
          <Button disabled={Boolean(busy)||pdf.decision==='ignore'} onClick={()=>void choose(pdf.id,'ignore')}>Ignore</Button>
        </Space>:null}
      </div>)}
    </>:null}
  </Space>;
}
